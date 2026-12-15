import socket
from threading import Event
from types import SimpleNamespace

import pytest

from cz_control.gui import discovery
from cz_control.gui.app import ConnectionSettings, discovered_connection_settings
from cz_control.devices.generator.protocol import READ_SETPOINT, encode_frame


def test_serial_discovery_assigns_each_port_once(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def probe(role: str, match: str):
        def run(port: str) -> bool:
            calls.append((role, port))
            return port == match
        return run

    monkeypatch.setattr(discovery, "_probe_generator", probe("generator", "p2"))
    monkeypatch.setattr(discovery, "_probe_rotation", probe("rotation", "p3"))
    monkeypatch.setattr(discovery, "_probe_balance", probe("balance", "p1"))

    result = discovery.discover_serial_devices(("p4", "p2", "p1", "p3"))

    assert result.generator == "p2"
    assert result.rotation == "p3"
    assert result.balance == "p1"
    assert result.unknown == ("p4",)
    assert ("rotation", "p2") not in calls
    assert ("balance", "p2") not in calls
    assert ("balance", "p3") not in calls


@pytest.mark.parametrize("ports", [
    ("COM7", "COM8", "COM9", "COM10"),
    ("/dev/cu.gen", "/dev/cu.rot", "/dev/cu.balance", "/dev/cu.other"),
])
def test_saved_serial_ports_use_only_their_own_protocol_and_skip_broad_search(monkeypatch, ports):
    calls = []
    preferred = dict(zip(("generator", "rotation", "balance"), ports))
    for role, expected in preferred.items():
        def probe(port, role=role, expected=expected):
            calls.append((role, port))
            assert port == expected
            return True
        monkeypatch.setattr(discovery, f"_probe_{role}", probe)
    result = discovery.discover_serial_devices(ports, preferred=preferred)
    assert calls == list(preferred.items())
    assert (result.generator, result.rotation, result.balance) == ports[:3]


def test_only_failed_saved_role_is_searched_without_retesting_healthy_ports(monkeypatch):
    calls = []
    preferred = dict(generator="COM7", rotation="COM8", balance="COM9")
    for role, match in dict(generator="COM17", rotation="COM8", balance="COM9").items():
        def probe(port, role=role, match=match):
            calls.append((role, port))
            return port == match
        monkeypatch.setattr(discovery, f"_probe_{role}", probe)
    result = discovery.discover_serial_devices(("COM7", "COM8", "COM9", "COM17"), preferred=preferred)
    assert calls == [("generator", "COM7"), ("rotation", "COM8"), ("balance", "COM9"), ("generator", "COM17")]
    assert (result.generator, result.rotation, result.balance) == ("COM17", "COM8", "COM9")


def test_duplicate_saved_ports_cannot_be_assigned_twice_and_reserved_port_is_not_opened(monkeypatch):
    calls = []
    monkeypatch.setattr(discovery, "_probe_generator", lambda port: calls.append(("generator", port)) or True)
    monkeypatch.setattr(discovery, "_probe_rotation", lambda port: calls.append(("rotation", port)) or True)
    monkeypatch.setattr(discovery, "_probe_balance", lambda port: pytest.fail("reserved port must stay closed"))
    result = discovery.discover_serial_devices(("COM7", "COM8"), reserved=("com8",),
        preferred=dict(generator="com7", rotation="COM7", balance="COM8"))
    assert calls == [("generator", "COM7")]
    assert result.generator == "COM7"
    assert result.rotation == result.balance == ""


def test_balance_probe_retries_after_flushing_binary_garbage(monkeypatch) -> None:
    class FakeBalance:
        attempts = 0

        def __init__(self, _settings) -> None:
            pass

        def identify(self) -> str:
            type(self).attempts += 1
            return "ES" if self.attempts == 1 else 'I2 A "METTLER" "XPE"'

        def close(self) -> None:
            pass

    monkeypatch.setattr(discovery, "SerialBalance", FakeBalance)

    assert discovery._probe_balance("balance-port") is True
    assert FakeBalance.attempts == 2


@pytest.mark.parametrize("ports", [
    ("COM3", "COM14", "COM15"),
    ("/dev/cu.usbserial-NEW10", "/dev/cu.usbserial-NEW20", "/dev/cu.usbserial-NEW30"),
])
def test_enumerates_windows_and_mac_ports_without_usb_metadata(monkeypatch, ports) -> None:
    monkeypatch.setattr(discovery.list_ports, "comports", lambda: [
        SimpleNamespace(device=port, vid=None) for port in ports
    ])
    for role, port in zip(("generator", "balance", "rotation"), ports):
        monkeypatch.setattr(discovery, f"_probe_{role}", lambda candidate, match=port: candidate == match)

    result = discovery.discover_serial_devices()

    assert (result.generator, result.balance, result.rotation) == ports
    assert set(result.available) == set(ports)


def test_ambiguous_serial_devices_are_reported_but_not_auto_assigned(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "_probe_generator", lambda _port: True)

    result = discovery.discover_serial_devices(("COM8", "COM9"))

    assert result.generator == ""
    assert result.matches == (("generator", "COM8"), ("generator", "COM9"))
    assert "Multiple generator" in result.diagnostics[0]


def test_reserved_ports_are_never_opened(monkeypatch) -> None:
    calls = []
    for role in ("generator", "balance", "rotation"):
        monkeypatch.setattr(discovery, f"_probe_{role}", lambda port: calls.append(port) or False)

    result = discovery.discover_serial_devices(("COM1", "COM2"), reserved=("com1",))

    assert result.reserved == ("COM1",)
    assert "COM1" not in calls
    assert result.unknown == ("COM2",)


def test_cancellation_stops_serial_probes(monkeypatch) -> None:
    cancel = Event()
    calls = []

    def probe(port):
        calls.append(port)
        cancel.set()
        return True

    monkeypatch.setattr(discovery, "_probe_generator", probe)
    result = discovery.discover_serial_devices(("COM1", "COM2"), cancel=cancel)

    assert calls == ["COM1"]
    current = ConnectionSettings(generator_port="old")
    assert discovered_connection_settings(
        current, discovery.DiscoveredDevices(result, cancelled=True)
    ) == current


@pytest.mark.parametrize("adapter_name", ["Ethernet 2", "en7"])
def test_enumerates_active_ipv4_adapters_cross_platform(monkeypatch, adapter_name) -> None:
    def address(ip, mask="255.255.255.0", ptp=None):
        return SimpleNamespace(family=socket.AF_INET, address=ip, netmask=mask, ptp=ptp)

    monkeypatch.setattr(discovery.psutil, "net_if_stats", lambda: {
        name: SimpleNamespace(isup=name != "unplugged")
        for name in (adapter_name, "loopback", "vpn", "unplugged", "no-mask")
    })
    monkeypatch.setattr(discovery.psutil, "net_if_addrs", lambda: {
        adapter_name: [address("192.168.33.2")],
        "loopback": [address("127.0.0.1")],
        "vpn": [address("10.0.0.1", ptp="10.0.0.2")],
        "unplugged": [address("192.168.5.2")],
        "no-mask": [address("192.168.6.2", None)],
    })

    assert discovery.list_network_interfaces() == (
        discovery.NetworkInterface(adapter_name, "192.168.33.2", "255.255.255.0"),
    )


def test_subnets_deduplicate_and_do_not_probe_own_ip() -> None:
    interfaces = (
        discovery.NetworkInterface("en7", "192.168.33.2", "255.255.255.0"),
        discovery.NetworkInterface("Ethernet", "192.168.33.3", "255.255.255.0"),
        discovery.NetworkInterface("en8", "10.5.4.2", "255.0.0.0"),
    )
    hosts, notes = discovery.network_candidates(interfaces, "10.5.9.8")

    assert "192.168.33.1" in hosts
    assert "10.5.9.8" in hosts
    assert "10.5.4.254" in hosts
    assert "192.168.33.2" not in hosts
    assert "192.168.33.3" not in hosts
    assert "10.5.4.2" not in hosts
    assert "192.168.33.255" not in hosts
    assert len(hosts) < 512
    assert "limited to 10.5.4.0/24" in notes[0]


def test_replacement_adapter_with_observed_self_assigned_address_has_specific_guidance() -> None:
    interfaces = (
        discovery.NetworkInterface("en0", "172.20.32.91", "255.255.255.0"),
        discovery.NetworkInterface("en16", "169.254.160.238", "255.255.0.0"),
    )

    report = "\n".join(discovery.translation_network_diagnostics(interfaces, "192.168.33.1"))

    assert "en16 has self-assigned IPv4 169.254.160.238" in report
    assert "No active IPv4 adapter shares a subnet with 192.168.33.1" in report
    assert "192.168.33.2" in report
    assert "router and DNS blank" in report


def test_compatible_windows_ethernet_address_does_not_report_subnet_mismatch() -> None:
    interfaces = (
        discovery.NetworkInterface("Ethernet 2", "192.168.33.2", "255.255.255.0"),
    )

    assert discovery.translation_network_diagnostics(interfaces, "192.168.33.1") == ()


def test_computer_using_controller_address_reports_conflict() -> None:
    interfaces = (
        discovery.NetworkInterface("en16", "192.168.33.1", "255.255.255.0"),
    )

    assert "Address conflict" in discovery.translation_network_diagnostics(interfaces, "192.168.33.1")[0]


def test_hostname_does_not_generate_unfounded_subnet_diagnosis() -> None:
    assert discovery.translation_network_diagnostics((), "translation.local") == ()


class MCodeSocket:
    """A fragmented TCP stream including the controller's command echoes."""

    def __init__(self, replies=None):
        self.replies = replies or {
            "PR PN": "LMDCE571C",
            "PR VR": "6.018",
            "PR MS": "256",
            "PR EE": "0",
        }
        self.received = bytearray()
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def settimeout(self, value):
        assert 0 < value <= 1

    def sendall(self, data):
        self.sent.append(data)
        command = data.decode("ascii").strip()
        reply = self.replies[command]
        self.received.extend(f">{command}\r\n{reply}\r\n".encode("ascii"))

    def recv(self, _size):
        data = bytes(self.received[:3])
        del self.received[:3]
        return data


def test_translation_probe_verifies_model_using_only_print_queries(monkeypatch) -> None:
    connection = MCodeSocket()
    monkeypatch.setattr(discovery.socket, "create_connection", lambda *args, **kwargs: connection)

    endpoint = discovery._probe_translation("192.168.33.7", 503)

    assert endpoint == discovery.TranslationEndpoint("192.168.33.7", 503, "LMDCE571C", "6.018")
    assert connection.sent == [b"PR PN\r", b"PR VR\r", b"PR MS\r", b"PR EE\r"]
    assert connection.closed


def test_translation_probe_accepts_labelled_mcode_values(monkeypatch) -> None:
    connection = MCodeSocket({
        "PR PN": 'PN = "MDI341"', "PR VR": 'VR = "1.2"',
        "PR MS": "MS=256", "PR EE": "EE = 0",
    })
    monkeypatch.setattr(discovery.socket, "create_connection", lambda *args, **kwargs: connection)

    assert discovery._probe_translation("192.168.33.7", 503) == (
        discovery.TranslationEndpoint("192.168.33.7", 503, "MDI341", "1.2")
    )


def test_translation_probe_accepts_installed_lmdce423_firmware_reply(monkeypatch) -> None:
    # Captured from the installed controller with read-only TCP queries.
    connection = MCodeSocket({
        "PR PN": "LMDCE423",
        "PR VR": "LMDCM 5.017, Hw: 2.8",
        "PR MS": "256",
        "PR EE": "0",
    })
    monkeypatch.setattr(discovery.socket, "create_connection", lambda *args, **kwargs: connection)

    assert discovery._probe_translation("192.168.33.1", 503) == (
        discovery.TranslationEndpoint("192.168.33.1", 503, "LMDCE423", "LMDCM 5.017, Hw: 2.8")
    )
    assert connection.sent == [b"PR PN\r", b"PR VR\r", b"PR MS\r", b"PR EE\r"]


@pytest.mark.parametrize("replies", [
    {"PR PN": "1"},
    {"PR PN": "OTHER-DEVICE"},
    {"PR PN": "MDI341", "PR VR": "ERROR"},
    {"PR PN": "MDI341", "PR VR": "1.0", "PR MS": "garbage", "PR EE": "0"},
    {"PR PN": "MDI341", "PR VR": "1.0", "PR MS": "256", "PR EE": "2"},
])
def test_open_tcp_port_or_bad_response_is_not_an_identity(monkeypatch, replies) -> None:
    connection = MCodeSocket(replies)
    monkeypatch.setattr(discovery.socket, "create_connection", lambda *args, **kwargs: connection)

    assert discovery._probe_translation("192.168.33.7", 503) is None
    assert connection.closed


def test_udp_broadcast_only_sends_part_number_read(monkeypatch) -> None:
    class DatagramSocket(MCodeSocket):
        def __init__(self):
            super().__init__()
            self.bound = None
            self.calls = 0

        def setsockopt(self, *args):
            pass

        def bind(self, address):
            self.bound = address

        def sendto(self, data, destination):
            self.sent.append((data, destination))

        def recvfrom(self, _size):
            self.calls += 1
            if self.calls == 1:
                return b"LMDCE571C\r\n", ("192.168.33.7", 503)
            if self.calls == 2:
                return b"OTHER", ("192.168.33.9", 503)
            cancel.set()
            raise TimeoutError

    cancel = Event()
    connection = DatagramSocket()
    monkeypatch.setattr(discovery.socket, "socket", lambda *args: connection)

    hosts = discovery._broadcast_translation(
        discovery.NetworkInterface("en7", "192.168.33.2", "255.255.255.0"), (503,), cancel
    )

    assert hosts == ("192.168.33.7",)
    assert connection.bound == ("192.168.33.2", 0)
    assert set(connection.sent) == {
        (b"PR PN\r", ("255.255.255.255", 503)),
        (b"PR PN\r", ("192.168.33.255", 503)),
    }
    assert connection.closed


def fake_scan_environment(monkeypatch):
    monkeypatch.setattr(discovery, "discover_serial_devices", lambda **kwargs: discovery.DiscoveredPorts())
    monkeypatch.setattr(discovery, "list_network_interfaces", lambda: (
        discovery.NetworkInterface("Ethernet", "192.168.33.2", "255.255.255.0"),
    ))
    monkeypatch.setattr(discovery, "network_candidates", lambda *args: (("192.168.33.1",), ()))


def test_verified_saved_tcp_endpoint_skips_broadcast_and_subnet_discovery(monkeypatch):
    calls = []
    serial = discovery.DiscoveredPorts(generator="COM7")
    def serial_check(**kwargs):
        assert kwargs["preferred"] == {"generator": "COM7"}
        return serial
    monkeypatch.setattr(discovery, "discover_serial_devices", serial_check)
    def probe(host, port):
        calls.append((host, port))
        return discovery.TranslationEndpoint(host, port, "LMDCE423", "5.017")
    monkeypatch.setattr(discovery, "_probe_translation", probe)
    monkeypatch.setattr(discovery, "list_network_interfaces", lambda: pytest.fail("no broad scan needed"))
    result = discovery.discover_devices(translation_host="192.168.33.9", translation_port=504,
        prefer_saved=True, preferred_serial={"generator": "COM7"})
    assert calls == [("192.168.33.9", 504)]
    assert result.serial is serial
    assert result.translations[0].host == "192.168.33.9"
    assert "network scan skipped" in result.report()


def test_failed_cached_tcp_check_activates_ethernet_fallback(monkeypatch):
    fake_scan_environment(monkeypatch)
    calls = []
    monkeypatch.setattr(discovery, "_broadcast_translation", lambda *args: ("192.168.33.7",))
    def probe(host, port):
        calls.append((host, port))
        if host == "192.168.33.7":
            return discovery.TranslationEndpoint(host, port, "LMDCE423", "5.017")
        return None
    monkeypatch.setattr(discovery, "_probe_translation", probe)
    result = discovery.discover_devices(prefer_saved=True)
    assert calls[0] == ("192.168.33.1", 503)
    assert result.translations[0].host == "192.168.33.7"
    assert result.interfaces


def test_cancel_after_saved_tcp_check_discards_endpoint(monkeypatch):
    fake_scan_environment(monkeypatch)
    cancel = Event()
    def probe(host, port):
        cancel.set()
        return discovery.TranslationEndpoint(host, port, "LMDCE423", "5.017")
    monkeypatch.setattr(discovery, "_probe_translation", probe)
    result = discovery.discover_devices(prefer_saved=True, cancel=cancel)
    assert result.cancelled
    assert result.translations == ()


def test_broadcast_hosts_get_tcp_verified_and_live_controller_is_skipped(monkeypatch) -> None:
    fake_scan_environment(monkeypatch)
    monkeypatch.setattr(discovery, "_broadcast_translation", lambda *args: ("192.168.33.7",))
    calls = []

    def probe(host, port):
        calls.append((host, port))
        return discovery.TranslationEndpoint(host, port, "MDI341", "1.0")

    monkeypatch.setattr(discovery, "_probe_translation", probe)
    result = discovery.discover_devices(reserved_translation=(("192.168.33.1", 503),))

    assert calls == [("192.168.33.7", 503)]
    assert result.translations[0].host == "192.168.33.7"


def test_udp_error_falls_back_to_tcp_and_reports_missing_device(monkeypatch) -> None:
    fake_scan_environment(monkeypatch)

    def broadcast(*args):
        raise OSError("blocked")

    monkeypatch.setattr(discovery, "_broadcast_translation", broadcast)
    monkeypatch.setattr(discovery, "_probe_translation", lambda *args: None)
    result = discovery.discover_devices()

    assert result.translations == ()
    assert "trying TCP" in result.report()
    assert "subnet" in result.report()


def test_serial_inventory_error_still_scans_network_and_preserves_serial_fields(monkeypatch) -> None:
    fake_scan_environment(monkeypatch)

    def unavailable(**kwargs):
        raise OSError("serial inventory blocked")

    monkeypatch.setattr(discovery, "discover_serial_devices", unavailable)
    monkeypatch.setattr(discovery, "_broadcast_translation", lambda *args: ())
    monkeypatch.setattr(discovery, "_probe_translation", lambda host, port: (
        discovery.TranslationEndpoint(host, port, "MDI341", "1.0")
    ))

    result = discovery.discover_devices()
    settings = discovered_connection_settings(ConnectionSettings(generator_port="COM9"), result)

    assert "inventory blocked" in result.report()
    assert settings.generator_port == "COM9"
    assert settings.translation_host == "192.168.33.1"


def test_default_and_alternate_ports_of_one_drive_are_not_ambiguous(monkeypatch) -> None:
    fake_scan_environment(monkeypatch)
    monkeypatch.setattr(discovery, "_broadcast_translation", lambda *args: ())
    monkeypatch.setattr(discovery, "_probe_translation", lambda host, port: (
        discovery.TranslationEndpoint(host, port, "MDI341", "1.0")
    ))

    result = discovery.discover_devices(translation_port=504)

    assert len(result.translations) == 1
    assert result.translations[0].port == 504


def test_rescan_replaces_stale_ports_and_preserves_limits_and_control_lock() -> None:
    old = ConnectionSettings(generator_port="old-gen", balance_port="old-balance", allow_controls=False)
    result = discovery.DiscoveredDevices(
        discovery.DiscoveredPorts(generator="COM4", balance="COM5", rotation="COM6"),
        translations=(discovery.TranslationEndpoint("192.168.33.9", 503, "MDI341", "1.0"),),
    )

    settings = discovered_connection_settings(old, result)

    assert (settings.generator_port, settings.balance_port, settings.rotation_port) == ("COM4", "COM5", "COM6")
    assert settings.translation_host == "192.168.33.9"
    assert settings.minimum_position == old.minimum_position
    assert settings.maximum_position == old.maximum_position
    assert settings.maximum_power == old.maximum_power
    assert settings.allow_controls is False


def test_missing_or_ambiguous_matches_clear_stale_unreserved_addresses() -> None:
    old = ConnectionSettings(generator_port="old-gen", balance_port="COM5")
    result = discovery.DiscoveredDevices(
        discovery.DiscoveredPorts(reserved=("COM5",)),
        translations=(
            discovery.TranslationEndpoint("192.168.33.8", 503, "MDI341", "1.0"),
            discovery.TranslationEndpoint("192.168.33.9", 503, "MDI341", "1.0"),
        ),
    )

    settings = discovered_connection_settings(old, result)

    assert settings.generator_port == ""
    assert settings.balance_port == "COM5"
    assert settings.translation_host == ""
    assert discovered_connection_settings(old, result, keep_translation=True).translation_host == old.translation_host


def test_pre_cancelled_discovery_never_enumerates_network(monkeypatch) -> None:
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(discovery.list_ports, "comports", lambda: [])

    def unexpected():
        pytest.fail("cancelled scan must not start network discovery")

    monkeypatch.setattr(discovery, "list_network_interfaces", unexpected)

    result = discovery.discover_devices(cancel=cancel)

    assert result.cancelled


def test_generator_probe_has_no_write_permissions_and_closes_on_failure(monkeypatch) -> None:
    calls = []

    class Generator:
        def __init__(self, settings):
            assert settings.writes_enabled is False
            assert settings.mode_changes_enabled is False
            assert settings.trials == 1
            assert settings.timeout_seconds == 0.75

        def read_raw_response(self, function):
            calls.append(function)
            raise TimeoutError("no reply")

        def close(self):
            calls.append("close")

    monkeypatch.setattr(discovery, "SerialTruHeatGenerator", Generator)

    result = discovery._probe_generator("COM8")

    assert not result
    assert "attempt 2: TimeoutError: no reply" in result.detail
    assert calls == [READ_SETPOINT, "close", READ_SETPOINT, "close"]


def test_generator_identity_does_not_depend_on_a_second_mode_read(monkeypatch) -> None:
    calls = []

    class Generator:
        def __init__(self, settings):
            pass

        def read_raw_response(self, function):
            calls.append(function)
            return bytes.fromhex("00 43 00 00 43")

        def read_regulation_mode(self):
            pytest.fail("mode read is not required for discovery")

        def close(self):
            calls.append("close")

    monkeypatch.setattr(discovery, "SerialTruHeatGenerator", Generator)

    result = discovery._probe_generator("/dev/cu.usbserial-1320")

    assert result
    assert "00 43 00 00 43" in result.detail
    assert calls == [READ_SETPOINT, "close"]


def test_generator_retries_a_corrupt_reply_with_a_fresh_connection(monkeypatch) -> None:
    calls = []

    class Generator:
        def __init__(self, settings):
            self.responses = iter((bytes.fromhex("00 43 00 00 00"), encode_frame(0x43, 2048)))

        def read_raw_response(self, function):
            calls.append(function)
            return next(self.responses)

        def close(self):
            calls.append("close")

    monkeypatch.setattr(discovery, "SerialTruHeatGenerator", Generator)

    assert discovery._probe_generator("COM8")
    assert calls == [READ_SETPOINT, "close", READ_SETPOINT, "close"]


@pytest.mark.parametrize("reply", [
    bytes.fromhex("00 43 00 00 00"),  # Wrong checksum.
    encode_frame(0x4D, 2),  # Valid checksum, wrong function.
    encode_frame(0x43, address=1),  # Wrong device address.
    b"\xff\xbf",  # Incomplete, as seen on an unrelated port previously.
])
def test_generator_probe_still_rejects_invalid_identity_frames(monkeypatch, reply) -> None:
    class Generator:
        def __init__(self, settings):
            pass

        def read_raw_response(self, function):
            return reply

        def close(self):
            pass

    monkeypatch.setattr(discovery, "SerialTruHeatGenerator", Generator)

    assert not discovery._probe_generator("COM8")


def test_generator_failures_report_only_still_unidentified_ports(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "_probe_generator", lambda port: discovery.SerialProbeResult(
        False, f"{port}: no valid generator reply",
    ))
    monkeypatch.setattr(discovery, "_probe_rotation", lambda port: port == "rotation-port")
    monkeypatch.setattr(discovery, "_probe_balance", lambda port: port == "balance-port")

    result = discovery.discover_serial_devices(("unknown-port", "rotation-port", "balance-port"))

    assert result.diagnostics == ("unknown-port: no valid generator reply",)

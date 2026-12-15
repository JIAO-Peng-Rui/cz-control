"""Bounded, read-only discovery of the supported furnace instruments.

No OS-specific port names or shell commands are used. Network discovery uses
MCode print queries, never configuration, reset, enable or motion commands.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import re
import socket
from threading import Event
import time
from typing import Callable, Iterable, Mapping

import psutil
from serial.tools import list_ports

from cz_control.devices.balance import SerialBalance, SerialSettings
from cz_control.devices.generator import GeneratorSerialSettings, SerialTruHeatGenerator
from cz_control.devices.generator.protocol import READ_SETPOINT, decode_frame, response_function
from cz_control.devices.rotation import RotationSerialSettings, SerialRotationMotor


@dataclass(frozen=True, slots=True)
class DiscoveredPorts:
    generator: str = ""
    balance: str = ""
    rotation: str = ""
    unknown: tuple[str, ...] = ()
    available: tuple[str, ...] = ()
    reserved: tuple[str, ...] = ()
    matches: tuple[tuple[str, str], ...] = ()
    diagnostics: tuple[str, ...] = ()
    inventory_error: str = ""


@dataclass(frozen=True, slots=True)
class SerialProbeResult:
    matched: bool
    detail: str

    def __bool__(self) -> bool:
        return self.matched


Progress = Callable[[str], None]
DEFAULT_TRANSLATION_HOST = "192.168.33.1"
MAX_SUBNET_HOSTS = 1024
NETWORK_WORKERS = 24


@dataclass(frozen=True, slots=True)
class NetworkInterface:
    name: str
    address: str
    netmask: str

    @property
    def ipv4(self) -> IPv4Interface:
        return IPv4Interface(f"{self.address}/{self.netmask}")


@dataclass(frozen=True, slots=True)
class TranslationEndpoint:
    host: str
    port: int
    part_number: str
    firmware: str


@dataclass(frozen=True, slots=True)
class DiscoveredDevices:
    serial: DiscoveredPorts
    interfaces: tuple[NetworkInterface, ...] = ()
    translations: tuple[TranslationEndpoint, ...] = ()
    diagnostics: tuple[str, ...] = ()
    cancelled: bool = False

    def report(self) -> str:
        lines = ["Serial ports: " + (", ".join(self.serial.available) or "none")]
        for role, port in self.serial.matches:
            lines.append(f"{role.title()}: {port}")
        for role in ("generator", "balance", "rotation"):
            if not any(match[0] == role for match in self.serial.matches):
                lines.append(f"{role.title()}: no new match")
        if self.serial.unknown:
            lines.append("Unrecognized/unavailable: " + ", ".join(self.serial.unknown))
        if self.serial.reserved:
            lines.append("In use by monitoring (not probed): " + ", ".join(self.serial.reserved))
        lines.append("Active IPv4 network adapters:")
        lines.extend(f"  {item.name}: {item.ipv4}" for item in self.interfaces)
        if not self.interfaces:
            lines.append("  none listed (network enumeration may have been skipped)")
        for endpoint in self.translations:
            lines.append(
                f"Translation: {endpoint.host}:{endpoint.port} "
                f"({endpoint.part_number}, firmware {endpoint.firmware})"
            )
        lines.extend(self.serial.diagnostics)
        lines.extend(self.diagnostics)
        if self.cancelled:
            lines.append("Scan cancelled; connection fields were not changed.")
        return "\n".join(lines)


def _cancelled(cancel: Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def discover_serial_devices(
    ports: Iterable[str] | None = None,
    *,
    reserved: Iterable[str] = (),
    cancel: Event | None = None,
    progress: Progress = lambda _message: None,
    preferred: Mapping[str, str] | None = None,
    roles: Iterable[str] = ("generator", "rotation", "balance"),
) -> DiscoveredPorts:
    """Classify connected serial ports using state-neutral read/identity queries.

    The order is deliberate. A documented generator read is tried first, then
    the Maxon version read, then the balance identity query. Ports already
    identified are never exposed to a different protocol probe.
    """
    # Include native Windows COM ports even when their USB VID is unavailable.
    candidates = tuple(sorted(set(
        ports if ports is not None else (item.device for item in list_ports.comports())
    )))
    reserved_keys = {port.casefold() for port in reserved}
    busy = tuple(port for port in candidates if port.casefold() in reserved_keys)
    remaining = [port for port in candidates if port not in busy]
    matches: list[tuple[str, str]] = []
    diagnostics: list[str] = []
    generator_failures: dict[str, str] = {}
    assigned: dict[str, str] = {}
    claimed_keys: set[str] = set()
    attempted: set[tuple[str, str]] = set()
    requested = set(roles)
    probes = {"generator": _probe_generator, "rotation": _probe_rotation, "balance": _probe_balance}
    # Verify each remembered port using only its own device's read-only probe.
    # Do not enumerate/probe every candidate when these checks all succeed.
    for role in ("generator", "rotation", "balance"):
        port = (preferred or {}).get(role, "")
        if role not in requested or not port or port.casefold() in reserved_keys | claimed_keys:
            continue
        port = next((candidate for candidate in candidates if candidate.casefold() == port.casefold()), port)
        if _cancelled(cancel):
            break
        progress(f"Checking remembered {role} on {port}…")
        attempted.add((role, port.casefold()))
        result = probes[role](port)
        if isinstance(result, SerialProbeResult):
            diagnostics.append(result.detail)
        if result:
            remaining = [candidate for candidate in remaining if candidate.casefold() != port.casefold()]
            claimed_keys.add(port.casefold())
            matches.append((role, port))
            assigned[role] = port
        else:
            diagnostics.append(f"Remembered {role} port {port} did not verify; searching for that device.")
    for role, probe in (
        ("generator", _probe_generator),
        ("rotation", _probe_rotation),
        ("balance", _probe_balance),
    ):
        if role not in requested or role in assigned:
            continue
        found: list[str] = []
        for port in tuple(remaining):
            if _cancelled(cancel):
                break
            if (role, port.casefold()) in attempted:
                continue
            progress(f"Checking {port} for {role}…")
            result = probe(port)
            if isinstance(result, SerialProbeResult):
                if result.matched:
                    diagnostics.append(result.detail)
                elif role == "generator":
                    generator_failures[port] = result.detail
            if result:
                remaining.remove(port)
                found.append(port)
                matches.append((role, port))
        # Never silently select one of two devices of the same kind.
        assigned[role] = found[0] if len(found) == 1 else ""
        if len(found) > 1:
            diagnostics.append(
                f"Multiple {role} devices found ({', '.join(found)}); select its port manually."
            )
    # Failures on subsequently identified balances/motors are expected protocol
    # mismatches. Show actionable errors only for still-unidentified ports.
    diagnostics.extend(generator_failures[port] for port in remaining if port in generator_failures)
    return DiscoveredPorts(
        generator=assigned.get("generator", ""), balance=assigned.get("balance", ""),
        rotation=assigned.get("rotation", ""), unknown=tuple(remaining),
        available=candidates, reserved=busy, matches=tuple(matches),
        diagnostics=tuple(diagnostics),
    )


def _probe_generator(port: str) -> SerialProbeResult:
    """Identify by the same validated nominal-value read as find_generator.py.

    Identification is independent of regulation mode and percentage scaling.
    In particular, a failed second status read must not hide a generator that
    has already answered the documented identity probe correctly.
    """
    device = SerialTruHeatGenerator(
        GeneratorSerialSettings(
            port=port,
            timeout_seconds=0.75,
            trials=1,
            setpoint_scale=10000,
            writes_enabled=False,
            mode_changes_enabled=False,
        )
    )
    errors: list[str] = []
    for attempt in range(1, 3):
        try:
            response = device.read_raw_response(READ_SETPOINT)
            decode_frame(response, expected_function=response_function(READ_SETPOINT))
            return SerialProbeResult(
                True,
                f"Generator confirmed on {port}: nominal-value reply "
                f"{response.hex(' ').upper()} (address/function/checksum valid).",
            )
        except Exception as error:
            errors.append(f"attempt {attempt}: {type(error).__name__}: {error}")
        finally:
            device.close()
    return SerialProbeResult(
        False, f"Generator read-only probe on {port} failed: {'; '.join(errors)}",
    )


def list_network_interfaces() -> tuple[NetworkInterface, ...]:
    """Enumerate active IPv4 NICs on Windows and macOS, including USB Ethernet.

    Wi-Fi is included too: identifying NIC type by its OS-specific name is not
    reliable. Loopback and point-to-point VPN addresses are excluded.
    """
    stats = psutil.net_if_stats()
    result: list[NetworkInterface] = []
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for address in addresses:
            if address.family != socket.AF_INET or not address.netmask or address.ptp:
                continue
            item = NetworkInterface(name, address.address, address.netmask)
            try:
                ip = item.ipv4.ip
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast):
                result.append(item)
    return tuple(sorted(set(result), key=lambda item: (item.name, item.address)))


def network_candidates(
    interfaces: Iterable[NetworkInterface],
    configured_host: str = "",
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Search small attached subnets; bound large networks to the local /24.

    Broadcast discovery covers the entire attached subnet first. The sweep is
    a fallback for firmware/firewalls that do not answer UDP print queries.
    """
    interfaces = tuple(interfaces)
    local_ips = {item.address for item in interfaces}
    candidates = {DEFAULT_TRANSLATION_HOST}
    if configured_host:
        candidates.add(configured_host)
    notes: list[str] = []
    networks: set[IPv4Network] = set()
    for item in interfaces:
        network = item.ipv4.network
        if network.num_addresses > MAX_SUBNET_HOSTS:
            network = IPv4Network(f"{item.address}/24", strict=False)
            notes.append(
                f"{item.name}: UDP broadcast queried {item.ipv4.network}; "
                f"TCP fallback is limited to {network} plus known addresses."
            )
        networks.add(network)
    for network in networks:
        candidates.update(str(ip) for ip in network.hosts())
    candidates.difference_update(local_ips)
    return tuple(sorted(candidates)), tuple(notes)


def translation_network_diagnostics(
    interfaces: Iterable[NetworkInterface], host: str,
) -> tuple[str, ...]:
    """Explain direct-cable addressing problems using observed adapter settings.

    An off-subnet address may still be reachable through a router, so this is
    reported as a direct-Ethernet configuration issue, not proof of failure.
    """
    try:
        target = IPv4Address(host)
    except ValueError:
        return ()  # A configured hostname needs resolver/routing diagnostics.
    interfaces = tuple(interfaces)
    notes: list[str] = []
    for interface in interfaces:
        if interface.ipv4.ip == target:
            notes.append(
                f"Address conflict: {host} is the computer's own address on "
                f"{interface.name}; the controller must have a different address."
            )
        elif interface.ipv4.ip.is_link_local and not target.is_link_local:
            notes.append(
                f"{interface.name} has self-assigned IPv4 {interface.address} "
                f"({interface.netmask}). If this is the controller's Ethernet "
                f"adapter, configure a manual address on the controller's subnet."
            )
    if not any(target in interface.ipv4.network for interface in interfaces):
        notes.append(
            f"No active IPv4 adapter shares a subnet with {host}. A direct "
            "Ethernet cable requires a compatible manual adapter address; "
            "changing USB adapters does not carry over the old adapter's IP settings."
        )
        if target == IPv4Address(DEFAULT_TRANSLATION_HOST):
            notes.append(
                "For a dedicated cable to the default controller: set the computer's "
                "Ethernet IPv4 to an unused 192.168.33.2, subnet mask 255.255.255.0, "
                "with router and DNS blank. Keep the controller at 192.168.33.1:503."
            )
    return tuple(notes)


def _part_number(response: str) -> str:
    # PR PN returns an MDrive/Lexium part number, possibly quoted or labelled.
    match = re.fullmatch(
        r'(?:PN\s*[=:]\s*)?["\']?((?:LMD|MD)[A-Z0-9][A-Z0-9._/\-]*)["\']?',
        response.strip(), re.IGNORECASE,
    )
    return match.group(1) if match else ""


def _mcode_integer(response: str, variable: str) -> int | None:
    match = re.fullmatch(rf"(?:{variable}\s*[=:]\s*)?([+-]?\d+)", response.strip(), re.IGNORECASE)
    return int(match.group(1)) if match else None


def _broadcast_translation(
    interface: NetworkInterface,
    ports: tuple[int, ...],
    cancel: Event | None,
) -> tuple[str, ...]:
    """Discover source IPs with a read-only MCode print over UDP port 503.

    Every source is subsequently verified over TCP; a UDP reply alone never
    assigns an instrument. Binding selects the NIC without platform APIs.
    """
    found: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        connection.bind((interface.address, 0))
        for port in ports:
            for destination in {"255.255.255.255", str(interface.ipv4.network.broadcast_address)}:
                if _cancelled(cancel):
                    return ()
                connection.sendto(b"PR PN\r", (destination, port))
        deadline = time.monotonic() + 0.5
        while not _cancelled(cancel) and (remaining := deadline - time.monotonic()) > 0:
            connection.settimeout(min(remaining, 0.1))
            try:
                data, (host, _port) = connection.recvfrom(1024)
            except TimeoutError:
                continue
            lines = data.decode("ascii", errors="replace").replace("\r", "\n").splitlines()
            if any(_part_number(line) for line in lines):
                found.add(host)
    return tuple(sorted(found))


def _probe_translation(host: str, port: int) -> TranslationEndpoint | None:
    """Require model identity, firmware and valid MCode configuration replies.

    Discovery has a total deadline, including echo handling, so an unrelated
    service cannot hold the scan open by streaming garbage indefinitely.
    """
    try:
        deadline = time.monotonic() + 1.0
        with socket.create_connection((host, port), timeout=0.2) as connection:
            pending = bytearray()

            def query(command: str) -> str:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("MCode identity deadline")
                connection.settimeout(remaining)
                connection.sendall(command.encode("ascii") + b"\r")
                for _ in range(64):
                    while b"\r" not in pending and b"\n" not in pending:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or len(pending) > 1024:
                            raise TimeoutError("MCode identity deadline or oversized response")
                        connection.settimeout(remaining)
                        data = connection.recv(256)
                        if not data:
                            raise ConnectionError("closed MCode connection")
                        pending.extend(data)
                    separator = min(i for i, value in enumerate(pending) if value in (10, 13))
                    line = pending[:separator].decode("ascii").strip().lstrip(">? ").strip()
                    del pending[:separator + 1]
                    if line and line.upper() != command:
                        return line
                raise ValueError("too many MCode echoes")

            part = _part_number(query("PR PN"))
            if not part:
                return None
            firmware = re.sub(r"^VR\s*[=:]\s*", "", query("PR VR"), flags=re.IGNORECASE).strip('"\'')
            # Installed LMDCE423 replies "LMDCM 5.017, Hw: 2.8". The
            # firmware field includes hardware metadata, not just a number.
            if not re.fullmatch(r'[A-Za-z0-9 ,._:/\-]*\d[A-Za-z0-9 ,._:/\-]*', firmware):
                return None
            resolution = _mcode_integer(query("PR MS"), "MS")
            encoder = _mcode_integer(query("PR EE"), "EE")
            if resolution is None or not 1 <= resolution <= 256:
                return None
            if encoder not in {0, 1}:
                return None
            return TranslationEndpoint(host, port, part, firmware)
    except (OSError, ValueError, UnicodeError):
        return None


def discover_devices(
    *,
    translation_host: str = DEFAULT_TRANSLATION_HOST,
    translation_port: int = 503,
    reserved_serial: Iterable[str] = (),
    reserved_translation: Iterable[tuple[str, int]] = (),
    cancel: Event | None = None,
    progress: Progress = lambda _message: None,
    preferred_serial: Mapping[str, str] | None = None,
    prefer_saved: bool = False,
) -> DiscoveredDevices:
    """Scan instruments without touching devices owned by active workers."""
    try:
        serial = discover_serial_devices(reserved=reserved_serial, cancel=cancel, progress=progress,
                                         **({"preferred": preferred_serial} if prefer_saved else {}))
    except OSError as error:
        serial = DiscoveredPorts(
            diagnostics=(f"Could not enumerate serial ports: {error}; serial fields unchanged.",),
            inventory_error=str(error),
        )
    if _cancelled(cancel):
        return DiscoveredDevices(serial, cancelled=True)
    reserved_translation = tuple(reserved_translation)
    if prefer_saved and (translation_host or reserved_translation):
        if any(host == translation_host for host, _port in reserved_translation):
            return DiscoveredDevices(serial, diagnostics=("Existing translation connection retained; not probed twice.",))
        progress(f"Checking remembered translation at {translation_host}:{translation_port}…")
        endpoint = _probe_translation(translation_host, translation_port)
        if _cancelled(cancel):
            return DiscoveredDevices(serial, cancelled=True)
        if endpoint is not None:
            return DiscoveredDevices(serial, translations=(endpoint,),
                                     diagnostics=("Remembered translation address verified; network scan skipped.",))
        progress("Remembered translation address did not verify; searching Ethernet adapters…")
    notes: list[str] = []
    progress("Checking network adapters…")
    try:
        interfaces = list_network_interfaces()
    except (OSError, RuntimeError, psutil.Error) as error:
        interfaces = ()
        notes.append(f"Could not list network adapters: {error}")
    hosts, scope_notes = network_candidates(interfaces, translation_host)
    notes.extend(scope_notes)
    hosts = set(hosts)
    ports = tuple(dict.fromkeys((translation_port, 503)))
    reserved = set(reserved_translation)
    if reserved:
        notes.append("Active translation TCP connection was not reopened; use Demo for a full rescan.")
    for interface in interfaces:
        if _cancelled(cancel):
            break
        progress(f"Searching {interface.name} ({interface.address})…")
        try:
            hosts.update(_broadcast_translation(interface, ports, cancel))
        except OSError as error:
            notes.append(f"{interface.name}: UDP discovery unavailable ({error}); trying TCP.")
    candidates = [
        host for host in sorted(hosts)
        # A second TCP session can displace an existing controller connection.
        if host not in {item[0] for item in reserved}
    ]
    found: list[TranslationEndpoint] = []
    progress(f"Checking {len(candidates)} network addresses for Lexium MDrive…")
    with ThreadPoolExecutor(max_workers=NETWORK_WORKERS, thread_name_prefix="cz-discover") as pool:
        def probe(host: str) -> TranslationEndpoint | None:
            # Never open two connections to a single drive simultaneously.
            for port in ports:
                if _cancelled(cancel):
                    return None
                endpoint = _probe_translation(host, port)
                if endpoint is not None:
                    return endpoint
            return None

        futures = [pool.submit(probe, host) for host in candidates]
        for count, future in enumerate(as_completed(futures), start=1):
            if _cancelled(cancel):
                for pending in futures:
                    pending.cancel()
                break
            endpoint = future.result()
            if endpoint is not None:
                found.append(endpoint)
            if count % 25 == 0:
                progress(f"Checked {count}/{len(candidates)} network addresses…")
    translations = tuple(sorted(found, key=lambda item: item.host))
    if len(translations) > 1:
        notes.append("Multiple translation controllers found; select its address manually.")
    elif not translations and not reserved and not _cancelled(cancel):
        notes.extend(translation_network_diagnostics(
            interfaces, translation_host or DEFAULT_TRANSLATION_HOST,
        ))
        notes.append(
            "Translation not found. Check power/cable and the Ethernet adapter IPv4 subnet. "
            "For the default controller, use an unused 192.168.33.x address (not .1) "
            "on the adapter. Discovery does not change computer or device IP settings."
        )
    return DiscoveredDevices(
        serial, interfaces, translations, tuple(notes), cancelled=_cancelled(cancel)
    )


def _probe_rotation(port: str) -> bool:
    device = SerialRotationMotor(
        RotationSerialSettings(port=port, timeout_seconds=0.2, trials=1)
    )
    try:
        device.identify()
        return True
    except Exception:
        return False
    finally:
        device.close()


def _probe_balance(port: str) -> bool:
    device = SerialBalance(
        SerialSettings(
            port=port,
            timeout_seconds=0.35,
            stable_operation_timeout_seconds=0.35,
        )
    )
    try:
        # Earlier binary probes may have left an unterminated byte in the
        # balance's UART input. The first CRLF-terminated I2 safely flushes
        # that malformed line; a second I2 then receives the real identity.
        for _attempt in range(2):
            try:
                if device.identify().startswith("I2 A"):
                    return True
            except Exception:
                pass
        return False
    finally:
        device.close()

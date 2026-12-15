from cz_control.gui.connection_help import translation_network_help
from cz_control.gui.discovery import NetworkInterface


def test_mac_help_uses_observed_adapter_and_distinguishes_pc_and_controller() -> None:
    text = translation_network_help(
        "192.168.33.1", 503,
        (NetworkInterface("en16", "169.254.160.238", "255.255.0.0"),),
        platform="darwin",
    )

    assert "en16: 169.254.160.238" in text
    assert "self-assigned" in text
    assert "Computer IP: 192.168.33.2" in text
    assert "Controller IP in CZ Control: 192.168.33.1" in text
    assert "System Settings → Network" in text
    assert "Configure IPv4: Manually" in text
    assert "click Detect devices again" in text


def test_windows_help_explains_static_ipv4_and_subnet_prefix() -> None:
    text = translation_network_help("192.168.33.1", 503, (), platform="win32")

    assert "IP assignment → Edit → Manual → IPv4" in text
    assert "prefix length 24" in text
    assert "No active IPv4 adapters" in text
    assert "System Settings" not in text


def test_nondefault_controller_address_is_not_replaced_with_factory_example() -> None:
    text = translation_network_help("10.0.5.9", 504, (), platform="win32")

    assert "Controller address to reach: 10.0.5.9   TCP port: 504" in text
    assert "Use its known IP/subnet settings" in text
    assert "only the factory-address example" in text


def test_blank_host_still_provides_default_controller_recovery_steps() -> None:
    text = translation_network_help("", 503, (), platform="darwin")

    assert "Controller address to reach: 192.168.33.1" in text
    assert "Translation host if the field is blank" in text

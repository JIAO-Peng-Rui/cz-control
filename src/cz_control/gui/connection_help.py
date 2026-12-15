"""Operator-facing instructions for the translation controller's Ethernet link."""

from typing import Iterable

from .discovery import DEFAULT_TRANSLATION_HOST, NetworkInterface, translation_network_diagnostics


def translation_network_help(
    host: str,
    port: int,
    interfaces: Iterable[NetworkInterface],
    *,
    platform: str,
) -> str:
    host = host or DEFAULT_TRANSLATION_HOST
    interfaces = tuple(interfaces)
    lines = [
        "Translation Ethernet setup",
        "",
        f"Controller address to reach: {host}   TCP port: {port}",
        "",
        "The controller's address and the computer's Ethernet address are different "
        "settings. For a direct cable, both must share a subnet and use different IP "
        "addresses. Replacing a USB Ethernet adapter may require setting up its IP again.",
        "",
        "Adapters observed during the last scan:",
    ]
    lines.extend(f"  {item.name}: {item.address}, mask {item.netmask}" for item in interfaces)
    if not interfaces:
        lines.append("  No active IPv4 adapters were reported. Check the Ethernet cable and adapter.")
    notes = translation_network_diagnostics(interfaces, host)
    if notes:
        lines.extend(("", "What the scan observed:", *notes))
    lines.extend(("", "For the controller's original 192.168.33.1 address:",
                  "  Computer Ethernet IPv4: Manually / Static",
                  "  Computer IP: 192.168.33.2 (if unused on that cable/network)",
                  "  Subnet mask: 255.255.255.0 (prefix length 24)",
                  "  Router / gateway and DNS: leave blank for the dedicated cable",
                  "  Controller IP in CZ Control: 192.168.33.1; TCP port: 503"))
    if host != DEFAULT_TRANSLATION_HOST:
        lines.extend(("", f"Your selected controller address is {host}, not the original address. "
                      "Use its known IP/subnet settings; the numbers above are only the factory-address example."))
    lines.extend(("", "Where to enter the computer's settings:"))
    if platform == "darwin":
        lines.append(
            "macOS: System Settings → Network → select the USB Ethernet adapter → "
            "Details → TCP/IP → Configure IPv4: Manually. Enter the computer IP "
            "and subnet mask, then click OK / Apply."
        )
    elif platform == "win32":
        lines.append(
            "Windows: Settings → Network & internet → Ethernet → select the adapter → "
            "IP assignment → Edit → Manual → IPv4. Enter the computer IP and "
            "subnet mask (or prefix length 24), then Save."
        )
    else:
        lines.append(
            "Open the operating system's network settings, select the controller's "
            "Ethernet adapter, and enter a compatible manual IPv4 address and subnet mask."
        )
    lines.extend(("", "Apply these values to the Ethernet adapter connected to the motor; "
                  "leave your internet/Wi-Fi connection as it is.",
                  "", "Then return to CZ Control, enter the controller address in Translation "
                  "host if the field is blank, and click Detect devices again. Review the "
                  "result before choosing Connect physical.",
                  "", "If the adapter already has compatible settings, check controller power, "
                  "the cable, the configured controller IP, and whether another program has "
                  "the controller connection open. If necessary, check local-network/firewall "
                  "access for CZ Control. Address discovery does not change networking or "
                  "the motor's configuration."))
    return "\n".join(lines)

"""
connect: everything about getting other people's phones to this PC. Which
address to give them, how many can join, and the QR codes for the poster.
"""

import io
import socket
import subprocess

HOTSPOT_PREFIX = "192.168.137."
DEFAULT_HOTSPOT_LIMIT = 8  # what Windows Mobile Hotspot allows out of the box


def list_addresses() -> list[str]:
    """Every IPv4 address another device could possibly use to reach this PC."""
    try:
        addrs = socket.gethostbyname_ex(socket.gethostname())[2]
    except Exception:
        addrs = []
    return [a for a in addrs if not a.startswith(("127.", "169.254."))]


def default_route_address() -> str | None:
    """The address on the network this PC itself would use. Sends nothing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            address = s.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith(("127.", "169.254.", "0.")) else address


def primary_address(using_hotspot: bool) -> str:
    """
    The one address to show people. With the PC's own hotspot that is the
    hotspot's address. Through a router it is the router's network, even if a
    hotspot adapter is also present.
    """
    addrs = list_addresses()
    on_hotspot = [a for a in addrs if a.startswith(HOTSPOT_PREFIX)]
    if using_hotspot and on_hotspot:
        return on_hotspot[0]
    routed = default_route_address()
    if routed and not routed.startswith(HOTSPOT_PREFIX):
        return routed
    others = [a for a in addrs if not a.startswith(HOTSPOT_PREFIX)]
    return (others or on_hotspot or [routed or "127.0.0.1"])[0]


def portal_url(address: str, port: int) -> str:
    return f"http://{address}" + ("" if port == 80 else f":{port}")


def wifi_qr_text(ssid: str, password: str) -> str:
    """The text phones recognise as "join this Wi-Fi network"."""
    def esc(value):
        for char in '\\;,:"':
            value = value.replace(char, "\\" + char)
        return value

    if not password:
        return f"WIFI:T:nopass;S:{esc(ssid)};;"
    return f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};;"


def qr_svg(text: str, scale: int = 6) -> str | None:
    """An inline SVG QR code, or None if the QR library isn't available."""
    try:
        import segno
    except ImportError:
        return None
    buf = io.BytesIO()
    segno.make(text, error="m").save(
        buf, kind="svg", scale=scale, border=4, dark="#000000", light="#ffffff",
        xmldecl=False, nl=False)
    return buf.getvalue().decode("utf-8")


_COUNT_SCRIPT = """
$p = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles() | Select-Object -First 1
if ($p) {
    $m = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
    Write-Output "$($m.ClientCount)/$($m.MaxClientCount)"
}
"""


def hotspot_places() -> tuple[int, int] | None:
    """(used, maximum) as Windows reports them for its Mobile Hotspot."""
    from core.hotspot import _NO_WINDOW, _WINRT_PRELUDE

    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", _WINRT_PRELUDE + _COUNT_SCRIPT],
            capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
        used, maximum = result.stdout.strip().split("/")
        return int(used), int(maximum)
    except Exception:
        return None

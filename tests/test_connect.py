"""Which address to give people, and the codes on the join poster."""

import core.connect as connect


def _network(monkeypatch, addresses, routed):
    monkeypatch.setattr(connect, "list_addresses", lambda: addresses)
    monkeypatch.setattr(connect, "default_route_address", lambda: routed)


def test_hotspot_address_wins_only_when_the_hotspot_is_in_use(monkeypatch):
    _network(monkeypatch, ["192.168.1.20", "192.168.137.1"], "192.168.1.20")
    assert connect.primary_address(using_hotspot=True) == "192.168.137.1"
    assert connect.primary_address(using_hotspot=False) == "192.168.1.20"


def test_router_without_internet_still_gives_its_address(monkeypatch):
    _network(monkeypatch, ["192.168.0.5"], None)
    assert connect.primary_address(False) == "192.168.0.5"


def test_no_network_at_all(monkeypatch):
    _network(monkeypatch, [], None)
    assert connect.primary_address(False) == "127.0.0.1"


def test_portal_url_hides_the_standard_port():
    assert connect.portal_url("10.0.0.2", 80) == "http://10.0.0.2"
    assert connect.portal_url("10.0.0.2", 8000) == "http://10.0.0.2:8000"


def test_wifi_code_escapes_special_characters():
    assert connect.wifi_qr_text('My;Hub', 'a:b,c"d\\e') == 'WIFI:T:WPA;S:My\\;Hub;P:a\\:b\\,c\\"d\\\\e;;'
    assert connect.wifi_qr_text("Open", "") == "WIFI:T:nopass;S:Open;;"


def test_qr_code_is_a_picture():
    svg = connect.qr_svg("http://192.168.1.10:8000")
    assert svg.startswith("<svg") and "</svg>" in svg


class _Result:
    def __init__(self, stdout):
        self.stdout = stdout


def test_places_are_read_from_windows(monkeypatch):
    monkeypatch.setattr(connect.subprocess, "run", lambda *a, **k: _Result("3/8\n"))
    assert connect.hotspot_places() == (3, 8)
    monkeypatch.setattr(connect.subprocess, "run", lambda *a, **k: _Result(""))
    assert connect.hotspot_places() is None

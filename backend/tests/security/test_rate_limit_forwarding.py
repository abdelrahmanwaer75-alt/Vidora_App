from fastapi import Request

from app.core.security import middleware


def _request(peer: str, headers: dict[str, str] | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/downloads",
        "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()],
        "client": (peer, 50000),
    }
    return Request(scope)


def test_forwarded_header_is_ignored_when_proxies_are_not_trusted(monkeypatch) -> None:
    monkeypatch.setattr(middleware.settings, "trust_forwarded_for", False)
    request = _request("203.0.113.10", {"X-Forwarded-For": "198.51.100.7"})
    assert middleware._client_key(request) == "203.0.113.10"


def test_forwarded_header_is_ignored_from_an_untrusted_peer(monkeypatch) -> None:
    monkeypatch.setattr(middleware.settings, "trust_forwarded_for", True)
    monkeypatch.setattr(middleware.settings, "trusted_proxy_addresses", "10.0.0.0/8")
    request = _request("203.0.113.10", {"X-Forwarded-For": "198.51.100.7"})
    assert middleware._client_key(request) == "203.0.113.10"


def test_real_client_is_used_behind_a_trusted_proxy(monkeypatch) -> None:
    monkeypatch.setattr(middleware.settings, "trust_forwarded_for", True)
    monkeypatch.setattr(middleware.settings, "trusted_proxy_addresses", "10.0.0.0/8")
    request = _request("10.1.2.3", {"X-Forwarded-For": "198.51.100.7, 10.1.2.3"})
    assert middleware._client_key(request) == "198.51.100.7"


def test_a_client_cannot_spoof_its_own_forwarded_address(monkeypatch) -> None:
    monkeypatch.setattr(middleware.settings, "trust_forwarded_for", True)
    monkeypatch.setattr(middleware.settings, "trusted_proxy_addresses", "10.0.0.0/8")
    request = _request("10.1.2.3", {"X-Forwarded-For": "1.2.3.4, 198.51.100.7, 10.1.2.3"})
    assert middleware._client_key(request) == "198.51.100.7"


def test_garbage_forwarded_values_fall_back_to_the_peer(monkeypatch) -> None:
    monkeypatch.setattr(middleware.settings, "trust_forwarded_for", True)
    monkeypatch.setattr(middleware.settings, "trusted_proxy_addresses", "10.0.0.0/8")
    request = _request("10.1.2.3", {"X-Forwarded-For": "not-an-ip"})
    assert middleware._client_key(request) == "10.1.2.3"

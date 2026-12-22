from email.message import EmailMessage as MimeMessage
from typing import Any

from app.core.config import Settings
from app.services.email_service import EmailMessage, EmailService


class FakeSmtp:
    instances: list["FakeSmtp"] = []

    def __init__(self, host: str, port: int, timeout: int | None = None) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.credentials: tuple[str, str] | None = None
        self.messages: list[MimeMessage] = []
        FakeSmtp.instances.append(self)

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def starttls(self) -> None:
        self.started_tls = True

    def login(self, username: str, password: str) -> None:
        self.credentials = (username, password)

    def send_message(self, message: MimeMessage) -> None:
        self.messages.append(message)


class BrokenSmtp(FakeSmtp):
    def login(self, username: str, password: str) -> None:
        raise OSError("relay unreachable")


def build_settings(**overrides: Any) -> Settings:
    return Settings(
        smtp_host=str(overrides.get("smtp_host", "in-v3.mailjet.com")),
        smtp_port=int(overrides.get("smtp_port", 587)),
        smtp_username=str(overrides.get("smtp_username", "api-key")),
        smtp_password=str(overrides.get("smtp_password", "api-secret")),
        email_from=str(overrides.get("email_from", "no-reply@vidora.test")),
        email_from_name=str(overrides.get("email_from_name", "Vidora")),
        public_app_url=str(overrides.get("public_app_url", "https://app.vidora.test")),
    )


def test_verification_email_carries_the_token_link() -> None:
    FakeSmtp.instances.clear()
    service = EmailService(settings=build_settings(), smtp_factory=FakeSmtp)

    assert service.send_verification("user@example.com", "token-123") is True

    client = FakeSmtp.instances[0]
    assert (client.host, client.port) == ("in-v3.mailjet.com", 587)
    assert client.started_tls is True
    assert client.credentials == ("api-key", "api-secret")
    message = client.messages[0]
    assert message["To"] == "user@example.com"
    assert "https://app.vidora.test/verify?token=token-123" in message.get_content()


def test_password_reset_email_uses_the_reset_link() -> None:
    FakeSmtp.instances.clear()
    service = EmailService(settings=build_settings(), smtp_factory=FakeSmtp)

    assert service.send_password_reset("user@example.com", "reset-9") is True

    assert "https://app.vidora.test/reset?token=reset-9" in FakeSmtp.instances[0].messages[0].get_content()


def test_unconfigured_delivery_is_skipped_without_raising() -> None:
    service = EmailService(settings=build_settings(smtp_host=""), smtp_factory=FakeSmtp)

    assert service.enabled is False
    assert service.send(EmailMessage(to="user@example.com", subject="x", text="y")) is False


def test_a_broken_relay_does_not_raise(caplog: Any) -> None:
    service = EmailService(settings=build_settings(), smtp_factory=BrokenSmtp)

    with caplog.at_level("ERROR"):
        assert service.send(EmailMessage(to="user@example.com", subject="x", text="y")) is False
    assert "Email delivery failed" in caplog.text


def test_registration_sends_a_verification_email(monkeypatch: Any) -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import auth as auth_module

    FakeSmtp.instances.clear()
    monkeypatch.setattr(auth_module.email_service, "_settings", build_settings())
    monkeypatch.setattr(auth_module.email_service, "_smtp_factory", FakeSmtp)

    response = TestClient(app).post(
        "/api/v1/auth/register",
        json={"email": "mail-flow@example.com", "password": "CorrectHorseBattery16!"},
    )

    assert response.status_code == 201
    assert FakeSmtp.instances, "registration did not send an email"
    body = FakeSmtp.instances[0].messages[0].get_content()
    assert "/verify?token=" in body

"""The mailing system, against a real SMTP server with encryption and a login."""

from __future__ import annotations

import datetime as dt
import email
import ipaddress
import socket
import ssl
from email.message import EmailMessage
from email.policy import default
from pathlib import Path

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from samples import make_case

from reposleuth import mailer
from reposleuth.evidence import Finding
from reposleuth.mailer import MailError, MailSettings, mail_settings
from reposleuth.report import save
from reposleuth.settings import Settings

FAKE_KEY = "sk-or-v1-" + "0123456789abcdef" * 4


class Mailbox:
    """A mail server for tests. It keeps what it receives."""

    def __init__(self) -> None:
        self.received: list[EmailMessage] = []
        self.envelopes: list[tuple[str, list[str]]] = []

    async def handle_DATA(self, _server, _session, envelope) -> str:
        self.received.append(email.message_from_bytes(envelope.content, policy=default))
        self.envelopes.append((envelope.mail_from, envelope.rcpt_tos))
        return "250 OK"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    names = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
        .add_extension(names, critical=False).sign(key, hashes.SHA256())
    )  # fmt: skip
    folder = tmp_path_factory.mktemp("cert")
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return folder / "cert.pem", folder / "key.pem"


@pytest.fixture
def server(certificate):
    """Start a server; with_tls=False gives one that offers no encryption."""
    running: list[Controller] = []

    def start(with_tls: bool = True) -> tuple[Mailbox, MailSettings, ssl.SSLContext]:
        box = Mailbox()
        context = None
        if with_tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*certificate)

        def login(_server, _session, _envelope, mechanism, data) -> AuthResult:
            good = isinstance(data, LoginPassword) and (data.login, data.password) == (b"me@example.com", b"right")
            return AuthResult(success=good, handled=good or mechanism not in ("LOGIN", "PLAIN"))

        with socket.socket() as probe:  # find a free port
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        controller = Controller(box, hostname="127.0.0.1", port=port, tls_context=context, require_starttls=with_tls,
                                authenticator=login, auth_required=with_tls)  # fmt: skip
        controller.start()
        running.append(controller)
        trust = ssl.create_default_context(cafile=str(certificate[0]))
        settings = MailSettings(
            "127.0.0.1", port, "me@example.com", "right", "me@example.com", ("you@example.com",)
        )
        return box, settings, trust

    yield start
    for controller in running:
        controller.stop()


def test_a_case_arrives_complete(server, tmp_path: Path) -> None:
    box, settings, trust = server()
    case = make_case()
    message = mailer.case_message(case, save(case, tmp_path), settings)
    assert mailer.send(message, settings, trust) == "Email sent to you@example.com"

    mail = box.received[0]
    assert box.envelopes == [("me@example.com", ["you@example.com"])]
    assert mail["Subject"] == "[RepoSleuth] Tested fix ready: Why is x <wrong>?"
    text, html = mail.get_body(("plain",)).get_content(), mail.get_body(("html",)).get_content()
    for part in ("Proven: commit aaaaaaaaaaaa broke it", "x was set to 1.", "Use the right number."):
        assert part in text
        assert part in html
    assert "Why is x &lt;wrong&gt;?" in html  # nothing from a repository can become HTML
    assert {part.get_filename(): "+x = 2" in part.get_content() for part in mail.iter_attachments()} == {
        "report.md": True, "fix.patch": True
    }  # fmt: skip


def test_all_fixes_in_one_email(server) -> None:
    box, settings, trust = server()
    cases = [make_case(id=str(n), question=f"Question {n}") for n in range(3)]
    cases.append(make_case(id="9", question="Not fixed", fix=None))
    mailer.send(mailer.digest_message(cases, settings), settings, trust)
    mail = box.received[0]
    html = mail.get_body(("html",)).get_content()
    assert mail["Subject"] == "[RepoSleuth] All fixes so far (3)"
    assert html.index("Question 2") < html.index("Question 0")  # newest first
    assert "Not fixed" not in html
    assert len(list(mail.iter_attachments())) == 3
    with pytest.raises(MailError, match="no tested fixes"):
        mailer.digest_message(cases[-1:], settings)


def test_the_newest_section_of_a_changelog(server) -> None:
    box, settings, trust = server()
    changelog = (
        "# Changelog\n\n## 0.2.0\n\nBig\none.\n\n### Fixed\n\n- **Search** finds `a|b`\n  again\n- <b>x</b>\n\n"
        "## 0.1.0\n\nOld"
    )
    mailer.send(mailer.changelog_message(changelog, settings), settings, trust)
    html = box.received[0].get_body(("html",)).get_content()
    assert box.received[0]["Subject"] == "[RepoSleuth] What changed in 0.2.0"
    assert ">Big one.</p>" in html
    assert "<b>Search</b> finds" in html
    assert "again</li>" in html
    assert "&lt;b&gt;x" in html
    assert "Old" not in html


def test_nothing_is_sent_without_encryption(server) -> None:
    box, settings, trust = server(with_tls=False)
    message = mailer.digest_message([make_case()], settings)
    with pytest.raises(MailError, match="no encryption"):
        mailer.send(message, settings, trust)
    assert box.received == []


def test_an_unknown_certificate_is_refused(server) -> None:
    box, settings, _ = server()
    with pytest.raises(MailError, match="certificate"):
        mailer.send(mailer.digest_message([make_case()], settings), settings)
    assert box.received == []


def test_a_wrong_password_is_explained(server) -> None:
    box, settings, trust = server()
    wrong = MailSettings(
        settings.host, settings.port, settings.user, "wrong", settings.sender, settings.recipients
    )
    with pytest.raises(MailError, match="did not accept the sign-in") as error:
        mailer.send(mailer.digest_message([make_case()], wrong), wrong, trust)
    assert "Check MAIL_USER" in str(error.value)
    assert box.received == []


def test_a_missing_server_is_explained() -> None:
    nowhere = MailSettings("127.0.0.1", 1, "a@b.c", "x", "a@b.c", ("d@e.f",))
    with pytest.raises(MailError, match="could not be sent"):
        mailer.send(mailer.digest_message([make_case()], nowhere), nowhere)


def test_keys_and_extra_headers_do_not_get_out(tmp_path: Path) -> None:
    settings = MailSettings("h", 587, "a@b.c", "x", "a@b.c", ("d@e.f",))
    question = f"Broken\r\nBcc: thief@example.com {FAKE_KEY}"
    finding = Finding(status="found", root_cause=f"The key {FAKE_KEY} is wrong", commit="a" * 40)
    case = make_case(question=question, finding=finding)
    message = mailer.case_message(case, save(case, tmp_path), settings)
    assert message["Bcc"] is None
    assert "\n" not in message["Subject"]
    assert FAKE_KEY not in str(message)
    for part in message.walk():
        if part.get_content_maintype() == "text":
            assert FAKE_KEY not in part.get_content()


# ---------------------------------------------------------------------- settings


def test_gmail_needs_only_two_settings() -> None:
    mail = mail_settings(Settings({"MAIL_USER": "me@gmail.com", "MAIL_PASSWORD": "abcd efgh ijkl mnop"}))
    assert (mail.host, mail.port, mail.password) == ("smtp.gmail.com", 587, "abcdefghijklmnop")
    assert mail.recipients == ("me@gmail.com",)
    assert "abcd" not in repr(mail)


def test_missing_settings_are_named() -> None:
    with pytest.raises(MailError, match="Add MAIL_USER, MAIL_PASSWORD to"):
        mail_settings(Settings())
    with pytest.raises(MailError, match="Add MAIL_HOST"):
        mail_settings(Settings({"MAIL_USER": "me@work.example", "MAIL_PASSWORD": "x"}))
    with pytest.raises(MailError, match="not an email address"):
        mail_settings(Settings({"MAIL_USER": "me@gmail.com", "MAIL_PASSWORD": "x", "MAIL_TO": "somebody"}))
    assert mail_settings(Settings(), sending=False).recipients == ()  # a preview needs nothing


def test_several_recipients() -> None:
    base = {"MAIL_USER": "me@gmail.com", "MAIL_PASSWORD": "x", "MAIL_TO": "a@x.y, b@x.y;c@x.y"}
    assert mail_settings(Settings(base)).recipients == ("a@x.y", "b@x.y", "c@x.y")
    assert mail_settings(Settings(base), to=["only@x.y"]).recipients == ("only@x.y",)


def test_preview_files(tmp_path: Path) -> None:
    settings = mail_settings(Settings(), sending=False)
    html = mailer.write_preview(mailer.digest_message([make_case()], settings), tmp_path / "sub" / "mail")
    assert "Why is x" in html.read_text(encoding="utf-8")
    parsed = email.message_from_bytes(html.with_suffix(".eml").read_bytes(), policy=default)
    assert parsed["Subject"] == "[RepoSleuth] All fixes so far (1)"

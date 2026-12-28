"""The mailing system: sends a finished case, or all fixes so far, by email.

Three rules keep it safe:

* The recipients come from your settings or your command line. The model has no
  mail tool, so nothing it reads in a repository can make it send anything.
* The connection is always encrypted before the password is sent.
* Everything passes through ``redact`` once more, so no known kind of access key
  leaves your computer.
"""

from __future__ import annotations

import re
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from pathlib import Path

from reposleuth.report import Case, case_html, digest_html, digest_text, markdown_html, page, to_markdown
from reposleuth.security import redact
from reposleuth.settings import Settings

KNOWN_HOSTS = {
    "gmail.com": "smtp.gmail.com",
    "googlemail.com": "smtp.gmail.com",
    "yahoo.com": "smtp.mail.yahoo.com",
    "yahoo.co.in": "smtp.mail.yahoo.com",
    "icloud.com": "smtp.mail.me.com",
}
GMAIL_HELP = (
    "Gmail needs an app password here, not your normal one. Turn on 2-Step Verification, create an app password "
    "at https://myaccount.google.com/apppasswords and put it in .env as MAIL_PASSWORD."
)


class MailError(Exception):
    """The email was not sent. The message says why."""


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    sender: str = ""
    recipients: tuple[str, ...] = ()


def mail_settings(settings: Settings, to: Sequence[str] = (), sending: bool = True) -> MailSettings:
    """Read the MAIL_ settings and say exactly what is missing. A preview needs none of them."""
    user = settings.get("MAIL_USER")
    recipients = tuple(to) or tuple(filter(None, re.split(r"[,;\s]+", settings.get("MAIL_TO", user))))
    host = settings.get("MAIL_HOST", KNOWN_HOSTS.get(user.rpartition("@")[2].lower(), ""))
    password = settings.get("MAIL_PASSWORD")
    if host == "smtp.gmail.com":
        password = "".join(password.split())  # Google shows app passwords in groups of four letters
    if sending:
        missing = [name for name, value in (("MAIL_USER", user), ("MAIL_PASSWORD", password)) if not value]
        if user and not host:  # only needed for mail providers that are not in the list above
            missing.append("MAIL_HOST")
        if missing:
            where = settings.source or ".env"
            raise MailError(f"Email is not set up yet. Add {', '.join(missing)} to {where} (see .env.example).")
        for address in recipients:
            if "@" not in parseaddr(address)[1] or any(c in address for c in "\r\n"):
                raise MailError(f"'{address}' is not an email address. Check MAIL_TO.")
    try:
        port = int(settings.get("MAIL_PORT", "587"))
    except ValueError:
        raise MailError("MAIL_PORT must be a number, usually 587 or 465.") from None
    return MailSettings(host, port, user, password, settings.get("MAIL_FROM", user), recipients)


# ---------------------------------------------------------------------- what is sent


def case_message(case: Case, home: Path, mail: MailSettings) -> EmailMessage:
    """One finished case, with the report and the patch attached."""
    if case.fix and case.fix.applied:
        start = "Fixed"
    elif case.fixed:
        start = "Tested fix ready"
    else:
        start = {"proven": "Cause proven", "suspected": "Suspected cause", "stopped": "Stopped early"}.get(
            case.verdict, "No answer"
        )
    message = _message(f"{start}: {case.question}", to_markdown(case), case_html(case), mail)
    for name, subtype in (("report.md", "markdown"), ("fix.patch", "x-diff")):
        file = home / name
        if file.is_file():
            content = redact(file.read_text(encoding="utf-8"))
            message.add_attachment(content, subtype=subtype, filename=name)
    return message


def digest_message(cases: Sequence[Case], mail: MailSettings) -> EmailMessage:
    """All tested fixes so far, in one email."""
    fixed = [case for case in cases if case.fixed]
    if not fixed:
        raise MailError("There are no tested fixes yet. Run an investigation with --test and --fix first.")
    fixed.reverse()  # newest first
    title = f"All fixes so far ({len(fixed)})"
    message = _message(title, digest_text(fixed), digest_html(fixed), mail)
    for case in fixed:
        if case.fix:
            message.add_attachment(redact(case.fix.trial.patch), subtype="x-diff", filename=f"{case.id}.patch")
    return message


def changelog_message(changelog: str, mail: MailSettings) -> EmailMessage:
    """What changed in the newest version of a project, taken from its CHANGELOG.md."""
    sections = re.split(r"^(?=## )", changelog, flags=re.MULTILINE)
    newest = next((section.strip() for section in sections if section.startswith("## ")), "")
    if not newest:
        raise MailError("The changelog has no section that starts with '## '.")
    title = newest.splitlines()[0].lstrip("# ")
    return _message(f"What changed in {title}", newest, markdown_html(newest), mail)


def _message(subject: str, text: str, body: str, mail: MailSettings) -> EmailMessage:
    message = EmailMessage()
    # A line break in the subject could smuggle in extra headers, so all white space becomes one space.
    line = " ".join(redact(subject).split())
    message["Subject"] = f"[RepoSleuth] {line if len(line) <= 100 else line[:97] + '...'}"
    message["From"] = formataddr(("RepoSleuth", mail.sender or "reposleuth@localhost"))
    message["To"] = ", ".join(mail.recipients) or "undisclosed-recipients:;"
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=(mail.sender.rpartition("@")[2] or "localhost"))
    message.set_content(redact(text))
    message.add_alternative(redact(page(line, body)), subtype="html")
    return message


# ---------------------------------------------------------------------- sending


def send(message: EmailMessage, mail: MailSettings, context: ssl.SSLContext | None = None) -> str:
    """Send the message over an encrypted connection. Returns a sentence that says who received it."""
    if not mail.recipients:
        raise MailError("There is no recipient. Set MAIL_TO in your .env file.")
    context = context or ssl.create_default_context()
    try:
        if mail.port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(mail.host, mail.port, timeout=30, context=context)
        else:
            server = smtplib.SMTP(mail.host, mail.port, timeout=30)
        with server:
            if mail.port != 465:
                server.starttls(context=context)  # fails if the server offers no encryption
            server.login(mail.user, mail.password)
            refused = server.send_message(message, mail.sender, [parseaddr(r)[1] for r in mail.recipients])
    except smtplib.SMTPAuthenticationError:
        extra = GMAIL_HELP if mail.host == "smtp.gmail.com" else "Check MAIL_USER and MAIL_PASSWORD."
        raise MailError(f"{mail.host} did not accept the sign-in. {extra}") from None
    except smtplib.SMTPNotSupportedError:
        raise MailError(f"{mail.host} offers no encryption on port {mail.port}, so nothing was sent.") from None
    except smtplib.SMTPRecipientsRefused:
        raise MailError(f"The server refused every recipient: {', '.join(mail.recipients)}") from None
    except (OSError, smtplib.SMTPException) as error:
        raise MailError(f"The email could not be sent through {mail.host}:{mail.port}. {error}") from None
    if refused:
        return f"Email sent, but the server refused: {', '.join(refused)}"
    return f"Email sent to {', '.join(mail.recipients)}"


def write_preview(message: EmailMessage, stem: Path) -> Path:
    """Save the email as a web page and as an .eml file, without sending it."""
    stem.parent.mkdir(parents=True, exist_ok=True)
    body = message.get_body(("html",))
    html = stem.with_suffix(".html")
    html.write_text(body.get_content() if body else "", encoding="utf-8")
    stem.with_suffix(".eml").write_bytes(bytes(message))
    return html

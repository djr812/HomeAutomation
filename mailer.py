#!/usr/bin/env python3
"""Minimal SMTP email helper for HA password-reset links.

Reads SMTP_HOST, SMTP_PORT, SMTP_SECURITY, SMTP_USER, SMTP_PASSWORD,
SMTP_FROM, and SMTP_ENVELOPE_FROM from the environment (or ~/ha/.env in CLI mode).

CLI usage (inside ~/ha with venv active):
  python mailer.py check
  python mailer.py test you@example.com
"""

from __future__ import annotations

import argparse
import os
import smtplib
import ssl
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
VALID_SECURITY = ("ssl", "starttls", "none")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str
    user: str
    password: str
    sender: str
    envelope_from: str
    timeout: float = 15.0

    @property
    def configured(self) -> bool:
        return bool(self.host and self.sender and self.envelope_from)


def load_smtp_config() -> SmtpConfig:
    """Load current SMTP settings from environment variables."""
    host = os.getenv("SMTP_HOST", "").strip()
    raw_port = os.getenv("SMTP_PORT", "587").strip() or "587"
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError(f"Invalid SMTP_PORT value: {raw_port!r}") from exc

    raw_security = os.getenv("SMTP_SECURITY", "").strip().lower()
    security = raw_security or ("ssl" if port == 465 else "starttls")
    if security not in VALID_SECURITY:
        raise ValueError(
            f"Invalid SMTP_SECURITY value: {raw_security!r} "
            f"(expected one of: {', '.join(VALID_SECURITY)})."
        )

    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    raw_envelope = os.getenv("SMTP_ENVELOPE_FROM", "").strip()
    if "\r" in raw_envelope or "\n" in raw_envelope:
        raise ValueError("Invalid SMTP_ENVELOPE_FROM value.")

    sender = os.getenv("SMTP_FROM", "").strip() or raw_envelope or user
    envelope_from = (
        parseaddr(raw_envelope)[1]
        if raw_envelope
        else (parseaddr(sender)[1] or user)
    )
    if raw_envelope and not envelope_from:
        raise ValueError(f"Invalid SMTP_ENVELOPE_FROM address: {raw_envelope!r}")

    return SmtpConfig(
        host=host,
        port=port,
        security=security,
        user=user,
        password=password,
        sender=sender,
        envelope_from=envelope_from,
    )


def smtp_is_configured() -> bool:
    """Return True when enough SMTP settings exist to send mail."""
    return load_smtp_config().configured


def send_email(
    to_email: str, subject: str, body_text: str, cfg: SmtpConfig | None = None
) -> None:
    """Send a plain-text UTF-8 email using the configured TLS mode and envelope sender."""
    conf = cfg or load_smtp_config()
    if not conf.configured:
        raise RuntimeError(
            "SMTP is not configured (set SMTP_HOST, SMTP_FROM, and SMTP_ENVELOPE_FROM in .env)."
        )

    clean_to = to_email.strip()
    for label, value in (
        ("SMTP_FROM", conf.sender),
        ("SMTP_ENVELOPE_FROM", conf.envelope_from),
        ("recipient", clean_to),
        ("subject", subject),
    ):
        if not value or "\r" in value or "\n" in value:
            raise ValueError(f"Invalid {label} value.")

    msg = EmailMessage()
    msg["From"] = conf.sender
    msg["To"] = clean_to
    msg["Subject"] = subject
    msg.set_content(body_text)

    context = ssl.create_default_context()
    if conf.security == "ssl":
        with smtplib.SMTP_SSL(conf.host, conf.port, timeout=conf.timeout, context=context) as smtp:
            if conf.user:
                smtp.login(conf.user, conf.password)
            smtp.send_message(msg, from_addr=conf.envelope_from, to_addrs=[clean_to])
    else:
        with smtplib.SMTP(conf.host, conf.port, timeout=conf.timeout) as smtp:
            smtp.ehlo()
            if conf.security == "starttls":
                smtp.starttls(context=context)
                smtp.ehlo()
            if conf.user:
                smtp.login(conf.user, conf.password)
            smtp.send_message(msg, from_addr=conf.envelope_from, to_addrs=[clean_to])


def send_password_reset_email(
    to_email: str,
    username: str,
    reset_url: str,
    expires_minutes: int = 30,
    app_name: str = "HA",
) -> bool:
    """Send a password-reset email. Returns False silently if SMTP is unconfigured."""
    conf = load_smtp_config()
    if not conf.configured or not to_email.strip():
        return False

    body = (
        f"Hi {username},\n\n"
        f"A password reset was requested for your {app_name} account.\n"
        f"Open this single-use link within {expires_minutes} minutes:\n\n"
        f"{reset_url}\n\n"
        "If you did not request this reset, you can ignore this email and "
        "your current password will stay unchanged.\n"
    )
    send_email(to_email, f"{app_name} password reset", body, cfg=conf)
    return True


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Check or test HA SMTP email settings.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="Print SMTP status without showing SMTP_PASSWORD.")
    tp = sub.add_parser("test", help="Send a test email to the given address.")
    tp.add_argument("recipient", help="Destination email address.")
    args = parser.parse_args()

    try:
        conf = load_smtp_config()
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1

    if args.cmd == "check":
        print(f"Configured    : {conf.configured}")
        print(f"Host          : {conf.host or '(blank)'}")
        print(f"Port          : {conf.port}")
        print(f"Security      : {conf.security}")
        print(f"User          : {conf.user or '(blank)'}")
        print(f"Password      : {'(set)' if conf.password else '(blank)'}")
        print(f"From (header) : {conf.sender or '(blank)'}")
        print(f"Envelope From : {conf.envelope_from or '(blank)'}")
        return 0

    if not conf.configured:
        print("SMTP is not configured yet — update the SMTP_* keys in ~/ha/.env.")
        return 1

    try:
        send_email(
            args.recipient,
            "HA SMTP test email",
            "Your HA server sent this test email successfully.\n",
            cfg=conf,
        )
    except Exception as exc:
        print(f"ERROR sending test email: {type(exc).__name__}: {exc}")
        return 1

    print(f"Test email sent to {args.recipient}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

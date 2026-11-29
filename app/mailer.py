"""SMTP mailer: signup verification + passwordless magic-link emails.

Stdlib only (`smtplib` + `email.message`). Sending happens on a worker thread so
an unreachable mail server can never block the event loop, and every helper
returns a bool instead of raising: a broken SMTP config must degrade to
"verification unavailable", never to a failed registration.
"""
import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from app.config import (
    EMAIL_OK,
    FEDIWEB,
    SITENAME,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_TIMEOUT,
    SMTP_TLS,
    SMTP_USER,
)


def _send_sync(to: str, subject: str, text: str) -> bool:
    msg = EmailMessage()
    msg["From"] = SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(SMTP_FROM.split("@")[-1] or None))
    msg.set_content(text)
    try:
        if SMTP_TLS == "ssl":
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT, context=ctx) as s:
                if SMTP_USER:
                    s.login(SMTP_USER, SMTP_PASSWORD)
                s.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as s:
                s.ehlo()
                if SMTP_TLS == "starttls" and s.has_extn("starttls"):
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
                if SMTP_USER:
                    s.login(SMTP_USER, SMTP_PASSWORD)
                s.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError):
        return False


async def send_email(to: str, subject: str, text: str) -> bool:
    """Send one message; False when SMTP is unconfigured or delivery failed."""
    if not EMAIL_OK or not to:
        return False
    return await asyncio.to_thread(_send_sync, to, subject, text)


def _body(heading: str, lead: str, link: str, footer: str) -> str:
    return (
        f"{heading}\n\n{lead}\n\n{link}\n\n"
        f"If the link does not open, paste this into your browser:\n{link}\n\n"
        f"{footer}\n\n— {SITENAME} ({FEDIWEB})\n"
    )


async def send_verification_email(to: str, username: str, token: str) -> bool:
    link = f"{FEDIWEB}/?verify={token}"
    return await send_email(
        to,
        f"Verify your {SITENAME} email",
        _body(
            f"Welcome to {SITENAME}, @{username}!",
            "Confirm your email address to finish setting up your account:",
            link,
            "If you did not create this account you can ignore this message.",
        ),
    )


async def send_magic_link_email(to: str, token: str, new_account: bool) -> bool:
    link = f"{FEDIWEB}/?magic={token}"
    lead = (
        "Use this one-time link to finish creating your account:"
        if new_account
        else "Use this one-time link to sign in:"
    )
    return await send_email(
        to,
        f"Your {SITENAME} sign-in link",
        _body(f"Sign in to {SITENAME}", lead, link,
              "The link expires shortly and works once. Ignore it if this wasn't you."),
    )

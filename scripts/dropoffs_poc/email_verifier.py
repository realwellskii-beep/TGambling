"""IMAP-помощник: ловим письмо подтверждения от casher.win / casher35.win."""

from __future__ import annotations

import email
import imaplib
import logging
import re
import time
from dataclasses import dataclass
from email.message import Message

logger = logging.getLogger(__name__)

IMAP_HOST = "imap.rambler.ru"
IMAP_PORT = 993

CONFIRM_LINK_RE = re.compile(
    r"https?://[^\s\"<>]*?(?:confirm|verify|activat|check|register|sign-?up)[^\s\"<>]*",
    re.IGNORECASE,
)


@dataclass
class VerificationEmail:
    msg_id: bytes
    subject: str
    from_addr: str
    body: str
    confirm_links: list[str]


def _decode_payload(msg: Message) -> str:
    """Достать text/html и/или text/plain тело."""
    parts: list[str] = []
    if msg.is_multipart():
        for p in msg.walk():
            ctype = p.get_content_type()
            if ctype in ("text/plain", "text/html"):
                try:
                    raw = p.get_payload(decode=True) or b""
                    charset = p.get_content_charset() or "utf-8"
                    parts.append(raw.decode(charset, errors="ignore"))
                except Exception:  # noqa: BLE001
                    pass
    else:
        try:
            raw = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            parts.append(raw.decode(charset, errors="ignore"))
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(parts)


def _decode_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        decoded = email.header.decode_header(value)
        chunks: list[str] = []
        for raw, enc in decoded:
            if isinstance(raw, bytes):
                chunks.append(raw.decode(enc or "utf-8", errors="ignore"))
            else:
                chunks.append(raw)
        return "".join(chunks)
    except Exception:  # noqa: BLE001
        return value


def wait_for_verification(
    email_addr: str,
    password: str,
    *,
    sender_domain: str = "casher",
    timeout: int = 120,
    poll_interval: float = 5.0,
    since_ts: float | None = None,
) -> VerificationEmail | None:
    """Поллим INBOX до `timeout` секунд, ищем письмо от sender_domain.

    Возвращает первое подходящее письмо (с распарсенными ссылками
    подтверждения) или None если ничего не пришло.
    """
    deadline = time.time() + timeout
    seen: set[bytes] = set()
    since_ts = since_ts or (time.time() - 60)

    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT) as M:
                M.login(email_addr, password)
                M.select("INBOX")
                typ, data = M.search(None, "ALL")
                if typ != "OK":
                    raise RuntimeError(f"search failed: {typ}")
                for uid in reversed(data[0].split()):
                    if uid in seen:
                        continue
                    seen.add(uid)
                    typ, msg_data = M.fetch(uid, "(RFC822)")
                    if typ != "OK" or not msg_data:
                        continue
                    raw = msg_data[0][1] if isinstance(msg_data[0], tuple) else None
                    if not raw:
                        continue
                    msg = email.message_from_bytes(raw)
                    subj = _decode_header(msg.get("Subject"))
                    frm = _decode_header(msg.get("From"))
                    date_hdr = msg.get("Date")
                    try:
                        ts = email.utils.parsedate_to_datetime(date_hdr).timestamp()
                    except Exception:  # noqa: BLE001
                        ts = time.time()
                    if ts < since_ts - 30:
                        continue
                    if sender_domain.lower() not in (frm + subj).lower():
                        continue
                    body = _decode_payload(msg)
                    links = list(set(CONFIRM_LINK_RE.findall(body)))
                    logger.info(
                        "found verification email from=%s subj=%s links=%d",
                        frm,
                        subj,
                        len(links),
                    )
                    return VerificationEmail(
                        msg_id=uid,
                        subject=subj,
                        from_addr=frm,
                        body=body,
                        confirm_links=links,
                    )
        except Exception as e:  # noqa: BLE001
            logger.warning("IMAP poll failed: %s", e)
        time.sleep(poll_interval)
    return None

"""Сетевая проба: DNS / TLS-cert / ASN / favicon.

Цель — собрать стабильные «техно-отпечатки» сервера, по которым можно
кластеризовать домены в группы общего владельца.

Что собираем:

- DNS A/AAAA records.
- ASN/owner (через DNS-сервис Team Cymru, без API-ключей).
- TLS-сертификат: subject CN, issuer, SAN-список, SPKI-SHA256 (стабильнее
  fingerprint при ротации сертов с тем же ключом).
- Хеш favicon (`/favicon.ico`).

Все пробы делают **best-effort**: при ошибке поле остаётся `None`/пустым,
обработка не падает.
"""

from __future__ import annotations

import hashlib
import logging
import socket
import ssl
from dataclasses import dataclass, field
from urllib.parse import urlparse

import dns.resolver
import dns.reversename
import httpx

logger = logging.getLogger(__name__)


@dataclass
class NetworkProbeResult:
    host: str
    a_records: list[str] = field(default_factory=list)
    aaaa_records: list[str] = field(default_factory=list)
    asn_by_ip: dict[str, str] = field(default_factory=dict)  # ip -> "AS<n> <owner>"
    tls_subject_cn: str | None = None
    tls_issuer_cn: str | None = None
    tls_san_dns: list[str] = field(default_factory=list)
    tls_spki_sha256: str | None = None  # ключ публ. ключа (стабильнее cert sha)
    tls_cert_sha256: str | None = None
    favicon_sha256: str | None = None
    favicon_size: int = 0
    errors: list[str] = field(default_factory=list)


def resolve_dns(host: str, *, timeout: float = 5.0) -> tuple[list[str], list[str]]:
    """Вернуть (A-records, AAAA-records) для host."""
    a: list[str] = []
    aaaa: list[str] = []
    resolver = dns.resolver.Resolver()
    resolver.lifetime = timeout
    resolver.timeout = timeout
    try:
        for r in resolver.resolve(host, "A"):
            a.append(r.address)
    except Exception as e:  # noqa: BLE001
        logger.debug("dns A failed for %s: %s", host, e)
    try:
        for r in resolver.resolve(host, "AAAA"):
            aaaa.append(r.address)
    except Exception as e:  # noqa: BLE001
        logger.debug("dns AAAA failed for %s: %s", host, e)
    return a, aaaa


def lookup_asn(ip: str, *, timeout: float = 5.0) -> str | None:
    """Через Team Cymru DNS-service: <reversed-ip>.origin.asn.cymru.com -> TXT.

    Формат TXT: '"<asn> | <prefix> | <cc> | <registry> | <date>"', плюс отдельный
    `asn.cymru.com` для имени владельца. Чтобы не делать 2 запроса — обходимся
    одним TXT-запросом по `origin.asn` (там есть ASN, без owner-имени).
    Owner-имя резолвится через `AS<n>.asn.cymru.com` TXT.
    """
    try:
        # ipv6 reversal через dns.reversename не подходит для cymru — пока IPv4 only.
        if ":" in ip:
            return None
        rev = ".".join(reversed(ip.split(".")))
        q = f"{rev}.origin.asn.cymru.com"
        resolver = dns.resolver.Resolver()
        resolver.lifetime = timeout
        resolver.timeout = timeout
        answer = resolver.resolve(q, "TXT")
        txt = b"".join(answer[0].strings).decode("utf-8", errors="replace")
        # '13335 | 1.1.1.0/24 | US | arin | 2011-08-11'
        asn_num = txt.split("|", 1)[0].strip().split()[0]
        owner: str | None = None
        try:
            owner_q = f"AS{asn_num}.asn.cymru.com"
            ans2 = resolver.resolve(owner_q, "TXT")
            owner_txt = b"".join(ans2[0].strings).decode("utf-8", errors="replace")
            # '13335 | US | arin | 2010-07-14 | CLOUDFLARENET, US'
            parts = [p.strip() for p in owner_txt.split("|")]
            if len(parts) >= 5:
                owner = parts[4]
        except Exception:  # noqa: BLE001
            pass
        return f"AS{asn_num} {owner}" if owner else f"AS{asn_num}"
    except Exception as e:  # noqa: BLE001
        logger.debug("asn lookup failed for %s: %s", ip, e)
        return None


def fetch_tls_cert(
    host: str,
    *,
    port: int = 443,
    timeout: float = 7.0,
) -> dict | None:
    """Получить TLS-сертификат хоста (без верификации). Вернуть dict с полями.

    Поля: `subject_cn`, `issuer_cn`, `san_dns`, `spki_sha256`, `cert_sha256`.
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                der = ssock.getpeercert(binary_form=True)
        if not der:
            return None
    except Exception as e:  # noqa: BLE001
        logger.debug("tls fetch failed for %s: %s", host, e)
        return None

    cert_sha256 = hashlib.sha256(der).hexdigest()

    # Парсим DER через cryptography, если есть; иначе только sha-fingerprint.
    out: dict = {
        "subject_cn": None,
        "issuer_cn": None,
        "san_dns": [],
        "spki_sha256": None,
        "cert_sha256": cert_sha256,
    }
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.x509.oid import ExtensionOID, NameOID

        cert = x509.load_der_x509_certificate(der)
        try:
            cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
            out["subject_cn"] = cn_attrs[0].value if cn_attrs else None
        except Exception:  # noqa: BLE001
            pass
        try:
            issuer_cn = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
            out["issuer_cn"] = issuer_cn[0].value if issuer_cn else None
        except Exception:  # noqa: BLE001
            pass
        try:
            san_ext = cert.extensions.get_extension_for_oid(
                ExtensionOID.SUBJECT_ALTERNATIVE_NAME
            )
            out["san_dns"] = sorted(set(san_ext.value.get_values_for_type(x509.DNSName)))
        except Exception:  # noqa: BLE001
            pass
        try:
            spki_der = cert.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            digest = hashes.Hash(hashes.SHA256())
            digest.update(spki_der)
            out["spki_sha256"] = digest.finalize().hex()
        except Exception:  # noqa: BLE001
            pass
    except ImportError:
        logger.debug("cryptography package not installed; only cert sha returned")
    return out


def fetch_favicon(
    url: str,
    *,
    timeout: float = 7.0,
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
    ),
    proxy: str | None = None,
    max_bytes: int = 200_000,
) -> tuple[str | None, int]:
    """Вернуть (sha256_hex, size) для `<scheme>://<host>/favicon.ico` или (None, 0)."""
    parsed = urlparse(url if "://" in url else "https://" + url)
    favicon_url = f"{parsed.scheme}://{parsed.netloc}/favicon.ico"
    try:
        kw: dict = {"timeout": timeout, "verify": False, "headers": {"User-Agent": user_agent}}
        if proxy:
            kw["proxy"] = proxy
        with httpx.Client(**kw) as client:
            resp = client.get(favicon_url, follow_redirects=True)
        if resp.status_code != 200:
            return None, 0
        content = resp.content[:max_bytes]
        if len(content) < 32:
            # слишком маленький — наверняка не настоящий favicon (placeholder/HTML-error)
            return None, len(content)
        # отсекаем явные HTML-фолбэки
        if content[:32].lstrip().startswith(b"<"):
            return None, len(content)
        return hashlib.sha256(content).hexdigest(), len(content)
    except Exception as e:  # noqa: BLE001
        logger.debug("favicon fetch failed for %s: %s", favicon_url, e)
        return None, 0


def network_probe(
    url_or_host: str,
    *,
    do_asn: bool = True,
    do_tls: bool = True,
    do_favicon: bool = True,
    timeout: float = 5.0,
) -> NetworkProbeResult:
    """Запустить полную сетевую пробу. Параметры позволяют отключать тяжёлые части."""
    parsed = urlparse(url_or_host if "://" in url_or_host else "https://" + url_or_host)
    host = parsed.hostname or url_or_host
    result = NetworkProbeResult(host=host)

    a, aaaa = resolve_dns(host, timeout=timeout)
    result.a_records = a
    result.aaaa_records = aaaa
    if not a and not aaaa:
        result.errors.append("dns: no records")

    if do_asn and a:
        for ip in a:
            asn = lookup_asn(ip, timeout=timeout)
            if asn:
                result.asn_by_ip[ip] = asn

    if do_tls:
        cert = fetch_tls_cert(host, timeout=timeout + 2)
        if cert:
            result.tls_subject_cn = cert.get("subject_cn")
            result.tls_issuer_cn = cert.get("issuer_cn")
            result.tls_san_dns = cert.get("san_dns") or []
            result.tls_spki_sha256 = cert.get("spki_sha256")
            result.tls_cert_sha256 = cert.get("cert_sha256")
        else:
            result.errors.append("tls: not fetched")

    if do_favicon:
        sha, size = fetch_favicon(f"https://{host}", timeout=timeout + 2)
        result.favicon_sha256 = sha
        result.favicon_size = size

    return result

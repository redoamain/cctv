"""Async Web Push (VAPID + RFC 8291 aes128gcm) notification sender."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import struct
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import aiohttp

from telegram_notifier import _build_ssl_context

if TYPE_CHECKING:
    from db import Database

logger = logging.getLogger(__name__)

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    WEBPUSH_CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency fallback
    WEBPUSH_CRYPTO_AVAILABLE = False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def generate_vapid_keypair() -> tuple[str, str]:
    """Generate a new VAPID P-256 keypair returning (private_pem, public_b64url)."""
    if not WEBPUSH_CRYPTO_AVAILABLE:
        raise RuntimeError("Paket 'cryptography' belum terpasang.")

    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    return private_pem, _b64url_encode(public_bytes)


def get_or_create_vapid_keys(db: "Database") -> tuple[str, str] | None:
    """Load persisted VAPID keys from SQLite, generating them once if missing."""
    if not WEBPUSH_CRYPTO_AVAILABLE:
        return None

    stored = db.load_settings_dict()
    priv = stored.get("vapid_private_pem", "")
    pub = stored.get("vapid_public_b64", "")
    if priv and pub:
        return priv, pub

    priv, pub = generate_vapid_keypair()
    db.save_settings_dict({"vapid_private_pem": priv, "vapid_public_b64": pub})
    return priv, pub


def _build_vapid_jwt(endpoint: str, private_pem: str, subject: str = "mailto:admin@cctv-monitor.local") -> str:
    parsed = urlparse(endpoint)
    audience = f"{parsed.scheme}://{parsed.netloc}"
    header = _b64url_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url_encode(
        json.dumps(
            {
                "aud": audience,
                "exp": int(time.time()) + 12 * 3600,
                "sub": subject,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")

    private_key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
    der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{claims}.{_b64url_encode(raw_sig)}"


def encrypt_webpush_payload(payload_bytes: bytes, p256dh_b64: str, auth_b64: str) -> bytes:
    """Encrypt a Web Push payload according to RFC 8291 (aes128gcm)."""
    ua_public_bytes = _b64url_decode(p256dh_b64)
    auth_secret = _b64url_decode(auth_b64)
    ua_public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_bytes)

    as_private_key = ec.generate_private_key(ec.SECP256R1())
    as_public_bytes = as_private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )

    shared_secret = as_private_key.exchange(ec.ECDH(), ua_public_key)
    salt = os.urandom(16)

    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + ua_public_bytes + as_public_bytes,
    ).derive(shared_secret)

    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)

    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    padded_plaintext = payload_bytes + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, padded_plaintext, None)

    header = salt + struct.pack("!IB", 4096, len(as_public_bytes)) + as_public_bytes
    return header + ciphertext


async def send_webpush_to_all(
    db: "Database",
    payload: dict[str, Any],
    ttl: int = 60,
) -> dict[str, Any]:
    """Send a Web Push notification to all subscribed PWA clients in SQLite."""
    subscriptions = db.list_push_subscriptions()
    if not subscriptions:
        return {
            "ok": False,
            "sent": 0,
            "failed": 0,
            "removed": 0,
            "detail": "Belum ada perangkat PWA yang berlangganan notifikasi.",
        }

    if not WEBPUSH_CRYPTO_AVAILABLE:
        return {
            "ok": False,
            "sent": 0,
            "failed": len(subscriptions),
            "removed": 0,
            "detail": "Paket Python 'cryptography' belum terpasang untuk Web Push background.",
        }

    keys = get_or_create_vapid_keys(db)
    assert keys is not None
    private_pem, public_b64 = keys
    payload_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    timeout = aiohttp.ClientTimeout(total=15)
    connector = aiohttp.TCPConnector(ssl=_build_ssl_context())

    sent = 0
    failed = 0
    removed = 0
    last_error = ""

    async def _send_one(session: aiohttp.ClientSession, sub: dict[str, Any]) -> None:
        nonlocal sent, failed, removed, last_error
        endpoint = sub["endpoint"]
        try:
            body = encrypt_webpush_payload(payload_bytes, sub["p256dh"], sub["auth"])
            jwt_token = _build_vapid_jwt(endpoint, private_pem)
            headers = {
                "Authorization": f"vapid t={jwt_token}, k={public_b64}",
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(ttl),
                "Urgency": "high",
            }
            async with session.post(endpoint, data=body, headers=headers) as resp:
                if 200 <= resp.status < 300:
                    sent += 1
                elif resp.status in (404, 410):
                    db.delete_push_subscription(endpoint)
                    removed += 1
                    failed += 1
                    last_error = f"HTTP {resp.status} (subscription expired)"
                else:
                    resp_text = await resp.text()
                    failed += 1
                    last_error = f"HTTP {resp.status}: {resp_text[:180]}"
                    logger.warning("Web Push failed (%s) for %s: %s", resp.status, endpoint[:60], resp_text[:180])
        except Exception as exc:
            failed += 1
            last_error = str(exc)
            logger.warning("Web Push error for %s: %s", endpoint[:60], exc)

    try:
        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            trust_env=True,
        ) as session:
            await asyncio.gather(*(_send_one(session, sub) for sub in subscriptions))
    except Exception as exc:
        logger.warning("Web Push session error: %s", exc)
        return {
            "ok": False,
            "sent": sent,
            "failed": len(subscriptions) - sent,
            "removed": removed,
            "detail": str(exc),
        }

    ok = sent > 0
    if ok:
        detail = f"Notifikasi PWA terkirim ke {sent} perangkat."
        if failed:
            detail += f" ({failed} gagal)"
    else:
        detail = last_error or "Gagal mengirim notifikasi Web Push."
    return {
        "ok": ok,
        "sent": sent,
        "failed": failed,
        "removed": removed,
        "detail": detail,
    }

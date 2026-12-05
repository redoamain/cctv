"""Async Telegram notification sender using aiohttp."""

from __future__ import annotations

import logging
import ssl
from pathlib import Path

import aiohttp

try:
    import certifi
except ImportError:  # pragma: no cover - optional fallback to system CA bundles
    certifi = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)


def _build_ssl_context() -> ssl.SSLContext:
    """Create an SSL context populated with certifi and system CA bundles.

    Python builds with custom OpenSSL paths (such as aaPanel pyenv) may have
    an empty or missing default CA location, causing valid chains that include
    a self-signed root (like api.telegram.org) to fail verification.
    """
    ctx = ssl.create_default_context()
    ca_candidates: list[str] = []
    if certifi is not None:
        ca_candidates.append(certifi.where())
    ca_candidates.extend(_SYSTEM_CA_BUNDLES)

    seen: set[str] = set()
    for ca_path in ca_candidates:
        if not ca_path or ca_path in seen:
            continue
        seen.add(ca_path)
        if Path(ca_path).is_file():
            try:
                ctx.load_verify_locations(cafile=ca_path)
            except (OSError, ssl.SSLError) as exc:
                logger.debug("Skipping CA bundle %s: %s", ca_path, exc)
    return ctx


async def send_telegram_alert_detailed(
    bot_token: str,
    chat_id: str,
    caption: str,
    image_path: Path | None = None,
) -> tuple[bool, str]:
    """Send an alert photo (or text) to Telegram and return (ok, detail_message)."""
    if not bot_token or not chat_id:
        return False, "Token bot atau Chat ID belum diisi."

    base_url = f"https://api.telegram.org/bot{bot_token}"
    timeout = aiohttp.ClientTimeout(total=15)

    try:
        connector = aiohttp.TCPConnector(ssl=_build_ssl_context())
        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            trust_env=True,
        ) as session:
            if image_path and image_path.exists():
                form = aiohttp.FormData()
                form.add_field("chat_id", chat_id)
                form.add_field("caption", caption)
                form.add_field(
                    "photo",
                    image_path.read_bytes(),
                    filename=image_path.name,
                    content_type="image/jpeg",
                )
                async with session.post(f"{base_url}/sendPhoto", data=form) as resp:
                    if resp.status >= 400:
                        body = await resp.text()
                        logger.warning("Telegram sendPhoto failed (%s): %s", resp.status, body)
                        return False, f"HTTP {resp.status}: {body}"
                    return True, "Pesan foto berhasil dikirim."

            async with session.post(
                f"{base_url}/sendMessage",
                json={"chat_id": chat_id, "text": caption},
            ) as resp:
                if resp.status >= 400:
                    body = await resp.text()
                    logger.warning("Telegram sendMessage failed (%s): %s", resp.status, body)
                    return False, f"HTTP {resp.status}: {body}"
                return True, "Pesan uji berhasil dikirim."
    except Exception as exc:
        logger.warning("Telegram notification error: %s", exc)
        return False, str(exc)


async def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    caption: str,
    image_path: Path | None = None,
) -> bool:
    """Send an alert photo (or fallback text message) to a Telegram chat."""
    ok, _ = await send_telegram_alert_detailed(bot_token, chat_id, caption, image_path=image_path)
    return ok

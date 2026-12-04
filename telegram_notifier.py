"""Async Telegram notification sender using aiohttp."""

from __future__ import annotations

import logging
from pathlib import Path

import aiohttp

logger = logging.getLogger(__name__)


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
        async with aiohttp.ClientSession(timeout=timeout) as session:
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

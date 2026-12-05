"""Configuration loader for Dahua NVR settings and persistent dashboard state."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from db import Database

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
CONFIG_FILE = DATA_DIR / "config.json"
EVENTS_FILE = DATA_DIR / "events.json"
DB_FILE = DATA_DIR / "cctv.db"


def load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from a .env file without overriding existing env vars."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    nvr_ip: str = "192.168.9.26"
    nvr_rtsp_port: int = 554
    nvr_channel: int = 7
    nvr_subtype: int = 1
    nvr_user: str = "admin"
    nvr_pass: str = ""
    demo_mode: bool = False
    host: str = "0.0.0.0"
    port: int = 8080
    ai_mode: str = "browser"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    admin_username: str = "admin"
    admin_password: str = "admin123"

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> "Settings":
        """Create Settings from environment variables (optionally loading .env first)."""
        if env_path is not None:
            load_dotenv(env_path)
        return cls(
            nvr_ip=os.environ.get("NVR_IP", "192.168.9.26").strip(),
            nvr_rtsp_port=int(os.environ.get("NVR_RTSP_PORT", "554")),
            nvr_channel=int(os.environ.get("NVR_CHANNEL", "7")),
            nvr_subtype=int(os.environ.get("NVR_SUBTYPE", "1")),
            nvr_user=os.environ.get("NVR_USER", "admin").strip(),
            nvr_pass=os.environ.get("NVR_PASS", ""),
            demo_mode=_env_bool("DEMO_MODE", False),
            host=os.environ.get("HOST", "0.0.0.0").strip(),
            port=int(os.environ.get("PORT", "8080")),
            ai_mode=os.environ.get("AI_MODE", "browser").strip().lower(),
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
            admin_username=os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin",
            admin_password=os.environ.get("ADMIN_PASSWORD", "admin123") or "admin123",
        )

    def apply_db_dict(self, data: dict[str, str]) -> "Settings":
        """Overlay persisted SQLite settings onto a copy of this Settings instance."""
        if not data:
            return self
        return Settings(
            nvr_ip=data.get("nvr_ip", self.nvr_ip).strip() or self.nvr_ip,
            nvr_rtsp_port=int(data.get("nvr_rtsp_port", self.nvr_rtsp_port)),
            nvr_channel=int(data.get("nvr_channel", self.nvr_channel)),
            nvr_subtype=int(data.get("nvr_subtype", self.nvr_subtype)),
            nvr_user=data.get("nvr_user", self.nvr_user).strip(),
            nvr_pass=data.get("nvr_pass", self.nvr_pass),
            demo_mode=data.get("demo_mode", "1" if self.demo_mode else "0") in {"1", "true", "True"},
            host=self.host,
            port=self.port,
            ai_mode=data.get("ai_mode", self.ai_mode).strip().lower() or self.ai_mode,
            telegram_bot_token=data.get("telegram_bot_token", self.telegram_bot_token).strip(),
            telegram_chat_id=data.get("telegram_chat_id", self.telegram_chat_id).strip(),
            admin_username=self.admin_username,
            admin_password=self.admin_password,
        )

    def to_db_dict(self) -> dict[str, str]:
        """Serialize mutable NVR, AI, and Telegram settings for SQLite persistence."""
        return {
            "nvr_ip": self.nvr_ip,
            "nvr_rtsp_port": str(self.nvr_rtsp_port),
            "nvr_channel": str(self.nvr_channel),
            "nvr_subtype": str(self.nvr_subtype),
            "nvr_user": self.nvr_user,
            "nvr_pass": self.nvr_pass,
            "demo_mode": "1" if self.demo_mode else "0",
            "ai_mode": self.ai_mode,
            "telegram_bot_token": self.telegram_bot_token,
            "telegram_chat_id": self.telegram_chat_id,
        }

    def build_rtsp_url(self) -> str:
        """Build Dahua NVR RTSP URL with percent-encoded credentials."""
        # Percent-encode user/password so special characters (@, :, #, /) don't break URL parsing.
        user = quote(self.nvr_user, safe="")
        password = quote(self.nvr_pass, safe="")
        auth = f"{user}:{password}@" if self.nvr_user else ""
        return (
            f"rtsp://{auth}{self.nvr_ip}:{self.nvr_rtsp_port}"
            f"/cam/realmonitor?channel={self.nvr_channel}&subtype={self.nvr_subtype}"
        )

    def masked_rtsp_url(self) -> str:
        """Return RTSP URL safe for logs and UI display (password redacted)."""
        auth = f"{self.nvr_user}:***@" if self.nvr_user else ""
        return (
            f"rtsp://{auth}{self.nvr_ip}:{self.nvr_rtsp_port}"
            f"/cam/realmonitor?channel={self.nvr_channel}&subtype={self.nvr_subtype}"
        )


DEFAULT_RUNTIME_CONFIG: dict[str, Any] = {
    "zone_enabled": False,
    # Normalized coordinates [0..1] for polygon vertices: [[x, y], ...]
    "zone_polygon": [
        [0.2, 0.25],
        [0.8, 0.25],
        [0.8, 0.9],
        [0.2, 0.9],
    ],
    "confidence_threshold": 0.45,
    "cooldown_seconds": 10,
    "sound_alert": True,
    "pwa_enabled": True,
    "telegram_enabled": True,
    "telegram_schedule_enabled": True,
    "telegram_start_time": "16:05",
    "telegram_end_time": "06:00",
}


_TIME_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*$")


def normalize_hhmm(value: Any, fallback: str) -> str:
    """Parse 'HH:MM' (or 'HH.MM') into canonical 'HH:MM', returning fallback if invalid."""
    if not isinstance(value, str):
        return fallback
    m = _TIME_RE.match(value)
    if not m:
        return fallback
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return fallback
    return f"{hour:02d}:{minute:02d}"


def is_within_time_window(
    start_hhmm: str,
    end_hhmm: str,
    now: datetime | None = None,
) -> bool:
    """Return True if local time falls within [start, end), supporting overnight windows."""
    current = now or datetime.now()
    sh, sm = (int(x) for x in normalize_hhmm(start_hhmm, "16:05").split(":"))
    eh, em = (int(x) for x in normalize_hhmm(end_hhmm, "06:00").split(":"))
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    now_min = current.hour * 60 + current.minute

    if start_min == end_min:
        return True
    if start_min < end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


class RuntimeConfigStore:
    """Persists non-secret detection settings (ROI polygon, thresholds) to SQLite or JSON."""

    def __init__(self, path: Path = CONFIG_FILE, db: "Database | None" = None) -> None:
        self.path = path
        self.db = db
        if self.db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        if self.db is not None:
            return self.db.get_runtime_config(DEFAULT_RUNTIME_CONFIG)
        if not self.path.exists():
            return dict(DEFAULT_RUNTIME_CONFIG)
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            merged = dict(DEFAULT_RUNTIME_CONFIG)
            if isinstance(loaded, dict):
                merged.update(loaded)
            return merged
        except (OSError, json.JSONDecodeError):
            return dict(DEFAULT_RUNTIME_CONFIG)

    def get(self) -> dict[str, Any]:
        return dict(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist a partial config update."""
        updated = dict(self._data)

        if "zone_enabled" in patch:
            updated["zone_enabled"] = bool(patch["zone_enabled"])
        if "sound_alert" in patch:
            updated["sound_alert"] = bool(patch["sound_alert"])
        if "pwa_enabled" in patch:
            updated["pwa_enabled"] = bool(patch["pwa_enabled"])
        if "telegram_enabled" in patch:
            updated["telegram_enabled"] = bool(patch["telegram_enabled"])
        if "telegram_schedule_enabled" in patch:
            updated["telegram_schedule_enabled"] = bool(patch["telegram_schedule_enabled"])
        if "telegram_start_time" in patch:
            updated["telegram_start_time"] = normalize_hhmm(
                patch["telegram_start_time"],
                updated.get("telegram_start_time", "16:05"),
            )
        if "telegram_end_time" in patch:
            updated["telegram_end_time"] = normalize_hhmm(
                patch["telegram_end_time"],
                updated.get("telegram_end_time", "06:00"),
            )

        if "confidence_threshold" in patch:
            val = float(patch["confidence_threshold"])
            updated["confidence_threshold"] = max(0.1, min(0.95, val))

        if "cooldown_seconds" in patch:
            val = int(patch["cooldown_seconds"])
            updated["cooldown_seconds"] = max(1, min(3600, val))

        if "zone_polygon" in patch:
            poly = patch["zone_polygon"]
            if isinstance(poly, list) and len(poly) >= 3:
                cleaned = [
                    [max(0.0, min(1.0, float(pt[0]))), max(0.0, min(1.0, float(pt[1])))]
                    for pt in poly
                    if isinstance(pt, (list, tuple)) and len(pt) == 2
                ]
                if len(cleaned) >= 3:
                    updated["zone_polygon"] = cleaned

        self._data = updated
        if self.db is not None:
            self.db.save_runtime_config(updated)
        else:
            self.path.write_text(json.dumps(updated, indent=2), encoding="utf-8")
        return dict(self._data)

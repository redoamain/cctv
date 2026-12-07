"""Configuration loader for Dahua NVR settings and persistent dashboard state."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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


DEFAULT_TIMEZONE = "Asia/Jakarta"
MAX_CLOCK_OFFSET_SECONDS = 86400

_FIXED_TZ_FALLBACKS: dict[str, timezone] = {
    "UTC": timezone.utc,
    "Asia/Jakarta": timezone(timedelta(hours=7), name="WIB"),
    "Asia/Makassar": timezone(timedelta(hours=8), name="WITA"),
    "Asia/Jayapura": timezone(timedelta(hours=9), name="WIT"),
}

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
    "pwa_schedule_enabled": True,
    "telegram_enabled": True,
    "telegram_schedule_enabled": True,
    "telegram_start_time": "16:05",
    "telegram_end_time": "06:00",
    "app_timezone": DEFAULT_TIMEZONE,
    "clock_offset_seconds": 0,
    "grid_layout": "auto",
    "camera_zones": {},
}

VALID_GRID_LAYOUTS = {"auto", "1x1", "2x2", "3x3"}


_TIME_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*$")
_TIME_SEC_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?\s*$")
_DT_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?\s*$"
)


def normalize_timezone(value: Any, fallback: str = DEFAULT_TIMEZONE) -> str:
    """Validate and normalize an IANA timezone name or 'local'."""
    if not isinstance(value, str):
        return fallback
    candidate = value.strip()
    if not candidate:
        return fallback
    if candidate.lower() == "local":
        return "local"
    if candidate in _FIXED_TZ_FALLBACKS:
        return candidate
    try:
        ZoneInfo(candidate)
        return candidate
    except (ZoneInfoNotFoundError, ValueError):
        return fallback


def clamp_clock_offset(value: Any, fallback: int = 0) -> int:
    """Parse and clamp manual/CCTV clock offset seconds to [-24h, +24h]."""
    try:
        offset = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(-MAX_CLOCK_OFFSET_SECONDS, min(MAX_CLOCK_OFFSET_SECONDS, offset))


def _resolve_tzinfo(tz_name: str):
    if tz_name == "local":
        return datetime.now().astimezone().tzinfo
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return _FIXED_TZ_FALLBACKS.get(tz_name, timezone.utc)


def get_app_tz_now(
    app_timezone: str = DEFAULT_TIMEZONE,
    base_utc: datetime | None = None,
) -> datetime:
    """Return current datetime localized to app_timezone without manual offset."""
    tz_name = normalize_timezone(app_timezone)
    if base_utc is None:
        utc_dt = datetime.now(timezone.utc)
    elif base_utc.tzinfo is None:
        utc_dt = base_utc.replace(tzinfo=timezone.utc)
    else:
        utc_dt = base_utc.astimezone(timezone.utc)

    if tz_name == "local":
        return utc_dt.astimezone()
    return utc_dt.astimezone(_resolve_tzinfo(tz_name))


def get_app_now(
    runtime_cfg: dict[str, Any] | None = None,
    base_utc: datetime | None = None,
) -> datetime:
    """Return effective app datetime using configured timezone and CCTV clock offset."""
    rc = runtime_cfg or DEFAULT_RUNTIME_CONFIG
    tz_name = normalize_timezone(rc.get("app_timezone", DEFAULT_TIMEZONE))
    offset_seconds = clamp_clock_offset(rc.get("clock_offset_seconds", 0))
    localized = get_app_tz_now(tz_name, base_utc=base_utc)
    return localized + timedelta(seconds=offset_seconds)


def get_timezone_label(dt: datetime, app_timezone: str = DEFAULT_TIMEZONE) -> str:
    """Return a concise human-readable timezone label such as WIB, WITA, WIT, or UTC."""
    name = dt.tzname()
    if name:
        return name
    offset = dt.utcoffset()
    if offset is None:
        return normalize_timezone(app_timezone)
    total_min = int(offset.total_seconds() // 60)
    sign = "+" if total_min >= 0 else "-"
    abs_min = abs(total_min)
    hours, mins = divmod(abs_min, 60)
    return f"UTC{sign}{hours}" if mins == 0 else f"UTC{sign}{hours}:{mins:02d}"


def get_wall_epoch_ms(app_now: datetime) -> int:
    """Convert app wall-clock fields to a UTC-equivalent epoch ms for browser display."""
    wall_utc = datetime(
        app_now.year,
        app_now.month,
        app_now.day,
        app_now.hour,
        app_now.minute,
        app_now.second,
        app_now.microsecond,
        tzinfo=timezone.utc,
    )
    return int(wall_utc.timestamp() * 1000)


def parse_cctv_datetime(
    raw: str,
    app_timezone: str = DEFAULT_TIMEZONE,
    reference_now: datetime | None = None,
) -> datetime | None:
    """Parse 'YYYY-MM-DD HH:MM[:SS]' or 'HH:MM[:SS]' into app_timezone-aware datetime."""
    if not isinstance(raw, str):
        return None
    tz = _resolve_tzinfo(normalize_timezone(app_timezone))
    m_dt = _DT_RE.match(raw)
    if m_dt:
        year, month, day = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
        hour, minute = int(m_dt.group(4)), int(m_dt.group(5))
        second = int(m_dt.group(6) or 0)
        try:
            return datetime(year, month, day, hour, minute, second, tzinfo=tz)
        except ValueError:
            return None

    m_tm = _TIME_SEC_RE.match(raw)
    if m_tm:
        hour, minute = int(m_tm.group(1)), int(m_tm.group(2))
        second = int(m_tm.group(3) or 0)
        ref = reference_now or get_app_tz_now(app_timezone)
        try:
            return datetime(ref.year, ref.month, ref.day, hour, minute, second, tzinfo=tz)
        except ValueError:
            return None
    return None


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
    runtime_cfg: dict[str, Any] | None = None,
) -> bool:
    """Return True if app time falls within [start, end), supporting overnight windows."""
    current = now or get_app_now(runtime_cfg)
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


def clean_polygon(poly: Any) -> list[list[float]] | None:
    """Validate and clamp a normalized polygon [[x, y], ...], returning None if invalid."""
    if not isinstance(poly, list) or len(poly) < 3:
        return None
    cleaned = [
        [max(0.0, min(1.0, float(pt[0]))), max(0.0, min(1.0, float(pt[1])))]
        for pt in poly
        if isinstance(pt, (list, tuple)) and len(pt) == 2
    ]
    return cleaned if len(cleaned) >= 3 else None


def get_camera_zone(
    runtime_cfg: dict[str, Any] | None,
    camera_id: int | str | None = None,
) -> tuple[bool, list[list[float]]]:
    """Return (zone_enabled, zone_polygon) for a specific camera, falling back to defaults."""
    rc = runtime_cfg or DEFAULT_RUNTIME_CONFIG
    default_enabled = bool(rc.get("zone_enabled", False))
    default_poly = clean_polygon(rc.get("zone_polygon")) or list(
        DEFAULT_RUNTIME_CONFIG["zone_polygon"]
    )
    if camera_id is None:
        return default_enabled, default_poly
    zones = rc.get("camera_zones")
    if not isinstance(zones, dict):
        return default_enabled, default_poly
    entry = zones.get(str(camera_id))
    if not isinstance(entry, dict):
        return default_enabled, default_poly
    z_enabled = bool(entry.get("zone_enabled", default_enabled))
    z_poly = clean_polygon(entry.get("zone_polygon")) or default_poly
    return z_enabled, z_poly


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
        if "pwa_schedule_enabled" in patch:
            updated["pwa_schedule_enabled"] = bool(patch["pwa_schedule_enabled"])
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
        if "app_timezone" in patch:
            updated["app_timezone"] = normalize_timezone(
                patch["app_timezone"],
                updated.get("app_timezone", DEFAULT_TIMEZONE),
            )
        if "clock_offset_seconds" in patch:
            updated["clock_offset_seconds"] = clamp_clock_offset(
                patch["clock_offset_seconds"],
                updated.get("clock_offset_seconds", 0),
            )

        if "grid_layout" in patch:
            layout = str(patch["grid_layout"]).strip().lower()
            if layout in VALID_GRID_LAYOUTS:
                updated["grid_layout"] = layout

        if "confidence_threshold" in patch:
            val = float(patch["confidence_threshold"])
            updated["confidence_threshold"] = max(0.1, min(0.95, val))

        if "cooldown_seconds" in patch:
            val = int(patch["cooldown_seconds"])
            updated["cooldown_seconds"] = max(1, min(3600, val))

        if "zone_polygon" in patch:
            cleaned = clean_polygon(patch["zone_polygon"])
            if cleaned is not None:
                updated["zone_polygon"] = cleaned

        zones = dict(updated.get("camera_zones") or {})
        raw_zones = patch.get("camera_zones")
        if isinstance(raw_zones, dict):
            for cid, zdata in raw_zones.items():
                if not isinstance(zdata, dict):
                    continue
                cur_enabled, cur_poly = get_camera_zone(updated, cid)
                next_enabled = (
                    bool(zdata["zone_enabled"])
                    if "zone_enabled" in zdata
                    else cur_enabled
                )
                next_poly = clean_polygon(zdata.get("zone_polygon")) or cur_poly
                zones[str(cid)] = {
                    "zone_enabled": next_enabled,
                    "zone_polygon": next_poly,
                }

        cam_zone_upd = patch.get("camera_zone_update")
        if isinstance(cam_zone_upd, dict) and cam_zone_upd.get("camera_id") is not None:
            cid = str(cam_zone_upd["camera_id"])
            cur_enabled, cur_poly = get_camera_zone(updated, cid)
            next_enabled = (
                bool(cam_zone_upd["zone_enabled"])
                if "zone_enabled" in cam_zone_upd
                else cur_enabled
            )
            next_poly = clean_polygon(cam_zone_upd.get("zone_polygon")) or cur_poly
            zones[cid] = {
                "zone_enabled": next_enabled,
                "zone_polygon": next_poly,
            }

        updated["camera_zones"] = zones

        self._data = updated
        if self.db is not None:
            self.db.save_runtime_config(updated)
        else:
            self.path.write_text(json.dumps(updated, indent=2), encoding="utf-8")
        return dict(self._data)

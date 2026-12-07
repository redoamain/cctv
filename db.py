"""SQLite persistence for users, sessions, NVR camera settings, runtime config, and events."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from config import Settings


def hash_password(password: str) -> str:
    """Hash a password using scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored scrypt hash."""
    try:
        scheme, salt_hex, digest_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thread-safe SQLite database wrapper for the CCTV monitor application."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'admin',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS camera_presets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    nvr_ip TEXT NOT NULL,
                    nvr_rtsp_port INTEGER NOT NULL DEFAULT 554,
                    nvr_channel INTEGER NOT NULL DEFAULT 1,
                    nvr_subtype INTEGER NOT NULL DEFAULT 1,
                    nvr_user TEXT NOT NULL DEFAULT 'admin',
                    nvr_pass TEXT NOT NULL DEFAULT '',
                    demo_mode INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    show_in_grid INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    data_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    display_time TEXT NOT NULL,
                    channel INTEGER NOT NULL,
                    camera_id INTEGER,
                    camera_name TEXT NOT NULL DEFAULT '',
                    person_count INTEGER NOT NULL,
                    max_confidence REAL NOT NULL,
                    zone_enabled INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    snapshot_url TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at DESC);

                CREATE TABLE IF NOT EXISTS push_subscriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    endpoint TEXT UNIQUE NOT NULL,
                    p256dh TEXT NOT NULL,
                    auth TEXT NOT NULL,
                    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    user_agent TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._ensure_column(conn, "camera_presets", "show_in_grid", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column(conn, "events", "camera_id", "INTEGER")
            self._ensure_column(conn, "events", "camera_name", "TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def seed_initial_data(
        self,
        settings: "Settings",
        default_runtime_config: dict[str, Any],
        legacy_config_file: Path | None = None,
        legacy_events_file: Path | None = None,
    ) -> None:
        """Seed admin user, initial settings, camera preset, and migrate legacy JSON files once."""
        with self._lock, self._connect() as conn:
            now = _utc_now_iso()

            # 1. Default admin user
            user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if user_count == 0:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at, updated_at) VALUES (?, ?, 'admin', ?, ?)",
                    (settings.admin_username, hash_password(settings.admin_password), now, now),
                )

            # 2. Initial NVR / Telegram / AI settings from .env if empty
            setting_count = conn.execute("SELECT COUNT(*) FROM app_settings").fetchone()[0]
            if setting_count == 0:
                initial_kv = {
                    "nvr_ip": settings.nvr_ip,
                    "nvr_rtsp_port": str(settings.nvr_rtsp_port),
                    "nvr_channel": str(settings.nvr_channel),
                    "nvr_subtype": str(settings.nvr_subtype),
                    "nvr_user": settings.nvr_user,
                    "nvr_pass": settings.nvr_pass,
                    "demo_mode": "1" if settings.demo_mode else "0",
                    "ai_mode": settings.ai_mode,
                    "telegram_bot_token": settings.telegram_bot_token,
                    "telegram_chat_id": settings.telegram_chat_id,
                    "active_camera_id": "",
                }
                conn.executemany(
                    "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    [(k, v, now) for k, v in initial_kv.items()],
                )

            # 3. Initial camera preset if empty
            cam_count = conn.execute("SELECT COUNT(*) FROM camera_presets").fetchone()[0]
            if cam_count == 0:
                cur = conn.execute(
                    """
                    INSERT INTO camera_presets
                        (name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype, nvr_user, nvr_pass, demo_mode, is_active, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        f"Kamera Utama (CH {settings.nvr_channel})",
                        settings.nvr_ip,
                        settings.nvr_rtsp_port,
                        settings.nvr_channel,
                        settings.nvr_subtype,
                        settings.nvr_user,
                        settings.nvr_pass,
                        1 if settings.demo_mode else 0,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES ('active_camera_id', ?, ?)",
                    (str(cur.lastrowid), now),
                )

            # 4. Runtime config (migrate data/config.json if present)
            rc_row = conn.execute("SELECT id FROM runtime_config WHERE id = 1").fetchone()
            if rc_row is None:
                merged = dict(default_runtime_config)
                if legacy_config_file and legacy_config_file.exists():
                    try:
                        loaded = json.loads(legacy_config_file.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            merged.update(loaded)
                    except (OSError, json.JSONDecodeError):
                        pass
                conn.execute(
                    "INSERT INTO runtime_config (id, data_json, updated_at) VALUES (1, ?, ?)",
                    (json.dumps(merged), now),
                )

            # 5. Events (migrate data/events.json if present)
            ev_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            if ev_count == 0 and legacy_events_file and legacy_events_file.exists():
                try:
                    loaded_events = json.loads(legacy_events_file.read_text(encoding="utf-8"))
                    if isinstance(loaded_events, list):
                        base_ts = time.time()
                        total = len(loaded_events)
                        for idx, ev in enumerate(loaded_events):
                            if not isinstance(ev, dict) or not ev.get("id"):
                                continue
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO events
                                    (id, timestamp, display_time, channel, person_count, max_confidence, zone_enabled, source, snapshot_url, created_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    str(ev["id"]),
                                    str(ev.get("timestamp", "")),
                                    str(ev.get("display_time", "")),
                                    int(ev.get("channel", 1)),
                                    int(ev.get("person_count", 1)),
                                    float(ev.get("max_confidence", 0.0)),
                                    1 if ev.get("zone_enabled") else 0,
                                    str(ev.get("source", "server")),
                                    str(ev.get("snapshot_url", "")),
                                    base_ts + (total - idx) * 0.001,
                                ),
                            )
                except (OSError, json.JSONDecodeError, ValueError, TypeError):
                    pass

    # ------------------------------------------------------------------
    # Authentication & Sessions
    # ------------------------------------------------------------------
    def authenticate_user(self, username: str, password: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, username, password_hash, role FROM users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
            if row is None or not verify_password(password, row["password_hash"]):
                return None
            return {"id": row["id"], "username": row["username"], "role": row["role"]}

    def create_session(self, user_id: int, ttl_days: int = 7) -> str:
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=ttl_days)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(timespec="seconds"),))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (
                    _hash_token(raw_token),
                    user_id,
                    expires.isoformat(timespec="seconds"),
                    now.isoformat(timespec="seconds"),
                ),
            )
        return raw_token

    def get_session_user(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token:
            return None
        token_hash = _hash_token(raw_token)
        now_iso = _utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.id, u.username, u.role, s.expires_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] < now_iso:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            return {"id": row["id"], "username": row["username"], "role": row["role"]}

    def delete_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(raw_token),))

    def update_user_password(self, user_id: int, current_password: str, new_password: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None or not verify_password(current_password, row["password_hash"]):
                return False
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (hash_password(new_password), _utc_now_iso(), user_id),
            )
            return True

    # ------------------------------------------------------------------
    # Settings & Camera Presets
    # ------------------------------------------------------------------
    def load_settings_dict(self) -> dict[str, str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def save_settings_dict(self, updates: dict[str, str]) -> None:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                [(k, str(v), now) for k, v in updates.items()],
            )

    def list_cameras(self, include_secret: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype,
                       nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at
                FROM camera_presets
                ORDER BY is_active DESC, nvr_channel ASC, id ASC
                """
            ).fetchall()
            return [self._camera_row_to_dict(r, include_secret=include_secret) for r in rows]

    def get_camera(self, camera_id: int, include_secret: bool = False) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype,
                       nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at
                FROM camera_presets WHERE id = ?
                """,
                (camera_id,),
            ).fetchone()
            if row is None:
                return None
            return self._camera_row_to_dict(row, include_secret=include_secret)

    def save_camera(self, payload: dict[str, Any], camera_id: int | None = None) -> dict[str, Any]:
        now = _utc_now_iso()
        name = str(payload.get("name", "")).strip() or f"Channel {int(payload.get('nvr_channel', 1))}"
        nvr_ip = str(payload.get("nvr_ip", "192.168.9.26")).strip()
        nvr_rtsp_port = max(1, min(65535, int(payload.get("nvr_rtsp_port", 554))))
        nvr_channel = max(1, min(64, int(payload.get("nvr_channel", 1))))
        nvr_subtype = 0 if int(payload.get("nvr_subtype", 1)) == 0 else 1
        nvr_user = str(payload.get("nvr_user", "admin")).strip()
        demo_mode = 1 if bool(payload.get("demo_mode", False)) else 0

        with self._lock, self._connect() as conn:
            if camera_id is not None:
                existing = conn.execute(
                    "SELECT nvr_pass, show_in_grid FROM camera_presets WHERE id = ?", (camera_id,)
                ).fetchone()
                if existing is None:
                    raise KeyError(camera_id)
                nvr_pass = (
                    str(payload["nvr_pass"])
                    if "nvr_pass" in payload and payload["nvr_pass"] != ""
                    else existing["nvr_pass"]
                )
                if payload.get("clear_nvr_pass"):
                    nvr_pass = ""
                show_in_grid = (
                    (1 if bool(payload["show_in_grid"]) else 0)
                    if "show_in_grid" in payload
                    else int(existing["show_in_grid"])
                )
                conn.execute(
                    """
                    UPDATE camera_presets
                    SET name = ?, nvr_ip = ?, nvr_rtsp_port = ?, nvr_channel = ?, nvr_subtype = ?,
                        nvr_user = ?, nvr_pass = ?, demo_mode = ?, show_in_grid = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        nvr_ip,
                        nvr_rtsp_port,
                        nvr_channel,
                        nvr_subtype,
                        nvr_user,
                        nvr_pass,
                        demo_mode,
                        show_in_grid,
                        now,
                        camera_id,
                    ),
                )
                target_id = camera_id
            else:
                nvr_pass = str(payload.get("nvr_pass", ""))
                show_in_grid = 1 if bool(payload.get("show_in_grid", True)) else 0
                cur = conn.execute(
                    """
                    INSERT INTO camera_presets
                        (name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype, nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        name,
                        nvr_ip,
                        nvr_rtsp_port,
                        nvr_channel,
                        nvr_subtype,
                        nvr_user,
                        nvr_pass,
                        demo_mode,
                        show_in_grid,
                        now,
                    ),
                )
                target_id = int(cur.lastrowid)

            row = conn.execute(
                """
                SELECT id, name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype,
                       nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at
                FROM camera_presets WHERE id = ?
                """,
                (target_id,),
            ).fetchone()
            assert row is not None
            return self._camera_row_to_dict(row)

    def activate_camera(self, camera_id: int) -> dict[str, Any] | None:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype,
                       nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at
                FROM camera_presets WHERE id = ?
                """,
                (camera_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE camera_presets SET is_active = 0")
            conn.execute(
                "UPDATE camera_presets SET is_active = 1, updated_at = ? WHERE id = ?",
                (now, camera_id),
            )
            updates = {
                "nvr_ip": row["nvr_ip"],
                "nvr_rtsp_port": str(row["nvr_rtsp_port"]),
                "nvr_channel": str(row["nvr_channel"]),
                "nvr_subtype": str(row["nvr_subtype"]),
                "nvr_user": row["nvr_user"],
                "nvr_pass": row["nvr_pass"],
                "demo_mode": "1" if row["demo_mode"] else "0",
                "active_camera_id": str(camera_id),
            }
            conn.executemany(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                [(k, v, now) for k, v in updates.items()],
            )
            return self._camera_row_to_dict(row, include_secret=True, force_active=True)

    def set_camera_grid_visibility(self, camera_id: int, show_in_grid: bool) -> dict[str, Any] | None:
        """Toggle whether a camera preset is displayed in the multi-camera monitor grid."""
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM camera_presets WHERE id = ?",
                (camera_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE camera_presets SET show_in_grid = ?, updated_at = ? WHERE id = ?",
                (1 if show_in_grid else 0, now, camera_id),
            )
            updated = conn.execute(
                """
                SELECT id, name, nvr_ip, nvr_rtsp_port, nvr_channel, nvr_subtype,
                       nvr_user, nvr_pass, demo_mode, is_active, show_in_grid, updated_at
                FROM camera_presets WHERE id = ?
                """,
                (camera_id,),
            ).fetchone()
            assert updated is not None
            return self._camera_row_to_dict(updated)

    def update_active_camera_connection(self, settings: "Settings") -> int | None:
        """Sync the active camera_presets row when NVR settings are saved directly."""
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM camera_presets WHERE is_active = 1 ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            cam_id = int(row["id"])
            conn.execute(
                """
                UPDATE camera_presets
                SET nvr_ip = ?, nvr_rtsp_port = ?, nvr_channel = ?, nvr_subtype = ?,
                    nvr_user = ?, nvr_pass = ?, demo_mode = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    settings.nvr_ip,
                    settings.nvr_rtsp_port,
                    settings.nvr_channel,
                    settings.nvr_subtype,
                    settings.nvr_user,
                    settings.nvr_pass,
                    1 if settings.demo_mode else 0,
                    now,
                    cam_id,
                ),
            )
            return cam_id

    def delete_camera(self, camera_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT is_active FROM camera_presets WHERE id = ?", (camera_id,)).fetchone()
            if row is None or row["is_active"]:
                return False
            conn.execute("DELETE FROM camera_presets WHERE id = ?", (camera_id,))
            return True

    @staticmethod
    def _camera_row_to_dict(
        row: sqlite3.Row,
        include_secret: bool = False,
        force_active: bool | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": row["id"],
            "name": row["name"],
            "nvr_ip": row["nvr_ip"],
            "nvr_rtsp_port": row["nvr_rtsp_port"],
            "nvr_channel": row["nvr_channel"],
            "nvr_subtype": row["nvr_subtype"],
            "nvr_user": row["nvr_user"],
            "has_nvr_pass": bool(row["nvr_pass"]),
            "demo_mode": bool(row["demo_mode"]),
            "is_active": force_active if force_active is not None else bool(row["is_active"]),
            "show_in_grid": bool(row["show_in_grid"]),
            "updated_at": row["updated_at"],
        }
        if include_secret:
            data["nvr_pass"] = row["nvr_pass"]
        return data

    # ------------------------------------------------------------------
    # Runtime Config
    # ------------------------------------------------------------------
    def get_runtime_config(self, defaults: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT data_json FROM runtime_config WHERE id = 1").fetchone()
            if row is None:
                return dict(defaults)
            try:
                loaded = json.loads(row["data_json"])
                merged = dict(defaults)
                if isinstance(loaded, dict):
                    merged.update(loaded)
                return merged
            except json.JSONDecodeError:
                return dict(defaults)

    def save_runtime_config(self, data: dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO runtime_config (id, data_json, updated_at) VALUES (1, ?, ?)",
                (json.dumps(data), now),
            )

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, display_time, channel, camera_id, camera_name, person_count,
                       max_confidence, zone_enabled, source, snapshot_url
                FROM events
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "timestamp": r["timestamp"],
                    "display_time": r["display_time"],
                    "channel": r["channel"],
                    "camera_id": r["camera_id"],
                    "camera_name": r["camera_name"] or "",
                    "person_count": r["person_count"],
                    "max_confidence": r["max_confidence"],
                    "zone_enabled": bool(r["zone_enabled"]),
                    "source": r["source"],
                    "snapshot_url": r["snapshot_url"],
                }
                for r in rows
            ]

    def insert_event(self, event: dict[str, Any], max_events: int = 200) -> list[str]:
        """Insert a new event and prune older entries beyond max_events, returning pruned snapshot filenames."""
        removed_files: list[str] = []
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO events
                    (id, timestamp, display_time, channel, camera_id, camera_name, person_count, max_confidence, zone_enabled, source, snapshot_url, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["id"],
                    event["timestamp"],
                    event["display_time"],
                    int(event["channel"]),
                    int(event["camera_id"]) if event.get("camera_id") is not None else None,
                    str(event.get("camera_name", "")),
                    int(event["person_count"]),
                    float(event["max_confidence"]),
                    1 if event["zone_enabled"] else 0,
                    event["source"],
                    event["snapshot_url"],
                    time.time(),
                ),
            )
            old_rows = conn.execute(
                """
                SELECT id, snapshot_url FROM events
                ORDER BY created_at DESC
                LIMIT -1 OFFSET ?
                """,
                (max_events,),
            ).fetchall()
            if old_rows:
                conn.executemany("DELETE FROM events WHERE id = ?", [(r["id"],) for r in old_rows])
                for r in old_rows:
                    name = Path(r["snapshot_url"]).name
                    if name:
                        removed_files.append(name)
        return removed_files

    def clear_events(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM events")

    # ------------------------------------------------------------------
    # PWA Web Push Subscriptions
    # ------------------------------------------------------------------
    def upsert_push_subscription(
        self,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_id: int | None = None,
        user_agent: str = "",
    ) -> None:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO push_subscriptions (endpoint, p256dh, auth, user_id, user_agent, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(endpoint) DO UPDATE SET
                    p256dh = excluded.p256dh,
                    auth = excluded.auth,
                    user_id = excluded.user_id,
                    user_agent = excluded.user_agent,
                    updated_at = excluded.updated_at
                """,
                (endpoint, p256dh, auth, user_id, user_agent[:240], now, now),
            )

    def list_push_subscriptions(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, endpoint, p256dh, auth, user_id, user_agent, updated_at FROM push_subscriptions ORDER BY id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def count_push_subscriptions(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0])

    def delete_push_subscription(self, endpoint: str) -> None:
        if not endpoint:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))

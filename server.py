"""Web server for Dahua NVR CCTV monitoring, human intrusion detection, auth, and admin."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from config import (
    BASE_DIR,
    CONFIG_FILE,
    DB_FILE,
    DEFAULT_RUNTIME_CONFIG,
    DEFAULT_TIMEZONE,
    EVENTS_FILE,
    RuntimeConfigStore,
    Settings,
    clamp_clock_offset,
    get_app_now,
    get_app_tz_now,
    get_camera_zone,
    get_timezone_label,
    get_wall_epoch_ms,
    is_within_time_window,
    normalize_timezone,
    parse_cctv_datetime,
)
from db import Database
from detector import ServerPersonDetector
from event_store import EventStore
from geometry import filter_intruding_boxes
from nvr_clock import fetch_dahua_nvr_time
from push_notifier import WEBPUSH_CRYPTO_AVAILABLE, get_or_create_vapid_keys, send_webpush_to_all
from rtsp_client import probe_rtsp_endpoint
from stream_manager import StreamManager
from telegram_notifier import send_telegram_alert, send_telegram_alert_detailed

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("cctv-server")

STATIC_DIR = BASE_DIR / "static"
SESSION_COOKIE_NAME = "cctv_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
PUBLIC_EXACT_PATHS = {
    "/login",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/health",
    "/manifest.webmanifest",
    "/sw.js",
}

@dataclass
class AppState:
    settings: Settings


KEY_DB = web.AppKey("db", Database)
KEY_STATE = web.AppKey("state", AppState)
KEY_RUNTIME_CFG = web.AppKey("runtime_cfg", RuntimeConfigStore)
KEY_EVENTS = web.AppKey("events", EventStore)
KEY_STREAM = web.AppKey("stream", StreamManager)
KEY_STREAMS = web.AppKey("streams", dict)
KEY_DETECTOR = web.AppKey("detector", ServerPersonDetector)
KEY_WS_CLIENTS = web.AppKey("ws_clients", set)
KEY_AI_TASK = web.AppKey("ai_task", asyncio.Task)
REQ_USER = web.RequestKey("user", dict)


def _build_camera_rtsp(cam: dict[str, Any]) -> str:
    """Build RTSP URL for a camera_presets record."""
    return Settings(
        nvr_ip=cam["nvr_ip"],
        nvr_rtsp_port=cam["nvr_rtsp_port"],
        nvr_channel=cam["nvr_channel"],
        nvr_subtype=cam["nvr_subtype"],
        nvr_user=cam["nvr_user"],
        nvr_pass=cam.get("nvr_pass", ""),
        demo_mode=bool(cam["demo_mode"]),
    ).build_rtsp_url()


def _get_active_camera_id(db: Database) -> int | None:
    raw_id = db.load_settings_dict().get("active_camera_id", "")
    return int(raw_id) if raw_id.isdigit() else None


def _mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def _build_clock_status(rc: dict[str, Any]) -> dict[str, Any]:
    """Build synchronized app clock, timezone, and schedule evaluation fields."""
    app_now = get_app_now(rc)
    tz_name = normalize_timezone(rc.get("app_timezone", DEFAULT_TIMEZONE))
    offset_sec = clamp_clock_offset(rc.get("clock_offset_seconds", 0))
    schedule_enabled = bool(rc.get("telegram_schedule_enabled", True))
    pwa_schedule_enabled = bool(rc.get("pwa_schedule_enabled", True))
    start_time = str(rc.get("telegram_start_time", "16:05"))
    end_time = str(rc.get("telegram_end_time", "06:00"))
    in_window = (
        is_within_time_window(start_time, end_time, now=app_now)
        if schedule_enabled
        else True
    )
    pwa_in_schedule = in_window if (schedule_enabled and pwa_schedule_enabled) else True
    server_os_now = datetime.now().astimezone()
    return {
        "app_timezone": tz_name,
        "app_tz_label": get_timezone_label(app_now, tz_name),
        "clock_offset_seconds": offset_sec,
        "app_time_iso": app_now.isoformat(timespec="seconds"),
        "app_clock_display": app_now.strftime("%d %b %Y %H:%M:%S"),
        "app_clock_hhmmss": app_now.strftime("%H:%M:%S"),
        "app_wall_epoch_ms": get_wall_epoch_ms(app_now),
        "server_os_time_display": server_os_now.strftime("%d %b %Y %H:%M:%S %Z"),
        "telegram_schedule_enabled": schedule_enabled,
        "telegram_start_time": start_time,
        "telegram_end_time": end_time,
        "telegram_in_schedule": in_window,
        "pwa_schedule_enabled": pwa_schedule_enabled,
        "pwa_in_schedule": pwa_in_schedule,
    }


def _serialize_admin_settings(
    cfg: Settings,
    db: Database,
    runtime_cfg: RuntimeConfigStore | None = None,
) -> dict[str, Any]:
    raw_db = db.load_settings_dict()
    active_cam_id = raw_db.get("active_camera_id", "")
    rc = runtime_cfg.get() if runtime_cfg is not None else DEFAULT_RUNTIME_CONFIG
    clock_info = _build_clock_status(rc)
    return {
        "nvr_ip": cfg.nvr_ip,
        "nvr_rtsp_port": cfg.nvr_rtsp_port,
        "nvr_channel": cfg.nvr_channel,
        "nvr_subtype": cfg.nvr_subtype,
        "nvr_user": cfg.nvr_user,
        "has_nvr_pass": bool(cfg.nvr_pass),
        "demo_mode": cfg.demo_mode,
        "ai_mode": cfg.ai_mode,
        "telegram_chat_id": cfg.telegram_chat_id,
        "has_telegram_token": bool(cfg.telegram_bot_token),
        "telegram_token_masked": _mask_token(cfg.telegram_bot_token),
        **clock_info,
        "rtsp_masked": cfg.masked_rtsp_url(),
        "active_camera_id": int(active_cam_id) if active_cam_id.isdigit() else None,
        "db_path": str(db.db_path),
    }


@web.middleware
async def auth_middleware(
    request: web.Request, handler: Any
) -> web.StreamResponse:
    path = request.path
    if path in PUBLIC_EXACT_PATHS or path.startswith("/static/"):
        return await handler(request)

    db = request.app[KEY_DB]
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    user = db.get_session_user(token)

    if user is None:
        if path.startswith("/api/") or path == "/ws" or path.startswith("/snapshots/"):
            return web.json_response({"error": "Authentication required"}, status=401)
        raise web.HTTPFound("/login")

    request[REQ_USER] = user
    if (path == "/admin" or path.startswith("/api/admin/")) and user["role"] != "admin":
        if path.startswith("/api/"):
            return web.json_response({"error": "Admin access required"}, status=403)
        raise web.HTTPForbidden(text="Admin access required")

    return await handler(request)


@web.middleware
async def no_stale_cache_middleware(
    request: web.Request, handler: Any
) -> web.StreamResponse:
    """Prevent browsers/PWAs from serving stale mismatched HTML, JS, or CSS."""
    resp = await handler(request)
    path = request.path
    if path in {"/", "/admin", "/login"} or path.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    config_store: RuntimeConfigStore | None = None,
    event_store: EventStore | None = None,
) -> web.Application:
    """Create and configure the aiohttp web application."""
    base_cfg = settings or Settings.from_env(BASE_DIR / ".env")
    database = db or Database(DB_FILE)
    database.seed_initial_data(
        base_cfg,
        DEFAULT_RUNTIME_CONFIG,
        legacy_config_file=CONFIG_FILE if db is None else None,
        legacy_events_file=EVENTS_FILE if db is None else None,
    )
    cfg = base_cfg.apply_db_dict(database.load_settings_dict())
    database.update_active_camera_connection(cfg)

    runtime_cfg = config_store or RuntimeConfigStore(db=database)
    events = event_store or EventStore(db=database)
    streams: dict[int, StreamManager] = {}
    active_stream: StreamManager | None = None
    now_fn = lambda: get_app_now(runtime_cfg.get())

    for cam in database.list_cameras(include_secret=True):
        if cam["show_in_grid"] or cam["is_active"]:
            mgr = StreamManager(
                rtsp_url=_build_camera_rtsp(cam),
                demo_mode=bool(cam["demo_mode"]),
                now_fn=now_fn,
            )
            streams[cam["id"]] = mgr
            if cam["is_active"] or active_stream is None:
                active_stream = mgr

    if active_stream is None:
        active_stream = StreamManager(
            rtsp_url=cfg.build_rtsp_url(),
            demo_mode=cfg.demo_mode,
            now_fn=now_fn,
        )

    detector = ServerPersonDetector()

    if cfg.ai_mode == "server":
        detector.initialize()

    app = web.Application(
        client_max_size=2 * 1024 * 1024,
        middlewares=[no_stale_cache_middleware, auth_middleware],
    )
    app[KEY_DB] = database
    app[KEY_STATE] = AppState(settings=cfg)
    app[KEY_RUNTIME_CFG] = runtime_cfg
    app[KEY_EVENTS] = events
    app[KEY_STREAM] = active_stream
    app[KEY_STREAMS] = streams
    app[KEY_DETECTOR] = detector
    app[KEY_WS_CLIENTS] = set()

    app.on_startup.append(_on_startup)
    app.on_shutdown.append(_on_shutdown)

    app.router.add_get("/login", handle_login_page)
    app.router.add_post("/api/auth/login", handle_auth_login)
    app.router.add_post("/api/auth/logout", handle_auth_logout)
    app.router.add_get("/api/auth/me", handle_auth_me)
    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/manifest.webmanifest", handle_manifest)
    app.router.add_get("/sw.js", handle_service_worker)

    app.router.add_get("/", handle_index)
    app.router.add_get("/admin", handle_admin_page)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/api/config", handle_get_config)
    app.router.add_post("/api/config", handle_post_config)
    app.router.add_get("/api/stream", handle_mjpeg_stream)
    app.router.add_get("/api/frame.jpg", handle_latest_frame)
    app.router.add_get("/api/cameras/{camera_id}/stream", handle_camera_mjpeg_stream)
    app.router.add_get("/api/cameras/{camera_id}/frame.jpg", handle_camera_latest_frame)
    app.router.add_post("/api/cameras/{camera_id}/grid", handle_camera_toggle_grid)
    app.router.add_get("/api/events", handle_get_events)
    app.router.add_post("/api/events", handle_post_event)
    app.router.add_delete("/api/events", handle_delete_events)
    app.router.add_get("/api/push/status", handle_push_status)
    app.router.add_post("/api/push/subscribe", handle_push_subscribe)
    app.router.add_post("/api/push/unsubscribe", handle_push_unsubscribe)
    app.router.add_post("/api/push/test", handle_push_test)
    app.router.add_get("/ws", handle_websocket)

    app.router.add_get("/api/admin/settings", handle_admin_get_settings)
    app.router.add_post("/api/admin/settings", handle_admin_post_settings)
    app.router.add_get("/api/admin/cameras", handle_admin_list_cameras)
    app.router.add_post("/api/admin/cameras", handle_admin_save_camera)
    app.router.add_post("/api/admin/cameras/{camera_id}/activate", handle_admin_activate_camera)
    app.router.add_delete("/api/admin/cameras/{camera_id}", handle_admin_delete_camera)
    app.router.add_post("/api/admin/nvr/test-rtsp", handle_admin_test_rtsp)
    app.router.add_post("/api/admin/telegram/test", handle_admin_test_telegram)
    app.router.add_post("/api/admin/clock/sync-manual", handle_admin_clock_sync_manual)
    app.router.add_post("/api/admin/clock/sync-browser", handle_admin_clock_sync_browser)
    app.router.add_post("/api/admin/clock/sync-nvr", handle_admin_clock_sync_nvr)
    app.router.add_post("/api/admin/password", handle_admin_change_password)

    app.router.add_static("/static", STATIC_DIR, show_index=False)
    events.snapshot_dir.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/snapshots", events.snapshot_dir, show_index=False)

    return app


async def _on_startup(app: web.Application) -> None:
    started: set[int] = set()
    for mgr in app[KEY_STREAMS].values():
        mgr.start()
        started.add(id(mgr))
    if id(app[KEY_STREAM]) not in started:
        app[KEY_STREAM].start()
    cfg = app[KEY_STATE].settings
    detector = app[KEY_DETECTOR]
    if cfg.ai_mode == "server" and detector.available:
        app[KEY_AI_TASK] = asyncio.create_task(_server_ai_loop(app), name="server-ai-loop")
    logger.info("Dashboard aktif di http://%s:%s", cfg.host, cfg.port)


async def _on_shutdown(app: web.Application) -> None:
    ai_task = app.get(KEY_AI_TASK)
    if ai_task:
        ai_task.cancel()
        try:
            await ai_task
        except asyncio.CancelledError:
            pass

    stopped: set[int] = set()
    for mgr in list(app[KEY_STREAMS].values()):
        stopped.add(id(mgr))
        await mgr.stop()
    if id(app[KEY_STREAM]) not in stopped:
        await app[KEY_STREAM].stop()

    for ws in list(app[KEY_WS_CLIENTS]):
        await ws.close()


async def _sync_camera_streams(app: web.Application) -> None:
    """Ensure StreamManager instances match cameras enabled for grid or active display."""
    db = app[KEY_DB]
    streams: dict[int, StreamManager] = app[KEY_STREAMS]
    runtime_cfg = app[KEY_RUNTIME_CFG]
    now_fn = lambda: get_app_now(runtime_cfg.get())

    cams = db.list_cameras(include_secret=True)
    desired = {c["id"]: c for c in cams if c["show_in_grid"] or c["is_active"]}

    for cam_id in list(streams.keys()):
        if cam_id not in desired:
            await streams.pop(cam_id).stop()

    active_mgr: StreamManager | None = None
    for cam_id, cam in desired.items():
        rtsp_url = _build_camera_rtsp(cam)
        demo_mode = bool(cam["demo_mode"])
        mgr = streams.get(cam_id)
        if mgr is None:
            mgr = StreamManager(rtsp_url=rtsp_url, demo_mode=demo_mode, now_fn=now_fn)
            streams[cam_id] = mgr
            mgr.start()
        elif mgr.rtsp_url != rtsp_url or mgr.demo_mode != demo_mode:
            await mgr.reconfigure(rtsp_url, demo_mode)

        if cam["is_active"] or active_mgr is None:
            active_mgr = mgr

    if active_mgr is not None:
        app[KEY_STREAM] = active_mgr


async def _broadcast_ws(app: web.Application, payload: dict[str, Any]) -> None:
    dead: list[web.WebSocketResponse] = []
    for ws in list(app[KEY_WS_CLIENTS]):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        app[KEY_WS_CLIENTS].discard(ws)


async def _apply_new_settings(
    app: web.Application,
    new_cfg: Settings,
    active_camera_id: int | None = None,
) -> None:
    db = app[KEY_DB]
    updates = new_cfg.to_db_dict()
    if active_camera_id is not None:
        updates["active_camera_id"] = str(active_camera_id)
    else:
        db.update_active_camera_connection(new_cfg)
    db.save_settings_dict(updates)
    app[KEY_STATE].settings = new_cfg

    await _sync_camera_streams(app)
    if not app[KEY_STREAMS]:
        await app[KEY_STREAM].reconfigure(new_cfg.build_rtsp_url(), new_cfg.demo_mode)

    detector = app[KEY_DETECTOR]
    ai_task = app.get(KEY_AI_TASK)
    if new_cfg.ai_mode == "server":
        if not detector.available:
            detector.initialize()
        if detector.available and (ai_task is None or ai_task.done()):
            app[KEY_AI_TASK] = asyncio.create_task(_server_ai_loop(app), name="server-ai-loop")
    else:
        if ai_task and not ai_task.done():
            ai_task.cancel()
            try:
                await ai_task
            except asyncio.CancelledError:
                pass
            app.pop(KEY_AI_TASK, None)
        await _broadcast_ws(app, {"type": "detections", "boxes": []})

    await _broadcast_ws(
        app,
        {
            "type": "stream_reconfigured",
            "nvr_ip": new_cfg.nvr_ip,
            "channel": new_cfg.nvr_channel,
            "demo_mode": new_cfg.demo_mode,
        },
    )


async def _trigger_intrusion(
    app: web.Application,
    frame_jpeg: bytes,
    boxes: list[dict[str, Any]],
    source: str,
    camera_id: int | None = None,
) -> dict[str, Any] | None:
    cfg = app[KEY_STATE].settings
    db = app[KEY_DB]
    runtime_cfg = app[KEY_RUNTIME_CFG]
    events = app[KEY_EVENTS]

    target_cam_id = camera_id if camera_id is not None else _get_active_camera_id(db)
    cam = db.get_camera(target_cam_id) if target_cam_id is not None else None
    channel = cam["nvr_channel"] if cam is not None else cfg.nvr_channel
    camera_name = cam["name"] if cam is not None else ""

    current = runtime_cfg.get()
    app_now = get_app_now(current)
    zone_enabled, zone_polygon = get_camera_zone(current, target_cam_id)
    intruding = filter_intruding_boxes(
        boxes,
        zone_polygon,
        zone_enabled,
    )
    if not intruding:
        return None

    event, snapshot_path = events.record_intrusion(
        frame_jpeg=frame_jpeg,
        intruding_boxes=intruding,
        channel=channel,
        polygon=zone_polygon,
        zone_enabled=zone_enabled,
        cooldown_seconds=current["cooldown_seconds"],
        source=source,
        event_time=app_now,
        camera_id=target_cam_id,
        camera_name=camera_name,
    )
    if event is None:
        return None

    schedule_on = bool(current.get("telegram_schedule_enabled", True))
    start_hhmm = str(current.get("telegram_start_time", "16:05"))
    end_hhmm = str(current.get("telegram_end_time", "06:00"))
    in_window = is_within_time_window(start_hhmm, end_hhmm, now=app_now) if schedule_on else True

    pwa_schedule_on = bool(current.get("pwa_schedule_enabled", True))
    pwa_allowed_by_schedule = in_window if (schedule_on and pwa_schedule_on) else True
    should_pwa_notify = bool(current.get("pwa_enabled", True)) and pwa_allowed_by_schedule

    await _broadcast_ws(
        app,
        {
            "type": "intrusion",
            "event": event,
            "camera_id": target_cam_id,
            "boxes": intruding,
            "pwa_notify": should_pwa_notify,
        },
    )

    zone_note = "di dalam zona pantau" if zone_enabled else "di area kamera"
    cam_label = f"{camera_name} (CH {channel})" if camera_name else f"Channel {channel}"

    if current.get("pwa_enabled", True):
        if not pwa_allowed_by_schedule:
            logger.info(
                "Deteksi di luar jadwal notifikasi PWA (%s-%s, jam aplikasi %s); Web Push PWA dilewati.",
                start_hhmm,
                end_hhmm,
                app_now.strftime("%H:%M:%S"),
            )
        elif db.count_push_subscriptions() > 0:
            push_payload = {
                "title": f"PERINGATAN CCTV · {cam_label}",
                "body": (
                    f"Terdeteksi {event['person_count']} manusia {zone_note} · "
                    f"{event['display_time']} ({int(event['max_confidence'] * 100)}%)"
                ),
                "tag": f"cctv-intrusion-{event['id']}",
                "icon": "/static/icons/icon-192.png",
                "badge": "/static/icons/icon-192.png",
                "image": event.get("snapshot_url", ""),
                "url": "/",
                "snapshot_url": event.get("snapshot_url", ""),
                "requireInteraction": True,
            }
            asyncio.create_task(send_webpush_to_all(db, push_payload))

    if current.get("telegram_enabled") and cfg.telegram_bot_token and cfg.telegram_chat_id:
        if schedule_on and not in_window:
            logger.info(
                "Deteksi di luar jadwal Telegram (%s-%s, jam aplikasi %s); notifikasi Telegram dilewati.",
                start_hhmm,
                end_hhmm,
                app_now.strftime("%H:%M:%S"),
            )
        else:
            caption = (
                f"PERINGATAN CCTV · {cam_label}\n"
                f"Terdeteksi {event['person_count']} manusia {zone_note}.\n"
                f"Waktu: {event['display_time']}\n"
                f"Akurasi: {int(event['max_confidence'] * 100)}%"
            )
            asyncio.create_task(
                send_telegram_alert(
                    cfg.telegram_bot_token,
                    cfg.telegram_chat_id,
                    caption,
                    snapshot_path,
                )
            )

    return event


async def _server_ai_loop(app: web.Application) -> None:
    """Continuously run server-side person detection across all active/grid cameras."""
    detector = app[KEY_DETECTOR]
    runtime_cfg = app[KEY_RUNTIME_CFG]
    last_seq_by_cam: dict[int, int] = {}
    had_boxes_by_cam: dict[int, bool] = {}

    while True:
        await asyncio.sleep(0.15)
        streams = list(app[KEY_STREAMS].items())
        if not streams:
            continue
        conf = runtime_cfg.get()["confidence_threshold"]
        for cam_id, stream in streams:
            frame = stream.latest_frame
            if frame is None or stream.frame_seq == last_seq_by_cam.get(cam_id, -1):
                continue
            last_seq_by_cam[cam_id] = stream.frame_seq
            boxes = await asyncio.to_thread(detector.detect, frame, conf)
            if boxes:
                had_boxes_by_cam[cam_id] = True
                await _broadcast_ws(
                    app,
                    {"type": "detections", "camera_id": cam_id, "boxes": boxes},
                )
                await _trigger_intrusion(app, frame, boxes, source="server", camera_id=cam_id)
            elif had_boxes_by_cam.get(cam_id):
                had_boxes_by_cam[cam_id] = False
                await _broadcast_ws(
                    app,
                    {"type": "detections", "camera_id": cam_id, "boxes": []},
                )


# ----------------------------------------------------------------------
# Auth Handlers
# ----------------------------------------------------------------------
async def handle_login_page(request: web.Request) -> web.StreamResponse:
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    if token and request.app[KEY_DB].get_session_user(token) is not None:
        raise web.HTTPFound("/")
    return web.FileResponse(STATIC_DIR / "login.html")


async def handle_auth_login(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body JSON tidak valid"}, status=400)

    username = str(payload.get("username", "")).strip()
    password = str(payload.get("password", ""))
    if not username or not password:
        return web.json_response({"error": "Username dan password wajib diisi"}, status=400)

    db = request.app[KEY_DB]
    user = await asyncio.to_thread(db.authenticate_user, username, password)
    if user is None:
        return web.json_response({"error": "Username atau password salah"}, status=401)

    token = db.create_session(user["id"])
    resp = web.json_response({"ok": True, "user": user})
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="Lax",
        path="/",
    )
    return resp


async def handle_auth_logout(request: web.Request) -> web.Response:
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    if token:
        request.app[KEY_DB].delete_session(token)
    resp = web.json_response({"ok": True})
    resp.del_cookie(SESSION_COOKIE_NAME, path="/")
    return resp


async def handle_auth_me(request: web.Request) -> web.Response:
    return web.json_response({"user": request[REQ_USER]})


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def handle_manifest(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        headers={"Content-Type": "application/manifest+json; charset=utf-8"},
    )


async def handle_service_worker(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(
        STATIC_DIR / "sw.js",
        headers={
            "Content-Type": "application/javascript; charset=utf-8",
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


# ----------------------------------------------------------------------
# Monitor Pages & Stream / Detection API
# ----------------------------------------------------------------------
async def handle_index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_admin_page(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "admin.html")


async def handle_status(request: web.Request) -> web.Response:
    cfg = request.app[KEY_STATE].settings
    db = request.app[KEY_DB]
    stream = request.app[KEY_STREAM]
    detector = request.app[KEY_DETECTOR]
    events = request.app[KEY_EVENTS]
    raw_db = db.load_settings_dict()
    active_cam_id = raw_db.get("active_camera_id", "")

    rc = request.app[KEY_RUNTIME_CFG].get()
    clock_info = _build_clock_status(rc)
    streams = request.app[KEY_STREAMS]

    cameras = []
    for c in db.list_cameras():
        mgr = streams.get(c["id"])
        z_enabled, z_poly = get_camera_zone(rc, c["id"])
        cameras.append(
            {
                "id": c["id"],
                "name": c["name"],
                "nvr_ip": c["nvr_ip"],
                "nvr_channel": c["nvr_channel"],
                "nvr_subtype": c["nvr_subtype"],
                "demo_mode": c["demo_mode"],
                "is_active": c["is_active"],
                "show_in_grid": c["show_in_grid"],
                "stream_state": mgr.status.state if mgr else "stopped",
                "fps": mgr.status.fps if mgr else 0.0,
                "frames_received": mgr.status.frames_received if mgr else 0,
                "last_error": mgr.status.last_error if mgr else "",
                "zone_enabled": z_enabled,
                "zone_polygon": z_poly,
            }
        )

    effective_ai = "server" if (cfg.ai_mode == "server" and detector.available) else "browser"
    return web.json_response(
        {
            "nvr_ip": cfg.nvr_ip,
            "rtsp_port": cfg.nvr_rtsp_port,
            "channel": cfg.nvr_channel,
            "subtype": cfg.nvr_subtype,
            "rtsp_masked": cfg.masked_rtsp_url(),
            "demo_mode": cfg.demo_mode,
            "stream_state": stream.status.state,
            "fps": stream.status.fps,
            "frames_received": stream.status.frames_received,
            "last_error": stream.status.last_error,
            "ai_mode": effective_ai,
            "configured_ai_mode": cfg.ai_mode,
            "server_ai_available": detector.available,
            "server_ai_status": detector.status_message,
            "telegram_configured": bool(cfg.telegram_bot_token and cfg.telegram_chat_id),
            **clock_info,
            "grid_layout": rc.get("grid_layout", "auto"),
            "pwa_enabled": bool(rc.get("pwa_enabled", True)),
            "pwa_push_available": WEBPUSH_CRYPTO_AVAILABLE,
            "pwa_subscription_count": db.count_push_subscriptions(),
            "event_count": len(events.list_events(limit=200)),
            "active_camera_id": int(active_cam_id) if active_cam_id.isdigit() else None,
            "cameras": cameras,
            "user": request[REQ_USER],
        }
    )


async def handle_get_config(request: web.Request) -> web.Response:
    return web.json_response(request.app[KEY_RUNTIME_CFG].get())


async def handle_post_config(request: web.Request) -> web.Response:
    runtime_cfg = request.app[KEY_RUNTIME_CFG]
    db = request.app[KEY_DB]
    try:
        patch = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(patch, dict):
        return web.json_response({"error": "JSON object expected"}, status=400)

    normalized_patch = dict(patch)
    active_cam_id = _get_active_camera_id(db)
    raw_cam_id = normalized_patch.pop("camera_id", None)

    if raw_cam_id is not None and ("zone_enabled" in normalized_patch or "zone_polygon" in normalized_patch):
        zone_upd: dict[str, Any] = {"camera_id": raw_cam_id}
        if "zone_enabled" in normalized_patch:
            zone_upd["zone_enabled"] = normalized_patch["zone_enabled"]
            if active_cam_id is None or int(raw_cam_id) != active_cam_id:
                normalized_patch.pop("zone_enabled", None)
        if "zone_polygon" in normalized_patch:
            zone_upd["zone_polygon"] = normalized_patch["zone_polygon"]
            if active_cam_id is None or int(raw_cam_id) != active_cam_id:
                normalized_patch.pop("zone_polygon", None)
        normalized_patch["camera_zone_update"] = zone_upd
    elif active_cam_id is not None and (
        "zone_enabled" in normalized_patch or "zone_polygon" in normalized_patch
    ):
        zone_upd = {"camera_id": active_cam_id}
        if "zone_enabled" in normalized_patch:
            zone_upd["zone_enabled"] = normalized_patch["zone_enabled"]
        if "zone_polygon" in normalized_patch:
            zone_upd["zone_polygon"] = normalized_patch["zone_polygon"]
        normalized_patch["camera_zone_update"] = zone_upd

    updated = runtime_cfg.update(normalized_patch)
    await _broadcast_ws(request.app, {"type": "config", "config": updated})
    return web.json_response(updated)


def _latest_frame_response(stream: StreamManager | None) -> web.Response:
    if stream is None or stream.latest_frame is None:
        return web.Response(status=503, text="Stream frame not ready yet")
    return web.Response(
        body=stream.latest_frame,
        content_type="image/jpeg",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


async def _mjpeg_stream_response(
    request: web.Request,
    stream: StreamManager | None,
) -> web.StreamResponse:
    if stream is None:
        return web.Response(status=404, text="Camera stream not found")
    response = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=frame",
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
    await response.prepare(request)

    try:
        async for jpeg in stream.iter_frames():
            header = (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n"
                + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
            )
            await response.write(header + jpeg + b"\r\n")
    except (asyncio.CancelledError, ConnectionError):
        pass
    return response


def _resolve_stream_for_request(request: web.Request) -> StreamManager | None:
    raw_cam_id = request.query.get("camera_id")
    if raw_cam_id:
        try:
            cam_id = int(raw_cam_id)
        except ValueError:
            return None
        return request.app[KEY_STREAMS].get(cam_id)
    return request.app[KEY_STREAM]


async def handle_latest_frame(request: web.Request) -> web.Response:
    return _latest_frame_response(_resolve_stream_for_request(request))


async def handle_mjpeg_stream(request: web.Request) -> web.StreamResponse:
    return await _mjpeg_stream_response(request, _resolve_stream_for_request(request))


async def handle_camera_latest_frame(request: web.Request) -> web.Response:
    try:
        camera_id = int(request.match_info["camera_id"])
    except ValueError:
        return web.Response(status=400, text="Invalid camera ID")
    return _latest_frame_response(request.app[KEY_STREAMS].get(camera_id))


async def handle_camera_mjpeg_stream(request: web.Request) -> web.StreamResponse:
    try:
        camera_id = int(request.match_info["camera_id"])
    except ValueError:
        return web.Response(status=400, text="Invalid camera ID")
    return await _mjpeg_stream_response(request, request.app[KEY_STREAMS].get(camera_id))


async def handle_camera_toggle_grid(request: web.Request) -> web.Response:
    try:
        camera_id = int(request.match_info["camera_id"])
    except ValueError:
        return web.json_response({"error": "ID kamera tidak valid"}, status=400)

    try:
        payload = await request.json()
    except Exception:
        payload = {}

    db = request.app[KEY_DB]
    cameras = db.list_cameras()
    target = next((c for c in cameras if c["id"] == camera_id), None)
    if target is None:
        return web.json_response({"error": "Kamera tidak ditemukan"}, status=404)

    next_show = bool(payload.get("show_in_grid", not target["show_in_grid"]))
    if not next_show:
        remaining = [c for c in cameras if c["id"] != camera_id and c["show_in_grid"]]
        if not remaining:
            return web.json_response(
                {"error": "Minimal 1 kamera harus ditampilkan di layar."},
                status=400,
            )

    updated = db.set_camera_grid_visibility(camera_id, next_show)
    await _sync_camera_streams(request.app)
    await _broadcast_ws(request.app, {"type": "cameras_updated"})
    return web.json_response({"ok": True, "camera": updated})


async def handle_get_events(request: web.Request) -> web.Response:
    return web.json_response({"events": request.app[KEY_EVENTS].list_events(limit=50)})


async def handle_delete_events(request: web.Request) -> web.Response:
    request.app[KEY_EVENTS].clear()
    await _broadcast_ws(request.app, {"type": "events_cleared"})
    return web.json_response({"ok": True})


async def handle_post_event(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    raw_cam_id = payload.get("camera_id")
    camera_id: int | None = None
    if raw_cam_id is not None:
        try:
            camera_id = int(raw_cam_id)
        except (TypeError, ValueError):
            camera_id = None

    stream = (
        request.app[KEY_STREAMS].get(camera_id)
        if camera_id is not None
        else request.app[KEY_STREAM]
    ) or request.app[KEY_STREAM]

    raw_boxes = payload.get("boxes", [])
    if not isinstance(raw_boxes, list) or not raw_boxes:
        return web.json_response({"error": "boxes list required"}, status=400)

    boxes = []
    for item in raw_boxes:
        if (
            isinstance(item, dict)
            and isinstance(item.get("box"), list)
            and len(item["box"]) == 4
        ):
            boxes.append(
                {
                    "label": "person",
                    "score": float(item.get("score", 0.5)),
                    "box": [float(v) for v in item["box"]],
                }
            )
    if not boxes:
        return web.json_response({"error": "No valid boxes"}, status=400)

    frame_jpeg = stream.latest_frame
    frame_b64 = payload.get("frame_b64")
    if isinstance(frame_b64, str) and frame_b64:
        try:
            if "," in frame_b64:
                frame_b64 = frame_b64.split(",", 1)[1]
            decoded = base64.b64decode(frame_b64, validate=True)
            if decoded.startswith(b"\xff\xd8"):
                frame_jpeg = decoded
        except Exception:
            pass

    if frame_jpeg is None:
        return web.json_response({"error": "No video frame available"}, status=503)

    event = await _trigger_intrusion(
        request.app,
        frame_jpeg,
        boxes,
        source="browser",
        camera_id=camera_id,
    )
    return web.json_response({"recorded": event is not None, "event": event})


async def handle_websocket(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    request.app[KEY_WS_CLIENTS].add(ws)

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and msg.data == "ping":
                await ws.send_str("pong")
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        request.app[KEY_WS_CLIENTS].discard(ws)

    return ws


# ----------------------------------------------------------------------
# Admin API Handlers
# ----------------------------------------------------------------------
async def handle_admin_get_settings(request: web.Request) -> web.Response:
    return web.json_response(
        _serialize_admin_settings(
            request.app[KEY_STATE].settings,
            request.app[KEY_DB],
            request.app[KEY_RUNTIME_CFG],
        )
    )


async def handle_admin_post_settings(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body JSON tidak valid"}, status=400)

    cur = request.app[KEY_STATE].settings
    db = request.app[KEY_DB]

    try:
        nvr_ip = str(payload.get("nvr_ip", cur.nvr_ip)).strip()
        if not nvr_ip:
            return web.json_response({"error": "IP NVR tidak boleh kosong"}, status=400)
        nvr_rtsp_port = max(1, min(65535, int(payload.get("nvr_rtsp_port", cur.nvr_rtsp_port))))
        nvr_channel = max(1, min(64, int(payload.get("nvr_channel", cur.nvr_channel))))
        nvr_subtype = 0 if int(payload.get("nvr_subtype", cur.nvr_subtype)) == 0 else 1
        nvr_user = str(payload.get("nvr_user", cur.nvr_user)).strip()
        demo_mode = bool(payload.get("demo_mode", cur.demo_mode))
        ai_mode = str(payload.get("ai_mode", cur.ai_mode)).strip().lower()
        if ai_mode not in {"browser", "server"}:
            ai_mode = cur.ai_mode
    except (ValueError, TypeError):
        return web.json_response({"error": "Format angka port/channel/subtype tidak valid"}, status=400)

    if payload.get("clear_nvr_pass"):
        nvr_pass = ""
    elif "nvr_pass" in payload and str(payload["nvr_pass"]) != "":
        nvr_pass = str(payload["nvr_pass"])
    else:
        nvr_pass = cur.nvr_pass

    if payload.get("clear_telegram_token"):
        telegram_bot_token = ""
    elif "telegram_bot_token" in payload and str(payload["telegram_bot_token"]).strip() != "":
        telegram_bot_token = str(payload["telegram_bot_token"]).strip()
    else:
        telegram_bot_token = cur.telegram_bot_token

    telegram_chat_id = str(payload.get("telegram_chat_id", cur.telegram_chat_id)).strip()

    new_cfg = Settings(
        nvr_ip=nvr_ip,
        nvr_rtsp_port=nvr_rtsp_port,
        nvr_channel=nvr_channel,
        nvr_subtype=nvr_subtype,
        nvr_user=nvr_user,
        nvr_pass=nvr_pass,
        demo_mode=demo_mode,
        host=cur.host,
        port=cur.port,
        ai_mode=ai_mode,
        telegram_bot_token=telegram_bot_token,
        telegram_chat_id=telegram_chat_id,
        admin_username=cur.admin_username,
        admin_password=cur.admin_password,
    )

    await _apply_new_settings(request.app, new_cfg)

    rc_patch = {
        key: payload[key]
        for key in (
            "telegram_schedule_enabled",
            "telegram_start_time",
            "telegram_end_time",
            "pwa_schedule_enabled",
            "app_timezone",
            "clock_offset_seconds",
        )
        if key in payload
    }
    if rc_patch:
        updated_rc = request.app[KEY_RUNTIME_CFG].update(rc_patch)
        await _broadcast_ws(request.app, {"type": "config", "config": updated_rc})

    return web.json_response(
        {
            "ok": True,
            "settings": _serialize_admin_settings(new_cfg, db, request.app[KEY_RUNTIME_CFG]),
        }
    )


async def handle_admin_list_cameras(request: web.Request) -> web.Response:
    return web.json_response({"cameras": request.app[KEY_DB].list_cameras()})


async def handle_admin_save_camera(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body JSON tidak valid"}, status=400)

    db = request.app[KEY_DB]
    cam_id = payload.get("id")
    try:
        camera_id = int(cam_id) if cam_id is not None else None
        saved = db.save_camera(payload, camera_id=camera_id)
    except KeyError:
        return web.json_response({"error": "Kamera tidak ditemukan"}, status=404)
    except (ValueError, TypeError):
        return web.json_response({"error": "Data kamera tidak valid"}, status=400)

    if payload.get("activate") or saved["is_active"]:
        activated = db.activate_camera(saved["id"])
        if activated:
            cur = request.app[KEY_STATE].settings
            new_cfg = Settings(
                nvr_ip=activated["nvr_ip"],
                nvr_rtsp_port=activated["nvr_rtsp_port"],
                nvr_channel=activated["nvr_channel"],
                nvr_subtype=activated["nvr_subtype"],
                nvr_user=activated["nvr_user"],
                nvr_pass=activated.get("nvr_pass", ""),
                demo_mode=activated["demo_mode"],
                host=cur.host,
                port=cur.port,
                ai_mode=cur.ai_mode,
                telegram_bot_token=cur.telegram_bot_token,
                telegram_chat_id=cur.telegram_chat_id,
                admin_username=cur.admin_username,
                admin_password=cur.admin_password,
            )
            await _apply_new_settings(request.app, new_cfg, active_camera_id=activated["id"])
            saved["is_active"] = True
    else:
        await _sync_camera_streams(request.app)

    await _broadcast_ws(request.app, {"type": "cameras_updated"})
    return web.json_response({"ok": True, "camera": saved})


async def handle_admin_activate_camera(request: web.Request) -> web.Response:
    try:
        camera_id = int(request.match_info["camera_id"])
    except ValueError:
        return web.json_response({"error": "ID kamera tidak valid"}, status=400)

    db = request.app[KEY_DB]
    activated = db.activate_camera(camera_id)
    if activated is None:
        return web.json_response({"error": "Kamera tidak ditemukan"}, status=404)

    cur = request.app[KEY_STATE].settings
    new_cfg = Settings(
        nvr_ip=activated["nvr_ip"],
        nvr_rtsp_port=activated["nvr_rtsp_port"],
        nvr_channel=activated["nvr_channel"],
        nvr_subtype=activated["nvr_subtype"],
        nvr_user=activated["nvr_user"],
        nvr_pass=activated.get("nvr_pass", ""),
        demo_mode=activated["demo_mode"],
        host=cur.host,
        port=cur.port,
        ai_mode=cur.ai_mode,
        telegram_bot_token=cur.telegram_bot_token,
        telegram_chat_id=cur.telegram_chat_id,
        admin_username=cur.admin_username,
        admin_password=cur.admin_password,
    )
    await _apply_new_settings(request.app, new_cfg, active_camera_id=camera_id)
    return web.json_response(
        {
            "ok": True,
            "settings": _serialize_admin_settings(new_cfg, db, request.app[KEY_RUNTIME_CFG]),
        }
    )


async def handle_admin_delete_camera(request: web.Request) -> web.Response:
    try:
        camera_id = int(request.match_info["camera_id"])
    except ValueError:
        return web.json_response({"error": "ID kamera tidak valid"}, status=400)

    if not request.app[KEY_DB].delete_camera(camera_id):
        return web.json_response(
            {"error": "Kamera aktif tidak dapat dihapus atau tidak ditemukan"}, status=400
        )
    await _sync_camera_streams(request.app)
    await _broadcast_ws(request.app, {"type": "cameras_updated"})
    return web.json_response({"ok": True})


async def handle_admin_test_rtsp(request: web.Request) -> web.Response:
    """Test RTSP connectivity and Digest/Basic authentication against an NVR."""
    cur = request.app[KEY_STATE].settings
    db = request.app[KEY_DB]
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "detail": "Body JSON tidak valid."}, status=400)

    cam_record = None
    raw_cam_id = payload.get("camera_id")
    if raw_cam_id not in (None, ""):
        try:
            cam_record = db.get_camera(int(raw_cam_id), include_secret=True)
        except (TypeError, ValueError):
            cam_record = None

    try:
        nvr_ip = str(payload.get("nvr_ip", cur.nvr_ip)).strip()
        if not nvr_ip:
            return web.json_response({"ok": False, "detail": "IP NVR tidak boleh kosong."}, status=400)
        nvr_rtsp_port = max(1, min(65535, int(payload.get("nvr_rtsp_port", cur.nvr_rtsp_port))))
        nvr_channel = max(1, min(64, int(payload.get("nvr_channel", cur.nvr_channel))))
        nvr_subtype = 0 if int(payload.get("nvr_subtype", cur.nvr_subtype)) == 0 else 1
        nvr_user = str(payload.get("nvr_user", cur.nvr_user)).strip()
    except (ValueError, TypeError):
        return web.json_response(
            {"ok": False, "detail": "Format port/channel/subtype tidak valid."},
            status=400,
        )

    if "nvr_pass" in payload and str(payload["nvr_pass"]) != "":
        nvr_pass = str(payload["nvr_pass"])
    elif cam_record is not None:
        nvr_pass = str(cam_record.get("nvr_pass", ""))
    else:
        nvr_pass = cur.nvr_pass

    test_cfg = Settings(
        nvr_ip=nvr_ip,
        nvr_rtsp_port=nvr_rtsp_port,
        nvr_channel=nvr_channel,
        nvr_subtype=nvr_subtype,
        nvr_user=nvr_user,
        nvr_pass=nvr_pass,
    )
    result = await probe_rtsp_endpoint(test_cfg.build_rtsp_url())
    return web.json_response(result, status=200 if result.get("ok") else 400)


async def handle_admin_test_telegram(request: web.Request) -> web.Response:
    cur = request.app[KEY_STATE].settings
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    token = str(payload.get("telegram_bot_token", "")).strip() or cur.telegram_bot_token
    chat_id = str(payload.get("telegram_chat_id", "")).strip() or cur.telegram_chat_id
    caption = (
        f"Uji koneksi bot CCTV Monitor berhasil.\n"
        f"NVR: {cur.nvr_ip} (Channel {cur.nvr_channel})"
    )
    ok, detail = await send_telegram_alert_detailed(token, chat_id, caption)
    status_code = 200 if ok else 400
    return web.json_response({"ok": ok, "detail": detail}, status=status_code)


async def _apply_clock_sync(
    request: web.Request,
    tz_name: str,
    offset_seconds: int,
    detail: str,
    extra: dict[str, Any] | None = None,
) -> web.Response:
    """Persist clock sync settings, broadcast updated config, and return serialized settings."""
    updated_rc = request.app[KEY_RUNTIME_CFG].update(
        {
            "app_timezone": tz_name,
            "clock_offset_seconds": offset_seconds,
        }
    )
    await _broadcast_ws(request.app, {"type": "config", "config": updated_rc})
    body: dict[str, Any] = {
        "ok": True,
        "detail": detail,
        "settings": _serialize_admin_settings(
            request.app[KEY_STATE].settings,
            request.app[KEY_DB],
            request.app[KEY_RUNTIME_CFG],
        ),
    }
    if extra:
        body.update(extra)
    return web.json_response(body)


async def handle_admin_clock_sync_manual(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "detail": "Body JSON tidak valid."}, status=400)

    rc = request.app[KEY_RUNTIME_CFG].get()
    tz_name = normalize_timezone(
        payload.get("app_timezone", rc.get("app_timezone", DEFAULT_TIMEZONE)),
        DEFAULT_TIMEZONE,
    )
    cctv_raw = str(payload.get("cctv_time", "")).strip()
    tz_now = get_app_tz_now(tz_name)
    cctv_dt = parse_cctv_datetime(cctv_raw, app_timezone=tz_name, reference_now=tz_now)
    if cctv_dt is None:
        return web.json_response(
            {
                "ok": False,
                "detail": "Format jam CCTV tidak valid. Gunakan format tanggal/jam atau HH:MM:SS.",
            },
            status=400,
        )

    offset_sec = clamp_clock_offset((cctv_dt - tz_now).total_seconds())
    return await _apply_clock_sync(
        request,
        tz_name=tz_name,
        offset_seconds=offset_sec,
        detail=(
            f"Jam aplikasi disinkronkan ke CCTV ({cctv_dt.strftime('%d %b %Y %H:%M:%S')}, "
            f"selisih {offset_sec:+d} detik)."
        ),
    )


async def handle_admin_clock_sync_browser(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "detail": "Body JSON tidak valid."}, status=400)

    rc = request.app[KEY_RUNTIME_CFG].get()
    raw_tz = payload.get("browser_timezone") or payload.get("app_timezone") or rc.get(
        "app_timezone", DEFAULT_TIMEZONE
    )
    tz_name = normalize_timezone(raw_tz, rc.get("app_timezone", DEFAULT_TIMEZONE))

    try:
        browser_epoch_ms = float(payload["browser_epoch_ms"])
    except (KeyError, TypeError, ValueError):
        return web.json_response(
            {"ok": False, "detail": "Timestamp browser tidak valid."}, status=400
        )

    server_utc_ts = datetime.now(timezone.utc).timestamp()
    offset_sec = clamp_clock_offset((browser_epoch_ms / 1000.0) - server_utc_ts)
    return await _apply_clock_sync(
        request,
        tz_name=tz_name,
        offset_seconds=offset_sec,
        detail=f"Jam aplikasi disamakan dengan browser ({tz_name}, selisih {offset_sec:+d} detik).",
    )


async def handle_admin_clock_sync_nvr(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    cur = request.app[KEY_STATE].settings
    if cur.demo_mode:
        return web.json_response(
            {
                "ok": False,
                "detail": "Mode Simulasi aktif. Matikan Mode Simulasi atau gunakan sinkronisasi manual.",
            },
            status=400,
        )

    try:
        http_port = max(1, min(65535, int(payload.get("http_port", 80))))
    except (TypeError, ValueError):
        http_port = 80

    rc = request.app[KEY_RUNTIME_CFG].get()
    tz_name = normalize_timezone(
        payload.get("app_timezone", rc.get("app_timezone", DEFAULT_TIMEZONE)),
        DEFAULT_TIMEZONE,
    )

    ok, time_str, detail = await fetch_dahua_nvr_time(
        nvr_ip=cur.nvr_ip,
        username=cur.nvr_user,
        password=cur.nvr_pass,
        http_port=http_port,
    )
    if not ok:
        return web.json_response({"ok": False, "detail": detail}, status=400)

    tz_now = get_app_tz_now(tz_name)
    nvr_dt = parse_cctv_datetime(time_str, app_timezone=tz_name, reference_now=tz_now)
    if nvr_dt is None:
        return web.json_response(
            {"ok": False, "detail": f"Format waktu NVR tidak dapat diparse: {time_str}"},
            status=400,
        )

    offset_sec = clamp_clock_offset((nvr_dt - tz_now).total_seconds())
    return await _apply_clock_sync(
        request,
        tz_name=tz_name,
        offset_seconds=offset_sec,
        detail=f"Berhasil sinkron ke jam NVR Dahua ({time_str}, selisih {offset_sec:+d} detik).",
        extra={"nvr_time": time_str},
    )


async def handle_push_status(request: web.Request) -> web.Response:
    db = request.app[KEY_DB]
    rc = request.app[KEY_RUNTIME_CFG].get()
    keys = get_or_create_vapid_keys(db)
    return web.json_response(
        {
            "webpush_available": WEBPUSH_CRYPTO_AVAILABLE,
            "vapid_public_key": keys[1] if keys else "",
            "subscription_count": db.count_push_subscriptions(),
            "pwa_enabled": bool(rc.get("pwa_enabled", True)),
        }
    )


async def handle_push_subscribe(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body JSON tidak valid"}, status=400)

    endpoint = str(payload.get("endpoint", "")).strip()
    keys = payload.get("keys") if isinstance(payload, dict) else None
    p256dh = str(keys.get("p256dh", "")).strip() if isinstance(keys, dict) else ""
    auth = str(keys.get("auth", "")).strip() if isinstance(keys, dict) else ""
    if not endpoint or not p256dh or not auth:
        return web.json_response({"error": "Data PushSubscription tidak lengkap"}, status=400)

    db = request.app[KEY_DB]
    user = request[REQ_USER]
    user_agent = request.headers.get("User-Agent", "")
    db.upsert_push_subscription(
        endpoint=endpoint,
        p256dh=p256dh,
        auth=auth,
        user_id=user["id"],
        user_agent=user_agent,
    )
    return web.json_response(
        {"ok": True, "subscription_count": db.count_push_subscriptions()}
    )


async def handle_push_unsubscribe(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    endpoint = str(payload.get("endpoint", "")).strip() if isinstance(payload, dict) else ""
    db = request.app[KEY_DB]
    if endpoint:
        db.delete_push_subscription(endpoint)
    return web.json_response(
        {"ok": True, "subscription_count": db.count_push_subscriptions()}
    )


async def handle_push_test(request: web.Request) -> web.Response:
    cur = request.app[KEY_STATE].settings
    db = request.app[KEY_DB]
    payload = {
        "title": f"Uji Notifikasi PWA · CH {cur.nvr_channel}",
        "body": f"Koneksi notifikasi PWA berhasil untuk NVR {cur.nvr_ip} (Channel {cur.nvr_channel}).",
        "tag": "cctv-pwa-test",
        "icon": "/static/icons/icon-192.png",
        "badge": "/static/icons/icon-192.png",
        "url": "/",
        "requireInteraction": False,
    }
    result = await send_webpush_to_all(db, payload)
    status_code = 200 if result["ok"] else 400
    return web.json_response(result, status=status_code)


async def handle_admin_change_password(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body JSON tidak valid"}, status=400)

    current_pw = str(payload.get("current_password", ""))
    new_pw = str(payload.get("new_password", ""))
    if len(new_pw) < 6:
        return web.json_response({"error": "Password baru minimal 6 karakter"}, status=400)

    user = request[REQ_USER]
    ok = await asyncio.to_thread(
        request.app[KEY_DB].update_user_password, user["id"], current_pw, new_pw
    )
    if not ok:
        return web.json_response({"error": "Password lama tidak sesuai"}, status=400)

    return web.json_response({"ok": True})


def _maybe_reexec_into_venv(settings: Settings) -> None:
    """Re-exec into project .venv Python when AI_MODE=server needs ultralytics."""
    if settings.ai_mode != "server" or os.environ.get("CCTV_VENV_REEXEC") == "1":
        return
    if importlib.util.find_spec("ultralytics") is not None:
        return
    venv_dir = BASE_DIR / ".venv"
    venv_python = venv_dir / "bin" / "python"
    if not venv_python.exists():
        return
    if Path(sys.prefix).resolve() == venv_dir.resolve():
        return
    logger.info("AI_MODE=server aktif; beralih otomatis ke virtualenv %s", venv_python)
    os.environ["CCTV_VENV_REEXEC"] = "1"
    os.execv(str(venv_python), [str(venv_python), *sys.argv])


def main() -> None:
    settings = Settings.from_env(BASE_DIR / ".env")
    _maybe_reexec_into_venv(settings)
    app = create_app(settings=settings)
    active_cfg = app[KEY_STATE].settings
    logger.info(
        "Starting CCTV Monitor for Dahua NVR %s Channel %s (demo=%s, ai=%s) on http://%s:%s",
        active_cfg.nvr_ip,
        active_cfg.nvr_channel,
        active_cfg.demo_mode,
        active_cfg.ai_mode,
        active_cfg.host,
        active_cfg.port,
    )
    web.run_app(app, host=active_cfg.host, port=active_cfg.port, print=None)


if __name__ == "__main__":
    main()

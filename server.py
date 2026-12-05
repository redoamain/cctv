"""Web server for Dahua NVR CCTV monitoring, human intrusion detection, auth, and admin."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from config import (
    BASE_DIR,
    CONFIG_FILE,
    DB_FILE,
    DEFAULT_RUNTIME_CONFIG,
    EVENTS_FILE,
    RuntimeConfigStore,
    Settings,
    is_within_time_window,
)
from db import Database
from detector import ServerPersonDetector
from event_store import EventStore
from geometry import filter_intruding_boxes
from push_notifier import WEBPUSH_CRYPTO_AVAILABLE, get_or_create_vapid_keys, send_webpush_to_all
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
KEY_DETECTOR = web.AppKey("detector", ServerPersonDetector)
KEY_WS_CLIENTS = web.AppKey("ws_clients", set)
KEY_AI_TASK = web.AppKey("ai_task", asyncio.Task)
REQ_USER = web.RequestKey("user", dict)


def _mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def _serialize_admin_settings(
    cfg: Settings,
    db: Database,
    runtime_cfg: RuntimeConfigStore | None = None,
) -> dict[str, Any]:
    raw_db = db.load_settings_dict()
    active_cam_id = raw_db.get("active_camera_id", "")
    rc = runtime_cfg.get() if runtime_cfg is not None else DEFAULT_RUNTIME_CONFIG
    schedule_enabled = bool(rc.get("telegram_schedule_enabled", True))
    start_time = str(rc.get("telegram_start_time", "16:05"))
    end_time = str(rc.get("telegram_end_time", "06:00"))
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
        "telegram_schedule_enabled": schedule_enabled,
        "telegram_start_time": start_time,
        "telegram_end_time": end_time,
        "telegram_in_schedule": (
            is_within_time_window(start_time, end_time) if schedule_enabled else True
        ),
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

    runtime_cfg = config_store or RuntimeConfigStore(db=database)
    events = event_store or EventStore(db=database)
    stream = StreamManager(rtsp_url=cfg.build_rtsp_url(), demo_mode=cfg.demo_mode)
    detector = ServerPersonDetector()

    if cfg.ai_mode == "server":
        detector.initialize()

    app = web.Application(client_max_size=2 * 1024 * 1024, middlewares=[auth_middleware])
    app[KEY_DB] = database
    app[KEY_STATE] = AppState(settings=cfg)
    app[KEY_RUNTIME_CFG] = runtime_cfg
    app[KEY_EVENTS] = events
    app[KEY_STREAM] = stream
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
    app.router.add_post("/api/admin/telegram/test", handle_admin_test_telegram)
    app.router.add_post("/api/admin/password", handle_admin_change_password)

    app.router.add_static("/static", STATIC_DIR, show_index=False)
    events.snapshot_dir.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/snapshots", events.snapshot_dir, show_index=False)

    return app


async def _on_startup(app: web.Application) -> None:
    stream = app[KEY_STREAM]
    stream.start()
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

    await app[KEY_STREAM].stop()

    for ws in list(app[KEY_WS_CLIENTS]):
        await ws.close()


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
    db.save_settings_dict(updates)
    app[KEY_STATE].settings = new_cfg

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
) -> dict[str, Any] | None:
    cfg = app[KEY_STATE].settings
    runtime_cfg = app[KEY_RUNTIME_CFG]
    events = app[KEY_EVENTS]

    current = runtime_cfg.get()
    intruding = filter_intruding_boxes(
        boxes,
        current["zone_polygon"],
        current["zone_enabled"],
    )
    if not intruding:
        return None

    event, snapshot_path = events.record_intrusion(
        frame_jpeg=frame_jpeg,
        intruding_boxes=intruding,
        channel=cfg.nvr_channel,
        polygon=current["zone_polygon"],
        zone_enabled=current["zone_enabled"],
        cooldown_seconds=current["cooldown_seconds"],
        source=source,
    )
    if event is None:
        return None

    await _broadcast_ws(app, {"type": "intrusion", "event": event, "boxes": intruding})

    db = app[KEY_DB]
    zone_note = "di dalam zona pantau" if current["zone_enabled"] else "di area kamera"

    if current.get("pwa_enabled", True) and db.count_push_subscriptions() > 0:
        push_payload = {
            "title": f"PERINGATAN CCTV (Channel {cfg.nvr_channel})",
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
        schedule_on = bool(current.get("telegram_schedule_enabled", True))
        start_hhmm = str(current.get("telegram_start_time", "16:05"))
        end_hhmm = str(current.get("telegram_end_time", "06:00"))
        if schedule_on and not is_within_time_window(start_hhmm, end_hhmm):
            logger.info(
                "Deteksi di luar jadwal Telegram (%s-%s); notifikasi Telegram dilewati.",
                start_hhmm,
                end_hhmm,
            )
        else:
            caption = (
                f"PERINGATAN CCTV (Channel {cfg.nvr_channel})\n"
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
    """Continuously run server-side person detection when AI_MODE=server."""
    stream = app[KEY_STREAM]
    detector = app[KEY_DETECTOR]
    runtime_cfg = app[KEY_RUNTIME_CFG]
    last_seq = -1
    had_boxes = False

    while True:
        await asyncio.sleep(0.25)
        frame = stream.latest_frame
        if frame is None or stream.frame_seq == last_seq:
            continue
        last_seq = stream.frame_seq
        conf = runtime_cfg.get()["confidence_threshold"]
        boxes = await asyncio.to_thread(detector.detect, frame, conf)
        if boxes:
            had_boxes = True
            await _broadcast_ws(app, {"type": "detections", "boxes": boxes})
            await _trigger_intrusion(app, frame, boxes, source="server")
        elif had_boxes:
            had_boxes = False
            await _broadcast_ws(app, {"type": "detections", "boxes": []})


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

    cameras = [
        {
            "id": c["id"],
            "name": c["name"],
            "nvr_ip": c["nvr_ip"],
            "nvr_channel": c["nvr_channel"],
            "nvr_subtype": c["nvr_subtype"],
            "demo_mode": c["demo_mode"],
            "is_active": c["is_active"],
        }
        for c in db.list_cameras()
    ]

    rc = request.app[KEY_RUNTIME_CFG].get()
    schedule_enabled = bool(rc.get("telegram_schedule_enabled", True))
    start_time = str(rc.get("telegram_start_time", "16:05"))
    end_time = str(rc.get("telegram_end_time", "06:00"))
    in_schedule = is_within_time_window(start_time, end_time) if schedule_enabled else True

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
            "telegram_schedule_enabled": schedule_enabled,
            "telegram_start_time": start_time,
            "telegram_end_time": end_time,
            "telegram_in_schedule": in_schedule,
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
    try:
        patch = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(patch, dict):
        return web.json_response({"error": "JSON object expected"}, status=400)

    updated = runtime_cfg.update(patch)
    await _broadcast_ws(request.app, {"type": "config", "config": updated})
    return web.json_response(updated)


async def handle_latest_frame(request: web.Request) -> web.Response:
    frame = request.app[KEY_STREAM].latest_frame
    if frame is None:
        return web.Response(status=503, text="Stream frame not ready yet")
    return web.Response(
        body=frame,
        content_type="image/jpeg",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


async def handle_mjpeg_stream(request: web.Request) -> web.StreamResponse:
    stream = request.app[KEY_STREAM]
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


async def handle_get_events(request: web.Request) -> web.Response:
    return web.json_response({"events": request.app[KEY_EVENTS].list_events(limit=50)})


async def handle_delete_events(request: web.Request) -> web.Response:
    request.app[KEY_EVENTS].clear()
    await _broadcast_ws(request.app, {"type": "events_cleared"})
    return web.json_response({"ok": True})


async def handle_post_event(request: web.Request) -> web.Response:
    stream = request.app[KEY_STREAM]
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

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

    event = await _trigger_intrusion(request.app, frame_jpeg, boxes, source="browser")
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
        for key in ("telegram_schedule_enabled", "telegram_start_time", "telegram_end_time")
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
    return web.json_response({"ok": True})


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

"""Unit and integration tests for cctv-monitor."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (
    DEFAULT_RUNTIME_CONFIG,
    RuntimeConfigStore,
    Settings,
    is_within_time_window,
)
from db import Database
from event_store import EventStore
from geometry import box_enters_zone, filter_intruding_boxes, point_in_polygon
from server import create_app
from stream_manager import StreamManager, render_demo_frame


class TestConfigAndGeometry(unittest.TestCase):
    def test_rtsp_url_encoding_and_masking(self) -> None:
        cfg = Settings(
            nvr_ip="192.168.9.26",
            nvr_rtsp_port=554,
            nvr_channel=7,
            nvr_subtype=1,
            nvr_user="admin",
            nvr_pass="p@ss#123:!",
        )
        url = cfg.build_rtsp_url()
        self.assertEqual(
            url,
            "rtsp://admin:p%40ss%23123%3A%21@192.168.9.26:554/cam/realmonitor?channel=7&subtype=1",
        )
        masked = cfg.masked_rtsp_url()
        self.assertNotIn("p@ss", masked)
        self.assertIn("admin:***@", masked)

    def test_point_in_polygon_and_box_zone(self) -> None:
        square = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
        self.assertTrue(point_in_polygon(0.5, 0.5, square))
        self.assertFalse(point_in_polygon(0.1, 0.5, square))

        inside_box = [0.4, 0.3, 0.6, 0.7]
        outside_box = [0.02, 0.3, 0.15, 0.7]
        self.assertTrue(box_enters_zone(inside_box, square, zone_enabled=True))
        self.assertFalse(box_enters_zone(outside_box, square, zone_enabled=True))
        self.assertTrue(box_enters_zone(outside_box, square, zone_enabled=False))

    def test_filter_intruding_boxes(self) -> None:
        poly = [[0.3, 0.3], [0.7, 0.3], [0.7, 0.9], [0.3, 0.9]]
        boxes = [
            {"label": "person", "score": 0.9, "box": [0.4, 0.4, 0.55, 0.85]},
            {"label": "person", "score": 0.8, "box": [0.05, 0.4, 0.15, 0.85]},
        ]
        intruding = filter_intruding_boxes(boxes, poly, zone_enabled=True)
        self.assertEqual(len(intruding), 1)
        self.assertTrue(boxes[0]["in_zone"])
        self.assertFalse(boxes[1]["in_zone"])

    def test_telegram_schedule_time_window(self) -> None:
        # Overnight window 16:05 - 06:00
        self.assertFalse(is_within_time_window("16:05", "06:00", datetime(2026, 12, 4, 16, 4)))
        self.assertTrue(is_within_time_window("16:05", "06:00", datetime(2026, 12, 4, 16, 5)))
        self.assertTrue(is_within_time_window("16:05", "06:00", datetime(2026, 12, 4, 23, 59)))
        self.assertTrue(is_within_time_window("16:05", "06:00", datetime(2026, 12, 5, 0, 0)))
        self.assertTrue(is_within_time_window("16:05", "06:00", datetime(2026, 12, 5, 5, 59)))
        self.assertFalse(is_within_time_window("16:05", "06:00", datetime(2026, 12, 5, 6, 0)))
        self.assertFalse(is_within_time_window("16:05", "06:00", datetime(2026, 12, 4, 14, 6)))

        # Same-day window 08:00 - 17:00
        self.assertFalse(is_within_time_window("08:00", "17:00", datetime(2026, 12, 4, 7, 59)))
        self.assertTrue(is_within_time_window("08:00", "17:00", datetime(2026, 12, 4, 12, 0)))
        self.assertFalse(is_within_time_window("08:00", "17:00", datetime(2026, 12, 4, 17, 0)))

    def test_sqlite_legacy_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            legacy_cfg = tmp / "config.json"
            legacy_cfg.write_text(
                json.dumps({"zone_enabled": True, "cooldown_seconds": 25}),
                encoding="utf-8",
            )
            legacy_ev = tmp / "events.json"
            legacy_ev.write_text(
                json.dumps(
                    [
                        {
                            "id": "ev1",
                            "timestamp": "2026-12-04T12:00:00",
                            "display_time": "04 Dec 2026 12:00:00",
                            "channel": 7,
                            "person_count": 1,
                            "max_confidence": 0.85,
                            "zone_enabled": True,
                            "source": "server",
                            "snapshot_url": "/snapshots/ev1.jpg",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            db = Database(tmp / "cctv.db")
            db.seed_initial_data(
                Settings(demo_mode=True),
                DEFAULT_RUNTIME_CONFIG,
                legacy_config_file=legacy_cfg,
                legacy_events_file=legacy_ev,
            )
            rc = db.get_runtime_config(DEFAULT_RUNTIME_CONFIG)
            self.assertTrue(rc["zone_enabled"])
            self.assertEqual(rc["cooldown_seconds"], 25)
            events = db.list_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["id"], "ev1")


class TestServerIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(self.tmpdir.name)
        self.settings = Settings(
            nvr_ip="192.168.9.26",
            nvr_rtsp_port=554,
            nvr_channel=7,
            nvr_subtype=1,
            nvr_user="admin",
            nvr_pass="secret_pass",
            demo_mode=True,
            admin_username="admin",
            admin_password="testpass123",
        )
        self.db = Database(tmp / "cctv.db")
        self.cfg_store = RuntimeConfigStore(db=self.db)
        self.event_store = EventStore(
            snapshot_dir=tmp / "snapshots",
            db=self.db,
        )
        app = create_app(
            settings=self.settings,
            db=self.db,
            config_store=self.cfg_store,
            event_store=self.event_store,
        )
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.tmpdir.cleanup()

    async def _login(self, username: str = "admin", password: str = "testpass123") -> None:
        resp = await self.client.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )
        self.assertEqual(resp.status, 200)

    async def test_auth_protection_and_login_flow(self) -> None:
        # Unauthenticated API returns 401; page redirects to /login
        unauth_api = await self.client.get("/api/status")
        self.assertEqual(unauth_api.status, 401)

        unauth_page = await self.client.get("/", allow_redirects=False)
        self.assertEqual(unauth_page.status, 302)
        self.assertEqual(unauth_page.headers["Location"], "/login")

        login_page = await self.client.get("/login")
        self.assertEqual(login_page.status, 200)
        self.assertIn("Dahua NVR Monitor", await login_page.text())

        bad_login = await self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong"},
        )
        self.assertEqual(bad_login.status, 401)

        await self._login()

        me_resp = await self.client.get("/api/auth/me")
        self.assertEqual(me_resp.status, 200)
        self.assertEqual((await me_resp.json())["user"]["username"], "admin")

        logout_resp = await self.client.post("/api/auth/logout")
        self.assertEqual(logout_resp.status, 200)
        after_logout = await self.client.get("/api/status")
        self.assertEqual(after_logout.status, 401)

    async def test_dashboard_status_frame_and_intrusion_flow(self) -> None:
        await self._login()

        # 1. Index and Admin pages load
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        html = await resp.text()
        self.assertIn("Dahua NVR", html)

        admin_resp = await self.client.get("/admin")
        self.assertEqual(admin_resp.status, 200)
        self.assertIn("Koneksi NVR Aktif", await admin_resp.text())

        # 2. Status returns expected NVR info without leaking password
        st_resp = await self.client.get("/api/status")
        self.assertEqual(st_resp.status, 200)
        status = await st_resp.json()
        self.assertEqual(status["nvr_ip"], "192.168.9.26")
        self.assertEqual(status["channel"], 7)
        self.assertTrue(status["demo_mode"])
        self.assertEqual(status["configured_ai_mode"], "browser")
        self.assertFalse(status["server_ai_available"])
        self.assertNotIn("secret_pass", status["rtsp_masked"])

        # 3. Demo stream produces valid JPEG frame and MJPEG stream
        await asyncio.sleep(0.25)
        frame_resp = await self.client.get("/api/frame.jpg")
        self.assertEqual(frame_resp.status, 200)
        frame_bytes = await frame_resp.read()
        self.assertTrue(frame_bytes.startswith(b"\xff\xd8"))

        stream_resp = await self.client.get("/api/stream")
        self.assertEqual(stream_resp.status, 200)
        self.assertEqual(stream_resp.headers.get("X-Accel-Buffering"), "no")
        chunk = await asyncio.wait_for(stream_resp.content.readany(), timeout=2.0)
        self.assertIn(b"--frame", chunk)
        stream_resp.close()

        # 4. Update ROI zone config (persisted in SQLite)
        cfg_resp = await self.client.post(
            "/api/config",
            json={
                "zone_enabled": True,
                "zone_polygon": [[0.3, 0.2], [0.7, 0.2], [0.7, 0.9], [0.3, 0.9]],
                "cooldown_seconds": 30,
            },
        )
        self.assertEqual(cfg_resp.status, 200)
        cfg_data = await cfg_resp.json()
        self.assertTrue(cfg_data["zone_enabled"])

        # 5. Person outside ROI does NOT trigger event
        out_resp = await self.client.post(
            "/api/events",
            json={"boxes": [{"box": [0.02, 0.3, 0.12, 0.8], "score": 0.88}]},
        )
        self.assertEqual(out_resp.status, 200)
        self.assertFalse((await out_resp.json())["recorded"])

        # 6. Person inside ROI triggers event + snapshot + cooldown
        in_resp = await self.client.post(
            "/api/events",
            json={"boxes": [{"box": [0.42, 0.35, 0.58, 0.85], "score": 0.92}]},
        )
        self.assertEqual(in_resp.status, 200)
        in_data = await in_resp.json()
        self.assertTrue(in_data["recorded"])
        snap_url = in_data["event"]["snapshot_url"]

        snap_resp = await self.client.get(snap_url)
        self.assertEqual(snap_resp.status, 200)
        self.assertTrue((await snap_resp.read()).startswith(b"\xff\xd8"))

        # Second immediate trigger respects cooldown
        cd_resp = await self.client.post(
            "/api/events",
            json={"boxes": [{"box": [0.42, 0.35, 0.58, 0.85], "score": 0.92}]},
        )
        self.assertFalse((await cd_resp.json())["recorded"])

        # 7. Clear events removes history & snapshot
        del_resp = await self.client.delete("/api/events")
        self.assertEqual(del_resp.status, 200)
        list_resp = await self.client.get("/api/events")
        self.assertEqual((await list_resp.json())["events"], [])

    async def test_admin_can_switch_ip_channel_presets_and_password(self) -> None:
        await self._login()

        # Direct update of active NVR IP & channel
        upd_resp = await self.client.post(
            "/api/admin/settings",
            json={
                "nvr_ip": "192.168.10.50",
                "nvr_rtsp_port": 554,
                "nvr_channel": 3,
                "nvr_subtype": 0,
                "demo_mode": True,
                "telegram_chat_id": "-1001234567890",
            },
        )
        self.assertEqual(upd_resp.status, 200)
        upd_data = await upd_resp.json()
        self.assertEqual(upd_data["settings"]["nvr_ip"], "192.168.10.50")
        self.assertEqual(upd_data["settings"]["nvr_channel"], 3)

        st_resp = await self.client.get("/api/status")
        st = await st_resp.json()
        self.assertEqual(st["nvr_ip"], "192.168.10.50")
        self.assertEqual(st["channel"], 3)
        self.assertEqual(st["subtype"], 0)

        # Save a new camera preset and activate it
        cam_resp = await self.client.post(
            "/api/admin/cameras",
            json={
                "name": "Gudang Belakang",
                "nvr_ip": "192.168.10.99",
                "nvr_rtsp_port": 554,
                "nvr_channel": 12,
                "nvr_subtype": 1,
                "nvr_user": "admin",
                "nvr_pass": "pass123",
                "demo_mode": True,
            },
        )
        self.assertEqual(cam_resp.status, 200)
        cam_id = (await cam_resp.json())["camera"]["id"]

        act_resp = await self.client.post(f"/api/admin/cameras/{cam_id}/activate")
        self.assertEqual(act_resp.status, 200)
        st2 = await (await self.client.get("/api/status")).json()
        self.assertEqual(st2["nvr_ip"], "192.168.10.99")
        self.assertEqual(st2["channel"], 12)

        # Change admin password and re-login with new password
        pw_resp = await self.client.post(
            "/api/admin/password",
            json={"current_password": "testpass123", "new_password": "newpass456"},
        )
        self.assertEqual(pw_resp.status, 200)
        await self.client.post("/api/auth/logout")
        await self._login("admin", "newpass456")

    async def test_telegram_schedule_gates_detection_notifications(self) -> None:
        await self._login()
        await asyncio.sleep(0.25)

        # Configure Telegram bot & schedule 16:05 - 06:00
        resp = await self.client.post(
            "/api/admin/settings",
            json={
                "telegram_bot_token": "123456:TESTTOKEN",
                "telegram_chat_id": "-1001234567890",
                "telegram_schedule_enabled": True,
                "telegram_start_time": "16:05",
                "telegram_end_time": "06:00",
            },
        )
        self.assertEqual(resp.status, 200)
        sdata = (await resp.json())["settings"]
        self.assertEqual(sdata["telegram_start_time"], "16:05")
        self.assertEqual(sdata["telegram_end_time"], "06:00")
        self.assertTrue(sdata["telegram_schedule_enabled"])

        # Outside window -> event recorded, Telegram NOT called
        with patch("server.is_within_time_window", return_value=False), patch(
            "server.send_telegram_alert", new_callable=AsyncMock
        ) as mock_tg:
            ev_resp = await self.client.post(
                "/api/events",
                json={"boxes": [{"box": [0.42, 0.35, 0.58, 0.85], "score": 0.91}]},
            )
            self.assertTrue((await ev_resp.json())["recorded"])
            await asyncio.sleep(0.05)
            mock_tg.assert_not_called()

        # Reset cooldown by setting cooldown_seconds=1 and waiting, then test inside window
        await self.client.post("/api/config", json={"cooldown_seconds": 1})
        await asyncio.sleep(1.05)
        with patch("server.is_within_time_window", return_value=True), patch(
            "server.send_telegram_alert", new_callable=AsyncMock
        ) as mock_tg:
            ev_resp2 = await self.client.post(
                "/api/events",
                json={"boxes": [{"box": [0.42, 0.35, 0.58, 0.85], "score": 0.92}]},
            )
            self.assertTrue((await ev_resp2.json())["recorded"])
            await asyncio.sleep(0.05)
            mock_tg.assert_called_once()

    async def test_status_reports_server_ai_fallback_when_unavailable(self) -> None:
        tmp = Path(self.tmpdir.name) / "fallback"
        settings = Settings(
            demo_mode=True,
            ai_mode="server",
            admin_username="admin",
            admin_password="testpass123",
        )
        db = Database(tmp / "cctv.db")
        with patch("server.ServerPersonDetector.initialize", return_value=False):
            app = create_app(
                settings=settings,
                db=db,
                config_store=RuntimeConfigStore(db=db),
                event_store=EventStore(snapshot_dir=tmp / "snapshots", db=db),
            )
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                await client.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "testpass123"},
                )
                resp = await client.get("/api/status")
                self.assertEqual(resp.status, 200)
                st = await resp.json()
                self.assertEqual(st["configured_ai_mode"], "server")
                self.assertEqual(st["ai_mode"], "browser")
                self.assertFalse(st["server_ai_available"])
            finally:
                await client.close()


class TestDemoRenderer(unittest.TestCase):
    def test_render_demo_frame_returns_jpeg(self) -> None:
        data = render_demo_frame(1.2)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertTrue(data.endswith(b"\xff\xd9"))


class TestStreamManager(unittest.IsolatedAsyncioTestCase):
    async def test_missing_ffmpeg_raises_clear_error(self) -> None:
        mgr = StreamManager(rtsp_url="rtsp://127.0.0.1:554/test", demo_mode=False)
        with patch("stream_manager.shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
                await mgr._read_rtsp_once()


if __name__ == "__main__":
    unittest.main()

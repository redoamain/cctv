"""Video stream manager for Dahua NVR RTSP (via ffmpeg) and Demo Simulation mode."""

from __future__ import annotations

import asyncio
import io
import logging
import math
import shutil
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import AsyncIterator, Callable

from PIL import Image, ImageDraw

from rtsp_client import RtspAuthProxy, probe_rtsp_endpoint, redact_rtsp_credentials

logger = logging.getLogger(__name__)

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"


@dataclass
class StreamStatus:
    state: str = "starting"  # starting | connected | reconnecting | demo | error
    fps: float = 0.0
    width: int = 640
    height: int = 360
    last_error: str = ""
    frames_received: int = 0


class StreamManager:
    """Continuously ingests frames from an RTSP stream or generates a demo scene."""

    def __init__(
        self,
        rtsp_url: str,
        demo_mode: bool = False,
        target_fps: int = 8,
        output_width: int = 640,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.rtsp_url = rtsp_url
        self.demo_mode = demo_mode
        self.target_fps = target_fps
        self.output_width = output_width
        self._now_fn = now_fn

        self.status = StreamStatus(state="demo" if demo_mode else "starting")
        self._latest_frame: bytes | None = None
        self._frame_seq: int = 0
        self._frame_event = asyncio.Event()
        self._frame_times: deque[float] = deque(maxlen=20)
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._use_auth_proxy: bool = False

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run_loop(), name="stream-manager")

    async def stop(self) -> None:
        self._stop_event.set()
        self._frame_event.set()
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                self._process.kill()
        self._process = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def reconfigure(self, rtsp_url: str, demo_mode: bool) -> None:
        """Stop the active stream and restart immediately with updated NVR settings."""
        await self.stop()
        self._stop_event.clear()
        self._frame_event.clear()
        self._latest_frame = None
        self._frame_times.clear()
        self._use_auth_proxy = False
        self.rtsp_url = rtsp_url
        self.demo_mode = demo_mode
        self.status = StreamStatus(state="demo" if demo_mode else "starting")
        self.start()

    @property
    def latest_frame(self) -> bytes | None:
        return self._latest_frame

    @property
    def frame_seq(self) -> int:
        return self._frame_seq

    def _publish_frame(self, jpeg_bytes: bytes) -> None:
        now = time.monotonic()
        self._latest_frame = jpeg_bytes
        self._frame_seq += 1
        self.status.frames_received += 1
        self._frame_times.append(now)
        if len(self._frame_times) >= 2:
            span = self._frame_times[-1] - self._frame_times[0]
            if span > 0:
                self.status.fps = round((len(self._frame_times) - 1) / span, 1)
        self._frame_event.set()
        self._frame_event.clear()

    async def iter_frames(self) -> AsyncIterator[bytes]:
        """Yield JPEG frames as they arrive for MJPEG streaming."""
        last_seq = -1
        while not self._stop_event.is_set():
            if self._latest_frame is not None and self._frame_seq != last_seq:
                last_seq = self._frame_seq
                yield self._latest_frame
            try:
                await asyncio.wait_for(self._frame_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue

    async def _run_loop(self) -> None:
        if self.demo_mode:
            await self._run_demo_loop()
            return

        while not self._stop_event.is_set():
            retry_delay = 3.0
            try:
                if self._use_auth_proxy:
                    proxy = RtspAuthProxy(self.rtsp_url)
                    await proxy.start()
                    try:
                        await self._read_rtsp_once(rtsp_input_url=proxy.local_rtsp_url)
                    finally:
                        await proxy.stop()
                else:
                    await self._read_rtsp_once()
                    if (
                        not self._stop_event.is_set()
                        and self.status.state == "error"
                        and "401 Unauthorized" in self.status.last_error
                    ):
                        probe = await probe_rtsp_endpoint(self.rtsp_url)
                        if probe.get("auth_ok"):
                            logger.info(
                                "FFmpeg 401 pada RTSP; beralih otomatis ke RTSP Auth Proxy (%s).",
                                probe.get("auth_scheme", "auth"),
                            )
                            self._use_auth_proxy = True
                            continue
                        if probe.get("detail"):
                            self.status.last_error = probe["detail"]
                        # Back off on 401 so NVR illegal-login lockout is not triggered.
                        retry_delay = 15.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.status.state = "error"
                self.status.last_error = redact_rtsp_credentials(str(exc))
                logger.warning("Stream error: %s", self.status.last_error)

            if not self._stop_event.is_set():
                self.status.state = "reconnecting"
                await asyncio.sleep(retry_delay)

    async def _read_rtsp_once(self, rtsp_input_url: str | None = None) -> None:
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg belum terpasang di server (install: apt install -y ffmpeg)")

        target_url = rtsp_input_url or self.rtsp_url
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-timeout",
            "10000000",
            "-fflags",
            "nobuffer",
            "-flags",
            "low_delay",
            "-i",
            target_url,
            "-vf",
            f"fps={self.target_fps},scale={self.output_width}:-2",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "6",
            "-",
        ]

        self._process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert self._process.stdout is not None
        assert self._process.stderr is not None

        stderr_tail = bytearray()

        async def _drain_stderr() -> None:
            assert self._process is not None and self._process.stderr is not None
            while True:
                data = await self._process.stderr.read(4096)
                if not data:
                    break
                stderr_tail.extend(data)
                if len(stderr_tail) > 4096:
                    del stderr_tail[: len(stderr_tail) - 4096]

        stderr_task = asyncio.create_task(_drain_stderr(), name="ffmpeg-stderr-drain")

        buffer = bytearray()
        try:
            while not self._stop_event.is_set():
                chunk = await self._process.stdout.read(32768)
                if not chunk:
                    break
                buffer.extend(chunk)

                while True:
                    start = buffer.find(JPEG_SOI)
                    if start == -1:
                        buffer.clear()
                        break
                    end = buffer.find(JPEG_EOI, start + 2)
                    if end == -1:
                        if start > 0:
                            del buffer[:start]
                        break
                    frame = bytes(buffer[start : end + 2])
                    del buffer[: end + 2]
                    self.status.state = "connected"
                    self.status.last_error = ""
                    self._publish_frame(frame)
        finally:
            await stderr_task
            rc = await self._process.wait()
            self._process = None

        if not self._stop_event.is_set():
            err_msg = bytes(stderr_tail).decode("utf-8", errors="replace").strip()
            clean_err = redact_rtsp_credentials(err_msg) if err_msg else f"ffmpeg exited with code {rc}"
            self.status.state = "error"
            self.status.last_error = clean_err
            logger.warning("FFmpeg stopped (rc=%s): %s", rc, self.status.last_error)

    async def _run_demo_loop(self) -> None:
        """Render a synthetic CCTV hallway with a walking person silhouette for offline testing."""
        self.status.state = "demo"
        interval = 1.0 / max(1, self.target_fps)
        t = 0.0
        while not self._stop_event.is_set():
            ts_str = self._now_fn().strftime("%Y-%m-%d %H:%M:%S") if self._now_fn else None
            frame = render_demo_frame(t, self.status.width, self.status.height, ts_str=ts_str)
            self._publish_frame(frame)
            t += interval
            await asyncio.sleep(interval)


def render_demo_frame(
    t: float,
    width: int = 640,
    height: int = 360,
    ts_str: str | None = None,
) -> bytes:
    """Draw a clean simulated CCTV frame with a moving figure."""
    img = Image.new("RGB", (width, height), (20, 24, 32))
    draw = ImageDraw.Draw(img)

    # Floor & doorway perspective lines
    draw.rectangle([0, 220, width, height], fill=(34, 40, 50))
    draw.rectangle([240, 60, 400, 230], outline=(85, 100, 125), fill=(42, 48, 60), width=2)
    draw.text((262, 70), "PINTU MASUK", fill=(160, 175, 195))

    # Moving human-like figure walking horizontally across the doorway
    cycle = (math.sin(t * 0.7) + 1.0) / 2.0
    cx = int(110 + cycle * (width - 220))
    bob = int(abs(math.sin(t * 4.5)) * 4)
    head_y = 140 - bob

    # Head, torso, legs
    draw.ellipse([cx - 14, head_y, cx + 14, head_y + 28], fill=(215, 195, 175))
    draw.rounded_rectangle([cx - 20, head_y + 30, cx + 20, head_y + 98], radius=6, fill=(70, 130, 190))
    swing = int(math.sin(t * 4.5) * 10)
    draw.line([cx - 8, head_y + 98, cx - 8 - swing, head_y + 148], fill=(45, 55, 75), width=9)
    draw.line([cx + 8, head_y + 98, cx + 8 + swing, head_y + 148], fill=(45, 55, 75), width=9)

    # CCTV OSD overlay
    osd_ts = ts_str or time.strftime("%Y-%m-%d %H:%M:%S")
    draw.rectangle([10, 10, 320, 34], fill=(0, 0, 0))
    draw.text((16, 15), f"CAM 07 (DEMO MODE)  {osd_ts}", fill=(230, 240, 250))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()

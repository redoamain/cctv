"""Intrusion event persistence, snapshot annotation, and cooldown enforcement."""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw

from config import EVENTS_FILE, SNAPSHOT_DIR, get_app_now

if TYPE_CHECKING:
    from db import Database


class EventStore:
    """Stores intrusion events with annotated JPEG snapshots and enforces cooldown."""

    def __init__(
        self,
        events_file: Path = EVENTS_FILE,
        snapshot_dir: Path = SNAPSHOT_DIR,
        max_events: int = 200,
        db: "Database | None" = None,
    ) -> None:
        self.events_file = events_file
        self.snapshot_dir = snapshot_dir
        self.max_events = max_events
        self.db = db
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        if self.db is None:
            self.events_file.parent.mkdir(parents=True, exist_ok=True)
            self._events: list[dict[str, Any]] = self._load_events()
        else:
            self._events = []
        self._last_trigger_by_key: dict[str, float] = {}

    def _load_events(self) -> list[dict[str, Any]]:
        if not self.events_file.exists():
            return []
        try:
            data = json.loads(self.events_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_events(self) -> None:
        self.events_file.write_text(
            json.dumps(self._events[: self.max_events], indent=2),
            encoding="utf-8",
        )

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.db is not None:
            return self.db.list_events(limit=limit)
        return self._events[:limit]

    def can_trigger(self, cooldown_seconds: int, trigger_key: str = "default") -> bool:
        return (time.monotonic() - self._last_trigger_by_key.get(trigger_key, 0.0)) >= cooldown_seconds

    def clear(self) -> None:
        if self.db is not None:
            self.db.clear_events()
        else:
            self._events.clear()
            self._save_events()
        for jpg in self.snapshot_dir.glob("*.jpg"):
            jpg.unlink(missing_ok=True)

    def record_intrusion(
        self,
        frame_jpeg: bytes,
        intruding_boxes: list[dict[str, Any]],
        channel: int,
        polygon: list[list[float]],
        zone_enabled: bool,
        cooldown_seconds: int,
        source: str = "browser",
        event_time: datetime | None = None,
        camera_id: int | None = None,
        camera_name: str = "",
    ) -> tuple[dict[str, Any] | None, Path | None]:
        """Save an annotated snapshot and event record if cooldown has elapsed for this camera."""
        trigger_key = f"cam:{camera_id}" if camera_id is not None else f"ch:{channel}"
        if not intruding_boxes or not self.can_trigger(cooldown_seconds, trigger_key=trigger_key):
            return None, None

        self._last_trigger_by_key[trigger_key] = time.monotonic()
        now = event_time or get_app_now()
        event_id = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        filename = f"{event_id}.jpg"
        snapshot_path = self.snapshot_dir / filename

        annotated_bytes = annotate_snapshot(frame_jpeg, intruding_boxes, polygon, zone_enabled)
        snapshot_path.write_bytes(annotated_bytes)

        max_conf = max(float(b.get("score", 0.0)) for b in intruding_boxes)
        event = {
            "id": event_id,
            "timestamp": now.isoformat(timespec="seconds"),
            "display_time": now.strftime("%d %b %Y %H:%M:%S"),
            "channel": channel,
            "camera_id": camera_id,
            "camera_name": camera_name,
            "person_count": len(intruding_boxes),
            "max_confidence": round(max_conf, 2),
            "zone_enabled": zone_enabled,
            "source": source,
            "snapshot_url": f"/snapshots/{filename}",
        }

        if self.db is not None:
            removed_files = self.db.insert_event(event, max_events=self.max_events)
            for old_name in removed_files:
                (self.snapshot_dir / old_name).unlink(missing_ok=True)
        else:
            self._events.insert(0, event)
            if len(self._events) > self.max_events:
                removed = self._events[self.max_events :]
                self._events = self._events[: self.max_events]
                for old in removed:
                    old_name = Path(old.get("snapshot_url", "")).name
                    if old_name:
                        (self.snapshot_dir / old_name).unlink(missing_ok=True)

            self._save_events()
        return event, snapshot_path


def annotate_snapshot(
    frame_jpeg: bytes,
    boxes: list[dict[str, Any]],
    polygon: list[list[float]],
    zone_enabled: bool,
) -> bytes:
    """Draw ROI polygon and detected person bounding boxes onto a JPEG frame."""
    img = Image.open(io.BytesIO(frame_jpeg)).convert("RGB")
    draw = ImageDraw.Draw(img)
    w, h = img.size

    if zone_enabled and len(polygon) >= 3:
        pts = [(pt[0] * w, pt[1] * h) for pt in polygon]
        draw.polygon(pts, outline=(255, 80, 80), width=3)

    for item in boxes:
        x1, y1, x2, y2 = item["box"]
        score = float(item.get("score", 0.0))
        rect = [x1 * w, y1 * h, x2 * w, y2 * h]
        draw.rectangle(rect, outline=(255, 59, 48), width=3)
        label = f"MANUSIA {int(score * 100)}%"
        tx, ty = rect[0], max(4, rect[1] - 18)
        draw.rectangle([tx, ty, tx + 110, ty + 16], fill=(255, 59, 48))
        draw.text((tx + 4, ty + 2), label, fill=(255, 255, 255))

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=88)
    return out.getvalue()

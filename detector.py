"""Optional server-side person detector (uses Ultralytics YOLO when installed)."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

from PIL import Image

from config import BASE_DIR

logger = logging.getLogger(__name__)


class ServerPersonDetector:
    """Lazy-loading YOLOv8n person detector for 24/7 headless server mode."""

    def __init__(self, model_name: str = "yolov8n.pt") -> None:
        local_model = BASE_DIR / model_name
        self.model_name = str(local_model) if local_model.exists() else model_name
        self._model: Any = None
        self.available = False
        self.status_message = "Not initialized"

    def initialize(self) -> bool:
        try:
            from ultralytics import YOLO  # type: ignore

            self._model = YOLO(self.model_name)
            self.available = True
            self.status_message = f"YOLO ready ({Path(self.model_name).name})"
            logger.info("Server AI detector initialized: %s", self.model_name)
            return True
        except Exception as exc:
            self.available = False
            self.status_message = f"Unavailable ({exc})"
            logger.warning(
                "Server AI detector unavailable (%s). Using browser AI or install requirements-ai.txt.",
                exc,
            )
            return False

    def detect(self, jpeg_bytes: bytes, confidence: float = 0.45) -> list[dict[str, Any]]:
        """Return normalized person bounding boxes: [{'box': [x1,y1,x2,y2], 'score': float}]."""
        if not self.available or self._model is None:
            return []

        image = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        width, height = image.size
        results = self._model.predict(image, classes=[0], conf=confidence, verbose=False)

        detections: list[dict[str, Any]] = []
        for res in results:
            if res.boxes is None:
                continue
            for box in res.boxes:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                score = float(box.conf[0].item())
                detections.append(
                    {
                        "label": "person",
                        "score": round(score, 3),
                        "box": [
                            round(x1 / width, 4),
                            round(y1 / height, 4),
                            round(x2 / width, 4),
                            round(y2 / height, 4),
                        ],
                    }
                )
        return detections

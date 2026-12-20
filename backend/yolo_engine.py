"""Ultralytics YOLO inference engine for DISLOCATE local GCS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

# UI token color mapping (hex and OpenCV BGR)
CLASS_STYLE_MAP: dict[str, dict[str, Any]] = {
    "damaged house": {
        "label": "Damaged House",
        "hex": "#EF4444",
        "bgr": (68, 68, 239),
    },
    "damaged_house": {
        "label": "Damaged House",
        "hex": "#EF4444",
        "bgr": (68, 68, 239),
    },
    "damaged houses": {
        "label": "Damaged House",
        "hex": "#EF4444",
        "bgr": (68, 68, 239),
    },
    "collapsed": {
        "label": "Damaged House",
        "hex": "#EF4444",
        "bgr": (68, 68, 239),
    },
    "flood": {
        "label": "Flood",
        "hex": "#0EA5E9",
        "bgr": (233, 165, 14),
    },
    "flooded area": {
        "label": "Flood",
        "hex": "#0EA5E9",
        "bgr": (233, 165, 14),
    },
    "flooded_area": {
        "label": "Flood",
        "hex": "#0EA5E9",
        "bgr": (233, 165, 14),
    },
    "flooded": {
        "label": "Flood",
        "hex": "#0EA5E9",
        "bgr": (233, 165, 14),
    },
    "landslide": {
        "label": "Landslide",
        "hex": "#F59E0B",
        "bgr": (11, 158, 245),
    },
    "survivor": {
        "label": "Survivor",
        "hex": "#10B981",
        "bgr": (129, 185, 16),
    },
    "person": {
        "label": "Survivor",
        "hex": "#10B981",
        "bgr": (129, 185, 16),
    },
}

DEFAULT_STYLE = {
    "label": "Hazard",
    "hex": "#0EA5E9",
    "bgr": (233, 165, 14),
}


def normalize_class_style(raw_name: str) -> dict[str, Any]:
    """Map raw model class name to UI display label and color tokens."""
    key = raw_name.strip().lower()
    if key in CLASS_STYLE_MAP:
        return CLASS_STYLE_MAP[key]
    return {
        "label": raw_name.strip().title() or DEFAULT_STYLE["label"],
        "hex": DEFAULT_STYLE["hex"],
        "bgr": DEFAULT_STYLE["bgr"],
    }


class YoloEngine:
    """Wraps Ultralytics YOLO with CUDA auto-detection and no-model pass-through."""

    def __init__(self, model_path: Path, conf_threshold: float = 0.70) -> None:
        self.model_path = Path(model_path)
        self.conf_threshold = conf_threshold
        self.model_name = "YOLO26"
        self.model_loaded = False
        self.cuda_available = False
        self.device: str | int = "cpu"
        self.use_half = False
        self.device_label = "CPU"
        self.mode_status = "No AI Model Loaded — Pass-Through Mode"
        self._model = None

        self._detect_device()
        self._load_model()

    def _detect_device(self) -> None:
        try:
            import torch

            if torch.cuda.is_available():
                self.cuda_available = True
                self.device = 0
                self.use_half = True
                gpu_name = torch.cuda.get_device_name(0)
                self.device_label = f"CUDA · {gpu_name}"
                return
        except Exception:
            pass
        self.cuda_available = False
        self.device = "cpu"
        self.use_half = False
        self.device_label = "CPU"

    def _load_model(self) -> None:
        if not self.model_path.exists():
            self._model = None
            self.model_loaded = False
            self.mode_status = "No AI Model Loaded — Pass-Through Mode"
            return

        try:
            from ultralytics import YOLO

            self._model = YOLO(str(self.model_path))
            self.model_loaded = True
            self.mode_status = f"{self.model_name} · {self.model_path.name}"
        except Exception as exc:
            self._model = None
            self.model_loaded = False
            self.mode_status = (
                f"AI Model Load Error — Pass-Through Mode ({exc.__class__.__name__})"
            )

    def infer(self, frame: np.ndarray) -> list[dict[str, Any]]:
        """Run inference on a BGR frame. Returns [] when no AI model is loaded."""
        if not self.model_loaded or self._model is None or frame is None:
            return []

        h, w = frame.shape[:2]
        if h == 0 or w == 0:
            return []

        results = self._model.predict(
            source=frame,
            conf=self.conf_threshold,
            device=self.device,
            half=self.use_half,
            verbose=False,
        )

        detections: list[dict[str, Any]] = []
        if not results:
            return detections

        result = results[0]
        names = result.names or {}
        if result.boxes is None:
            return detections

        for box in result.boxes:
            cls_idx = int(box.cls[0].item())
            conf = float(box.conf[0].item())
            x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
            raw_name = str(names.get(cls_idx, f"class_{cls_idx}"))
            style = normalize_class_style(raw_name)

            x_pct = round(max(0.0, min(100.0, (x1 / w) * 100.0)), 1)
            y_pct = round(max(0.0, min(100.0, (y1 / h) * 100.0)), 1)
            w_pct = round(max(1.0, min(100.0 - x_pct, ((x2 - x1) / w) * 100.0)), 1)
            h_pct = round(max(1.0, min(100.0 - y_pct, ((y2 - y1) / h) * 100.0)), 1)

            detections.append(
                {
                    "class": style["label"],
                    "raw_class": raw_name.lower().replace(" ", "_"),
                    "confidence": round(conf, 2),
                    "bbox": [x1, y1, x2, y2],
                    "bbox_norm": [x_pct, y_pct, w_pct, h_pct],
                    "color_hex": style["hex"],
                    "color_bgr": style["bgr"],
                }
            )

        return detections

    @staticmethod
    def draw_detections(frame: np.ndarray, detections: list[dict[str, Any]]) -> np.ndarray:
        """Draw bounding boxes and confidence labels onto a copy of frame."""
        annotated = frame.copy()
        for det in detections:
            x1, y1, x2, y2 = det["bbox"]
            color = det.get("color_bgr", DEFAULT_STYLE["bgr"])
            label_text = f"{det['class']} {det['confidence']:.2f}"

            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            (tw, th), baseline = cv2.getTextSize(
                label_text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2
            )
            label_y1 = max(0, y1 - th - baseline - 6)
            label_y2 = max(th + baseline + 6, y1)
            cv2.rectangle(
                annotated,
                (x1, label_y1),
                (x1 + tw + 10, label_y2),
                color,
                -1,
            )
            cv2.putText(
                annotated,
                label_text,
                (x1 + 5, label_y2 - baseline - 3),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (15, 23, 42),
                2,
                cv2.LINE_AA,
            )
        return annotated

    def get_status(self) -> dict[str, Any]:
        """Return model and hardware status for /api/status and /api/system/info."""
        return {
            "model_name": self.model_name,
            "model_file": self.model_path.name,
            "model_loaded": self.model_loaded,
            "model_mode": self.mode_status,
            "conf_threshold": self.conf_threshold,
            "cuda_available": self.cuda_available,
            "device_label": self.device_label,
        }
"""Ultralytics YOLO inference engine supporting YOLO26 semantic segmentation, instance segmentation, and detection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

# Map raw model labels to clean GCS display labels
CLASS_LABEL_MAP: dict[str, str] = {
    "damaged_structure": "Damaged House",
    "damaged_house": "Damaged House",
    "debris_hazard": "Debris Hazard",
    "flooded_area": "Flood",
    "flood": "Flood",
    "human_survivor": "Human Survivor",
    "landslide_erosion": "Landslide",
    "landslide": "Landslide",
    "passable_road": "Passable Road",
}

# Classes ignored during inference/drawing
IGNORED_CLASSES = {"background", "bg", "none"}

# BGR colors matching the DISLOCATE tactical palette
CLASS_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "Flood": (233, 165, 14),          # #0EA5E9 (sky blue)
    "Landslide": (11, 158, 245),      # #F59E0B (amber)
    "Damaged House": (68, 68, 239),   # #EF4444 (red)
    "Human Survivor": (153, 72, 236), # #EC4899 (magenta)
    "Debris Hazard": (247, 85, 168),  # #A855F7 (purple)
    "Passable Road": (129, 185, 16),  # #10B981 (emerald)
}
DEFAULT_COLOR_BGR = (248, 189, 56)


class YoloEngine:
    """Loads an Ultralytics YOLO semantic/instance/detection model and renders masks + bounding boxes."""

    def __init__(
        self,
        model_path: Path | str,
        conf_threshold: float = 0.35,
        mask_alpha: float = 0.38,
        min_region_area_ratio: float = 0.0015,
    ) -> None:
        self.model_path = Path(model_path)
        self.conf_threshold = float(conf_threshold)
        self.mask_alpha = float(mask_alpha)
        self.min_region_area_ratio = float(min_region_area_ratio)

        self.model = None
        self.model_loaded = False
        self.model_task = "unknown"
        self.model_error: str | None = None
        self.cuda_available = False
        self.device_label = "CPU"

        self._load_model()

    def _load_model(self) -> None:
        if not self.model_path.exists():
            self.model_error = f"Model file not found: {self.model_path}"
            return

        try:
            import torch
            from ultralytics import YOLO

            self.cuda_available = bool(torch.cuda.is_available())
            self.device_label = "CUDA" if self.cuda_available else "CPU"

            self.model = YOLO(str(self.model_path))
            self.model_task = str(getattr(self.model, "task", "detect"))
            self.model_loaded = True
            self.model_error = None
        except Exception as exc:
            self.model = None
            self.model_loaded = False
            self.model_error = str(exc)

    def get_status(self) -> dict[str, Any]:
        """Return model metadata merged into /api/status and /api/system/info."""
        stem = self.model_path.stem.upper()
        model_name = stem.split("_")[0] if "_" in stem else stem
        return {
            "model_name": model_name or "YOLO",
            "model_file": self.model_path.name,
            "model_loaded": self.model_loaded,
            "model_task": self.model_task,
            "model_mode": (
                f"{model_name} ({self.model_task}) · {self.model_path.name}"
                if self.model_loaded
                else "Pass-Through (No Model)"
            ),
            "model_error": self.model_error,
            "conf_threshold": self.conf_threshold,
            "cuda_available": self.cuda_available,
            "device_label": self.device_label,
        }

    @staticmethod
    def _normalize_label(raw_name: str) -> str:
        key = raw_name.strip().lower().replace(" ", "_")
        if key in CLASS_LABEL_MAP:
            return CLASS_LABEL_MAP[key]
        return raw_name.replace("_", " ").strip().title()

    @staticmethod
    def _simplify_polygon(poly_xy: np.ndarray, frame_w: int, frame_h: int) -> list[list[int]]:
        """Convert a polygon array to a compact, JSON-serializable int point list."""
        if poly_xy is None or len(poly_xy) < 3:
            return []
        pts = np.round(poly_xy).astype(np.int32).reshape(-1, 2)
        pts[:, 0] = np.clip(pts[:, 0], 0, max(0, frame_w - 1))
        pts[:, 1] = np.clip(pts[:, 1], 0, max(0, frame_h - 1))

        peri = cv2.arcLength(pts.reshape(-1, 1, 2), True)
        if peri > 0:
            approx = cv2.approxPolyDP(pts.reshape(-1, 1, 2), 0.004 * peri, True)
            pts = approx.reshape(-1, 2)

        return pts.tolist() if len(pts) >= 3 else []

    def _extract_semantic_detections(
        self, sem_mask_obj: Any, names: dict[int, str], w: int, h: int
    ) -> list[dict[str, Any]]:
        """Convert YOLO26 result.semantic_mask.data (H, W) into per-region polygons and bounding boxes."""
        raw_data = getattr(sem_mask_obj, "data", sem_mask_obj)
        if hasattr(raw_data, "detach"):
            sem_map = raw_data.detach().cpu().numpy()
        else:
            sem_map = np.asarray(raw_data)

        # Squeeze batch/channel dimensions if present -> (H, W)
        sem_map = np.squeeze(sem_map)
        if sem_map.ndim != 2:
            return []

        if sem_map.shape[0] != h or sem_map.shape[1] != w:
            sem_map = cv2.resize(
                sem_map.astype(np.int32), (w, h), interpolation=cv2.INTER_NEAREST
            )

        frame_area = float(max(1, w * h))
        min_area = max(300.0, frame_area * self.min_region_area_ratio)
        detections: list[dict[str, Any]] = []

        for cls_id in np.unique(sem_map):
            cls_int = int(cls_id)
            raw_name = (
                str(names.get(cls_int, cls_int))
                if isinstance(names, dict)
                else str(cls_int)
            )
            if raw_name.strip().lower() in IGNORED_CLASSES:
                continue

            binary = (sem_map == cls_int).astype(np.uint8) * 255
            contours, _ = cv2.findContours(
                binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )

            label = self._normalize_label(raw_name)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area < min_area:
                    continue

                x, y, bw, bh = cv2.boundingRect(cnt)
                x1, y1 = max(0, x), max(0, y)
                x2, y2 = min(w - 1, x + bw), min(h - 1, y + bh)
                poly = self._simplify_polygon(cnt.reshape(-1, 2), w, h)
                coverage_pct = round((area / frame_area) * 100.0, 1)

                detections.append(
                    {
                        "class": label,
                        "raw_class": raw_name,
                        "confidence": 1.0,
                        "coverage_pct": coverage_pct,
                        "is_semantic": True,
                        "bbox": [x1, y1, x2, y2],
                        "bbox_norm": [
                            round(x1 / w, 4),
                            round(y1 / h, 4),
                            round(x2 / w, 4),
                            round(y2 / h, 4),
                        ],
                        "mask_polygon": poly,
                    }
                )

        # Sort largest regions first so labels stay clean
        detections.sort(key=lambda d: d.get("coverage_pct", 0.0), reverse=True)
        return detections

    def infer(self, frame: np.ndarray) -> list[dict[str, Any]]:
        """Run inference and return detections with both mask_polygon and bbox."""
        if not self.model_loaded or self.model is None or frame is None:
            return []

        h, w = frame.shape[:2]
        device = 0 if self.cuda_available else "cpu"

        try:
            results = self.model.predict(
                source=frame,
                conf=self.conf_threshold,
                device=device,
                verbose=False,
            )
        except Exception as exc:
            print(f"[YOLO INFER ERROR] {exc}", flush=True)
            return []

        if not results:
            return []

        res = results[0]
        names = getattr(res, "names", None) or getattr(self.model, "names", {})

        # Path 1: YOLO26 Semantic Segmentation (task="semantic")
        sem_mask = getattr(res, "semantic_mask", None)
        if sem_mask is not None:
            return self._extract_semantic_detections(sem_mask, names, w, h)

        # Path 2: Standard Detection or Instance Segmentation (task="detect" / "segment")
        boxes = getattr(res, "boxes", None)
        masks = getattr(res, "masks", None)
        mask_polys = (
            masks.xy
            if (masks is not None and getattr(masks, "xy", None) is not None)
            else []
        )

        detections: list[dict[str, Any]] = []
        if boxes is not None and len(boxes) > 0:
            for idx, box in enumerate(boxes):
                cls_id = int(box.cls.item())
                raw_name = (
                    str(names.get(cls_id, cls_id))
                    if isinstance(names, dict)
                    else str(cls_id)
                )
                if raw_name.strip().lower() in IGNORED_CLASSES:
                    continue

                conf = round(float(box.conf.item()), 3)
                x1, y1, x2, y2 = [int(round(v)) for v in box.xyxy[0].tolist()]
                x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
                x2, y2 = max(0, min(w - 1, x2)), max(0, min(h - 1, y2))

                poly = (
                    self._simplify_polygon(mask_polys[idx], w, h)
                    if idx < len(mask_polys)
                    else []
                )
                if (x2 <= x1 or y2 <= y1) and poly:
                    bx, by, bw, bh = cv2.boundingRect(np.array(poly, dtype=np.int32))
                    x1, y1, x2, y2 = bx, by, bx + bw, by + bh

                detections.append(
                    {
                        "class": self._normalize_label(raw_name),
                        "raw_class": raw_name,
                        "confidence": conf,
                        "is_semantic": False,
                        "bbox": [x1, y1, x2, y2],
                        "bbox_norm": [
                            round(x1 / w, 4),
                            round(y1 / h, 4),
                            round(x2 / w, 4),
                            round(y2 / h, 4),
                        ],
                        "mask_polygon": poly,
                    }
                )

        return detections

    def draw_detections(
        self, frame: np.ndarray, detections: list[dict[str, Any]]
    ) -> np.ndarray:
        """Draw translucent segmentation masks, contour outlines, bounding boxes, and labels."""
        annotated = frame.copy()
        if not detections:
            return annotated

        # Pass 1: Fill all segmentation polygons onto one overlay and alpha-blend once
        has_any_mask = False
        overlay = annotated.copy()
        for det in detections:
            poly = det.get("mask_polygon")
            if poly and len(poly) >= 3:
                color = CLASS_COLORS_BGR.get(det.get("class", ""), DEFAULT_COLOR_BGR)
                pts = np.array(poly, dtype=np.int32).reshape(-1, 1, 2)
                cv2.fillPoly(overlay, [pts], color)
                has_any_mask = True

        if has_any_mask:
            cv2.addWeighted(
                overlay, self.mask_alpha, annotated, 1.0 - self.mask_alpha, 0, annotated
            )

        # Pass 2: Draw mask contours, bounding boxes, and label pills
        for det in detections:
            cls_label = str(det.get("class", "Object"))
            color = CLASS_COLORS_BGR.get(cls_label, DEFAULT_COLOR_BGR)

            poly = det.get("mask_polygon")
            if poly and len(poly) >= 3:
                pts = np.array(poly, dtype=np.int32).reshape(-1, 1, 2)
                cv2.polylines(
                    annotated, [pts], isClosed=True, color=color, thickness=2, lineType=cv2.LINE_AA
                )

            bbox = det.get("bbox")
            if bbox and len(bbox) == 4:
                x1, y1, x2, y2 = [int(v) for v in bbox]
                cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)

                if det.get("is_semantic"):
                    text = f"{cls_label} ({det.get('coverage_pct', 0.0):.1f}%)"
                else:
                    conf = float(det.get("confidence") or 0.0)
                    text = f"{cls_label} {int(round(conf * 100))}%"

                (tw, th), baseline = cv2.getTextSize(
                    text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2
                )
                label_top = max(0, y1 - th - baseline - 6)
                cv2.rectangle(
                    annotated,
                    (x1, label_top),
                    (x1 + tw + 10, label_top + th + baseline + 6),
                    color,
                    -1,
                )
                cv2.putText(
                    annotated,
                    text,
                    (x1 + 5, label_top + th + 3),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 255, 255),
                    2,
                    cv2.LINE_AA,
                )

        return annotated
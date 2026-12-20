"""Background RTMP stream reader, standby fallback, capture, and pin persistence."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from yolo_engine import YoloEngine


class StreamManager:
    """Manages RTMP ingestion, YOLO inference, auto/manual captures, and pins."""

    def __init__(
        self,
        rtmp_url: str,
        assets_images_dir: Path,
        captures_dir: Path,
        yolo_engine: YoloEngine,
        auto_conf_threshold: float = 0.75,
        auto_cooldown_sec: float = 3.0,
    ) -> None:
        self.rtmp_url = rtmp_url
        self.assets_images_dir = Path(assets_images_dir)
        self.captures_dir = Path(captures_dir)
        self.auto_dir = self.captures_dir / "auto"
        self.manual_dir = self.captures_dir / "manual"
        self.videos_dir = self.captures_dir / "videos"
        self.exports_dir = self.captures_dir / "exports"
        self.index_path = self.captures_dir / "index.json"
        self.pins_path = self.captures_dir / "pins.json"

        for d in (
            self.captures_dir,
            self.auto_dir,
            self.manual_dir,
            self.videos_dir,
            self.exports_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self.yolo = yolo_engine
        self.auto_conf_threshold = auto_conf_threshold
        self.auto_cooldown_sec = auto_cooldown_sec

        self._lock = threading.Lock()
        self._stop_event = threading.Event()

        # Single-frame buffers to prevent RTMP lag buildup
        self._raw_frame: np.ndarray | None = None
        self._annotated_frame: np.ndarray | None = None
        self._latest_detections: list[dict[str, Any]] = []

        # Stream metrics
        self.rtmp_live = False
        self.fps = 0.0
        self._stream_start_ts: float | None = None
        self._app_start_ts = time.time()

        # Recording state
        self.is_recording = False
        self._video_writer: cv2.VideoWriter | None = None
        self._current_video_file: str | None = None

        # Cooldowns & persisted metadata
        self._last_auto_capture_ts: dict[str, float] = {}
        self._index_items: list[dict[str, Any]] = self._load_json(self.index_path, [])
        self._pins: list[dict[str, Any]] = self._load_json(self.pins_path, [])

        # Standby preview frames
        self._standby_frames = self._load_standby_frames()
        self._standby_idx = 0
        self._standby_switch_ts = time.time()

        self._reader_thread: threading.Thread | None = None
        self._proc_thread: threading.Thread | None = None

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, type(default)) else default
        except Exception:
            return default

    @staticmethod
    def _save_json(path: Path, data: Any) -> None:
        tmp_path = path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        tmp_path.replace(path)

    def _load_standby_frames(self) -> list[np.ndarray]:
        frames: list[np.ndarray] = []
        for name in ("image_1.png", "image_2.png", "image_3.png"):
            img_path = self.assets_images_dir / name
            if img_path.exists():
                img = cv2.imread(str(img_path))
                if img is not None:
                    frames.append(cv2.resize(img, (1280, 720)))
        if not frames:
            blank = np.zeros((720, 1280, 3), dtype=np.uint8)
            blank[:] = (32, 18, 11)  # #0B1220 in BGR
            frames.append(blank)
        return frames

    def _render_standby_frame(self) -> np.ndarray:
        now = time.time()
        if now - self._standby_switch_ts >= 4.0:
            self._standby_idx = (self._standby_idx + 1) % len(self._standby_frames)
            self._standby_switch_ts = now

        frame = self._standby_frames[self._standby_idx].copy()
        h, w = frame.shape[:2]

        # Subtle dark banner for standby status
        overlay = frame.copy()
        cv2.rectangle(overlay, (0, 0), (w, 54), (15, 23, 42), -1)
        cv2.addWeighted(overlay, 0.72, frame, 0.28, 0, frame)
        cv2.putText(
            frame,
            "WAITING FOR DJI RTMP  |  rtmp://<LAPTOP_IP>:1935/live/drone",
            (20, 34),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.72,
            (233, 165, 14),
            2,
            cv2.LINE_AA,
        )
        return frame

    def start(self) -> None:
        """Start background RTMP reader and inference/recording threads."""
        if self._reader_thread is not None and self._reader_thread.is_alive():
            return
        self._stop_event.clear()
        self._reader_thread = threading.Thread(
            target=self._rtmp_reader_loop, name="rtmp-reader", daemon=True
        )
        self._proc_thread = threading.Thread(
            target=self._processing_loop, name="yolo-processor", daemon=True
        )
        self._reader_thread.start()
        self._proc_thread.start()

    def stop(self) -> None:
        """Stop background threads and close any active video writer."""
        self._stop_event.set()
        with self._lock:
            self._stop_recording_locked()

    def _rtmp_reader_loop(self) -> None:
        """Continuously read RTMP frames into a single-slot buffer."""
        while not self._stop_event.is_set():
            cap = cv2.VideoCapture(self.rtmp_url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                with self._lock:
                    self.rtmp_live = False
                    self.fps = 0.0
                    self._stream_start_ts = None
                    self._raw_frame = self._render_standby_frame()
                self._stop_event.wait(1.0)
                continue

            with self._lock:
                self.rtmp_live = True
                if self._stream_start_ts is None:
                    self._stream_start_ts = time.time()

            frame_counter = 0
            fps_window_start = time.time()

            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                frame_counter += 1
                now = time.time()
                elapsed = now - fps_window_start
                if elapsed >= 1.0:
                    measured_fps = round(frame_counter / elapsed, 1)
                    frame_counter = 0
                    fps_window_start = now
                else:
                    measured_fps = None

                with self._lock:
                    self._raw_frame = frame
                    if measured_fps is not None:
                        self.fps = measured_fps

            cap.release()
            with self._lock:
                self.rtmp_live = False
                self.fps = 0.0
                self._stream_start_ts = None
            self._stop_event.wait(1.0)

    def _processing_loop(self) -> None:
        """Run YOLO inference, auto-capture cooldowns, and video recording."""
        while not self._stop_event.is_set():
            with self._lock:
                if self._raw_frame is None:
                    self._raw_frame = self._render_standby_frame()
                raw = self._raw_frame.copy()
                live = self.rtmp_live

            detections = self.yolo.infer(raw) if live else []
            annotated = (
                self.yolo.draw_detections(raw, detections) if detections else raw.copy()
            )

            with self._lock:
                self._latest_detections = detections
                self._annotated_frame = annotated

                if live and detections:
                    self._handle_auto_capture_locked(annotated, detections)

                if self.is_recording and self._video_writer is not None:
                    self._video_writer.write(annotated)

            self._stop_event.wait(0.033)  # ~30 Hz max processing cadence

    def _next_auto_filename_locked(self) -> str:
        existing = [item.get("filename", "") for item in self._index_items]
        max_num = 0
        for name in existing:
            if name.startswith("AUTO_") and name.endswith(".jpg"):
                try:
                    num = int(name[5:-4])
                    max_num = max(max_num, num)
                except ValueError:
                    pass
        return f"AUTO_{max_num + 1:04d}.jpg"

    def _handle_auto_capture_locked(
        self, annotated_frame: np.ndarray, detections: list[dict[str, Any]]
    ) -> None:
        now = time.time()
        # Pick highest-confidence detection per class meeting auto_conf_threshold
        best_by_class: dict[str, dict[str, Any]] = {}
        for det in detections:
            if det["confidence"] < self.auto_conf_threshold:
                continue
            cls_name = det["class"]
            if (
                cls_name not in best_by_class
                or det["confidence"] > best_by_class[cls_name]["confidence"]
            ):
                best_by_class[cls_name] = det

        for cls_name, det in best_by_class.items():
            last_ts = self._last_auto_capture_ts.get(cls_name, 0.0)
            if now - last_ts < self.auto_cooldown_sec:
                continue

            self._last_auto_capture_ts[cls_name] = now
            filename = self._next_auto_filename_locked()
            out_path = self.auto_dir / filename
            cv2.imwrite(str(out_path), annotated_frame)

            ts_iso = datetime.now().isoformat(timespec="seconds")
            time_label = datetime.now().strftime("%H:%M:%S")

            record = {
                "filename": filename,
                "url": f"/captures/auto/{filename}",
                "class": cls_name,
                "raw_class": det["raw_class"],
                "confidence": det["confidence"],
                "timestamp": ts_iso,
                "time_label": time_label,
                "bbox_norm": det["bbox_norm"],
                "source": "auto",
            }
            self._index_items.insert(0, record)
            self._save_json(self.index_path, self._index_items)

            # Append corresponding detection pin
            pin_idx = len(self._pins) + 1
            pin = {
                "id": f"pin_{int(now * 1000)}_{pin_idx}",
                "class": cls_name,
                "confidence": det["confidence"],
                "timestamp": ts_iso,
                "source": "auto",
                "lat": round(14.5995 + ((pin_idx % 9) - 4) * 0.00035, 6),
                "lon": round(120.9842 + ((pin_idx % 7) - 3) * 0.00035, 6),
                "x_pct": 18 + ((pin_idx * 13) % 64),
                "y_pct": 22 + ((pin_idx * 17) % 56),
            }
            self._pins.append(pin)
            self._save_json(self.pins_path, self._pins)

    def get_jpeg_frame(self, boxes: bool = True, scale: float = 1.0) -> bytes:
        """Return JPEG-encoded latest frame (with or without boxes)."""
        with self._lock:
            frame = self._annotated_frame if boxes else self._raw_frame
            if frame is None:
                frame = self._render_standby_frame()
            out = frame.copy()

        if scale != 1.0 and 0.2 <= scale <= 1.0:
            new_w = max(160, int(out.shape[1] * scale))
            new_h = max(90, int(out.shape[0] * scale))
            out = cv2.resize(out, (new_w, new_h), interpolation=cv2.INTER_AREA)

        ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        return buf.tobytes() if ok else b""

    def capture_manual_photo(self) -> dict[str, Any]:
        """Save current annotated frame to captures/manual/."""
        with self._lock:
            frame = self._annotated_frame if self._annotated_frame is not None else self._raw_frame
            if frame is None:
                frame = self._render_standby_frame()
            snap = frame.copy()

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"MANUAL_{stamp}.jpg"
        out_path = self.manual_dir / filename
        cv2.imwrite(str(out_path), snap)
        return {
            "status": "saved",
            "filename": filename,
            "url": f"/captures/manual/{filename}",
            "auto_count": len(self._index_items),
        }

    def toggle_recording(self) -> dict[str, Any]:
        """Toggle MP4 video recording to captures/videos/."""
        with self._lock:
            if self.is_recording:
                stopped_file = self._current_video_file
                self._stop_recording_locked()
                return {
                    "recording": False,
                    "filename": stopped_file,
                }

            frame = self._annotated_frame if self._annotated_frame is not None else self._raw_frame
            if frame is None:
                frame = self._render_standby_frame()
            h, w = frame.shape[:2]
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"DISLOCATE_{stamp}.mp4"
            out_path = self.videos_dir / filename
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            fps = self.fps if self.fps >= 5.0 else 20.0
            self._video_writer = cv2.VideoWriter(str(out_path), fourcc, fps, (w, h))
            self._current_video_file = filename
            self.is_recording = True
            return {
                "recording": True,
                "filename": filename,
                "url": f"/captures/videos/{filename}",
            }

    def _stop_recording_locked(self) -> None:
        if self._video_writer is not None:
            self._video_writer.release()
            self._video_writer = None
        self.is_recording = False
        self._current_video_file = None

    def get_stream_elapsed(self) -> str:
        """Return MM:SS elapsed time for live RTMP or standby session."""
        ref = self._stream_start_ts if self._stream_start_ts is not None else self._app_start_ts
        secs = max(0, int(time.time() - ref))
        mins, rem = divmod(secs, 60)
        return f"{mins}:{rem:02d}"

    def get_gallery(self, category: str = "all", sort: str = "newest") -> list[dict[str, Any]]:
        """Return filtered and sorted auto-capture items."""
        with self._lock:
            items = list(self._index_items)

        cat_norm = category.strip().lower()
        if cat_norm and cat_norm != "all":
            items = [i for i in items if i.get("class", "").lower() == cat_norm]

        if sort == "confidence":
            items.sort(key=lambda x: float(x.get("confidence", 0.0)), reverse=True)
        else:
            items.sort(key=lambda x: str(x.get("timestamp", "")), reverse=True)
        return items

    def get_pins(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._pins)

    def add_manual_pin(
        self,
        pin_class: str,
        lat: float | None = None,
        lon: float | None = None,
        x_pct: float | None = None,
        y_pct: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            idx = len(self._pins) + 1
            ts_iso = datetime.now().isoformat(timespec="seconds")
            pin = {
                "id": f"manual_{int(time.time() * 1000)}_{idx}",
                "class": pin_class,
                "confidence": 1.0,
                "timestamp": ts_iso,
                "source": "manual",
                "lat": round(lat if lat is not None else 14.5995 + ((idx % 7) - 3) * 0.0003, 6),
                "lon": round(lon if lon is not None else 120.9842 + ((idx % 5) - 2) * 0.0003, 6),
                "x_pct": x_pct if x_pct is not None else 42 + ((idx * 7) % 24),
                "y_pct": y_pct if y_pct is not None else 36 + ((idx * 9) % 24),
            }
            self._pins.append(pin)
            self._save_json(self.pins_path, self._pins)
            return pin

    def get_counts(self) -> tuple[int, int]:
        with self._lock:
            return len(self._index_items), len(self._pins)

    def purge_captures(self) -> dict[str, int]:
        """Delete temporary captures, videos, index.json, and pins.json (RA 10173)."""
        deleted_files = 0
        with self._lock:
            if self.is_recording:
                self._stop_recording_locked()

            for folder in (self.auto_dir, self.manual_dir, self.videos_dir):
                if folder.exists():
                    for item in folder.iterdir():
                        if item.is_file():
                            item.unlink(missing_ok=True)
                            deleted_files += 1

            self._index_items = []
            self._pins = []
            self._last_auto_capture_ts.clear()
            self._save_json(self.index_path, [])
            self._save_json(self.pins_path, [])

        return {"deleted_files": deleted_files}

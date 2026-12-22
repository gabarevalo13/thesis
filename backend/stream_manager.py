"""Background RTMP stream reader, pixel-locked 1.0x recorder, unique AI auto-capture, and strict 1:1 pin sync."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from yolo_engine import YoloEngine

GPS_STALE_TIMEOUT_SEC = 10.0

# Classes drawn on live video but excluded from auto-capture & auto-pinning
AUTO_CAPTURE_EXCLUDED_CLASSES = {"Passable Road", "Background"}


class StreamManager:
    """Manages RTMP ingestion, AI inference, 1.0x recording, unique auto-captures, and 1:1 pins."""

    def __init__(
        self,
        rtmp_url: str,
        captures_dir: Path,
        yolo_engine: YoloEngine,
        auto_conf_threshold: float = 0.75,
        auto_cooldown_sec: float = 12.0,
        dedup_radius_m: float = 45.0,
        dhash_max_hamming: int = 14,
        hist_corr_threshold: float = 0.80,
        crop_hist_corr_threshold: float = 0.84,
        min_confirm_frames: int = 3,
        min_semantic_coverage_pct: float = 3.5,
        record_fps: float = 20.0,
    ) -> None:
        self.rtmp_url = rtmp_url
        self.yolo = yolo_engine
        self.auto_conf_threshold = float(
            os.getenv("DISLOCATE_AUTO_CONF_THRESHOLD", str(auto_conf_threshold))
        )
        self.auto_cooldown_sec = float(
            os.getenv("DISLOCATE_AUTO_COOLDOWN_SEC", str(auto_cooldown_sec))
        )
        self.dedup_radius_m = float(
            os.getenv("DISLOCATE_DEDUP_RADIUS_M", str(dedup_radius_m))
        )
        self.dhash_max_hamming = int(dhash_max_hamming)
        self.hist_corr_threshold = float(hist_corr_threshold)
        self.crop_hist_corr_threshold = float(crop_hist_corr_threshold)
        self.min_confirm_frames = max(1, int(min_confirm_frames))
        self.min_semantic_coverage_pct = float(min_semantic_coverage_pct)
        self.record_fps = max(15.0, min(25.0, float(record_fps)))

        self._lock = threading.Lock()
        self._record_lock = threading.Lock()
        self._stop_event = threading.Event()

        # Optional external GPS provider (wired to TelemetryManager in server.py)
        self._gps_provider: Callable[[], dict[str, Any] | None] | None = None

        # Cooldowns, temporal confirmation streaks, & visual deduplication cache (per class)
        self._last_auto_capture_ts: dict[str, float] = {}
        self._class_streaks: dict[str, int] = {}
        self._seen_signatures: dict[str, list[dict[str, Any]]] = {}
        self._auto_seq: int = 0

        # Configure capture directories & persisted files
        self._configure_dirs_locked(Path(captures_dir))

        # Single-frame buffers to prevent RTMP lag buildup
        self._raw_frame: np.ndarray | None = None
        self._raw_frame_id: int = 0
        self._last_processed_frame_id: int = -1
        self._annotated_frame: np.ndarray | None = None
        self._latest_detections: list[dict[str, Any]] = []

        # Live RTMP stream metrics (strictly tied to real connection)
        self.rtmp_live = False
        self.fps = 0.0
        self._stream_start_ts: float | None = None
        self._total_stream_seconds = 0.0

        # Fallback local drone GPS telemetry (used only if no gps_provider is attached)
        self._drone_gps: dict[str, Any] | None = None
        self._drone_gps_ts: float | None = None

        # Recording state (wall-clock paced 1.0x thread)
        self.is_recording = False
        self._video_writer: cv2.VideoWriter | None = None
        self._current_video_file: str | None = None
        self._record_size: tuple[int, int] | None = None
        self._active_record_fps: float = self.record_fps
        self._record_stop_event = threading.Event()
        self._record_thread: threading.Thread | None = None

        self._reader_thread: threading.Thread | None = None
        self._proc_thread: threading.Thread | None = None

    def set_gps_provider(
        self, provider: Callable[[], dict[str, Any] | None] | None
    ) -> None:
        """Attach TelemetryManager GPS getter so captures use the single-active-source lock."""
        with self._lock:
            self._gps_provider = provider

    def _configure_dirs_locked(self, captures_dir: Path) -> None:
        self.captures_dir = captures_dir.resolve()
        self.auto_dir = self.captures_dir / "auto"
        self.videos_dir = self.captures_dir / "videos"
        self.exports_dir = self.captures_dir / "exports"
        self.index_path = self.captures_dir / "index.json"
        self.pins_path = self.captures_dir / "pins.json"

        for d in (
            self.captures_dir,
            self.auto_dir,
            self.videos_dir,
            self.exports_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self._index_items: list[dict[str, Any]] = self._load_json(self.index_path, [])
        self._pins: list[dict[str, Any]] = self._load_json(self.pins_path, [])
        self._reconcile_auto_captures_and_pins_locked()
        self._seen_signatures.clear()
        self._class_streaks.clear()
        self._preload_signatures_locked()
        self._auto_seq = self._compute_max_auto_seq(self._index_items)

    def _reconcile_auto_captures_and_pins_locked(self) -> None:
        """Enforce strict 1:1 pairing between AI auto-captures and auto-pins."""
        auto_items = [
            item
            for item in self._index_items
            if item.get("source") == "auto" and item.get("filename")
        ]
        valid_filenames = {str(item["filename"]) for item in auto_items}

        manual_pins = [p for p in self._pins if p.get("source") == "manual"]
        existing_auto_pins_by_photo: dict[str, dict[str, Any]] = {}
        for p in self._pins:
            if p.get("source") == "manual":
                continue
            photo = str(p.get("photo") or "")
            if photo in valid_filenames and photo not in existing_auto_pins_by_photo:
                existing_auto_pins_by_photo[photo] = p

        rebuilt_auto_pins: list[dict[str, Any]] = []
        changed = len(auto_items) != len(self._index_items)

        for idx, item in enumerate(auto_items):
            fname = str(item["filename"])
            pin = existing_auto_pins_by_photo.get(fname)
            if pin is None:
                pin_id = str(item.get("pin_id") or f"auto_pin_{fname.rsplit('.', 1)[0]}_{idx}")
                pin = {
                    "id": pin_id,
                    "class": item.get("class", "Detected Hazard"),
                    "confidence": item.get("confidence", 1.0),
                    "coverage_pct": item.get("coverage_pct"),
                    "timestamp": item.get("timestamp") or datetime.now().isoformat(timespec="seconds"),
                    "source": "auto",
                    "lat": item.get("lat"),
                    "lon": item.get("lon"),
                    "alt": item.get("alt"),
                    "gps_pending": item.get("lat") is None or item.get("lon") is None,
                    "photo": fname,
                }
                changed = True
            else:
                pin["source"] = "auto"
                pin["gps_pending"] = pin.get("lat") is None or pin.get("lon") is None
            item["pin_id"] = pin["id"]
            rebuilt_auto_pins.append(pin)

        new_pins = rebuilt_auto_pins + manual_pins
        if len(new_pins) != len(self._pins):
            changed = True

        self._index_items = auto_items
        self._pins = new_pins
        if changed:
            self._save_json(self.index_path, self._index_items)
            self._save_json(self.pins_path, self._pins)

    def _preload_signatures_locked(self) -> None:
        """Reload visual signatures from existing auto-captures so restarts don't duplicate scenes."""
        for item in self._index_items:
            cls_name = str(item.get("class", "")).strip()
            fname = str(item.get("filename", "")).strip()
            if not cls_name or not fname:
                continue
            img_path = self.auto_dir / fname
            if not img_path.exists():
                continue
            img = cv2.imread(str(img_path))
            if img is None:
                continue
            sig = self._compute_visual_signature(img, item.get("bbox"))
            self._seen_signatures.setdefault(cls_name, []).append(sig)

    @staticmethod
    def _compute_max_auto_seq(items: list[dict[str, Any]]) -> int:
        max_num = 0
        for item in items:
            name = str(item.get("filename", ""))
            if name.startswith("AUTO_") and name.endswith(".jpg"):
                try:
                    max_num = max(max_num, int(name[5:-4]))
                except ValueError:
                    pass
        return max_num

    def set_captures_dir(self, new_dir: Path) -> Path:
        """Update the active capture directory from Settings at runtime."""
        resolved = Path(new_dir).expanduser().resolve()
        self._stop_recording()
        with self._lock:
            self._configure_dirs_locked(resolved)
        return resolved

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

    @staticmethod
    def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Distance in meters between two WGS84 coordinates."""
        r = 6371000.0
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1)
        dl = math.radians(lon2 - lon1)
        a = (
            math.sin(dp / 2) ** 2
            + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        )
        return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    @staticmethod
    def _compute_dhash(frame: np.ndarray) -> np.ndarray:
        """64-bit difference hash (robust against brightness/exposure shifts)."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
        return (small[:, 1:] > small[:, :-1]).reshape(-1)

    @staticmethod
    def _compute_hsv_hist(image: np.ndarray) -> np.ndarray:
        """Normalized 2D Hue-Saturation histogram (robust against drone hover/pan jitter)."""
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
        cv2.normalize(hist, hist, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)
        return hist.astype(np.float32)

    def _compute_visual_signature(
        self, frame: np.ndarray, bbox: list[int] | None
    ) -> dict[str, Any]:
        h, w = frame.shape[:2]
        crop_hist = None
        if bbox and len(bbox) == 4:
            x1, y1, x2, y2 = [int(v) for v in bbox]
            x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
            x2, y2 = max(0, min(w, x2)), max(0, min(h, y2))
            if (x2 - x1) >= 24 and (y2 - y1) >= 24:
                crop_hist = self._compute_hsv_hist(frame[y1:y2, x1:x2])

        return {
            "dhash": self._compute_dhash(frame),
            "scene_hist": self._compute_hsv_hist(frame),
            "crop_hist": crop_hist,
        }

    def _find_nearby_pin_locked(
        self, det_class: str, lat: float, lon: float
    ) -> dict[str, Any] | None:
        """Return an existing pin of the same class within dedup_radius_m, or None."""
        cls_norm = det_class.strip().lower()
        for pin in self._pins:
            if str(pin.get("class", "")).strip().lower() != cls_norm:
                continue
            if pin.get("lat") is None or pin.get("lon") is None:
                continue
            dist = self._haversine_m(lat, lon, float(pin["lat"]), float(pin["lon"]))
            if dist < self.dedup_radius_m:
                return pin
        return None

    def _is_duplicate_case_locked(
        self,
        det_class: str,
        sig: dict[str, Any],
        gps: dict[str, Any] | None,
    ) -> bool:
        """Return True if this disaster was already captured nearby or visually matches a previous capture."""
        if gps and gps.get("lat") is not None and gps.get("lon") is not None:
            if (
                self._find_nearby_pin_locked(
                    det_class, float(gps["lat"]), float(gps["lon"])
                )
                is not None
            ):
                return True

        for prev in self._seen_signatures.get(det_class, []):
            hamming = int(np.count_nonzero(sig["dhash"] != prev["dhash"]))
            if hamming <= self.dhash_max_hamming:
                return True

            scene_corr = float(
                cv2.compareHist(sig["scene_hist"], prev["scene_hist"], cv2.HISTCMP_CORREL)
            )
            if scene_corr >= self.hist_corr_threshold:
                return True

            if sig.get("crop_hist") is not None and prev.get("crop_hist") is not None:
                crop_corr = float(
                    cv2.compareHist(sig["crop_hist"], prev["crop_hist"], cv2.HISTCMP_CORREL)
                )
                if crop_corr >= self.crop_hist_corr_threshold and scene_corr >= 0.65:
                    return True

        return False

    @staticmethod
    def _render_no_signal_frame() -> np.ndarray:
        """Clean offline status frame (no synthetic imagery)."""
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[:] = (23, 15, 11)  # Deep slate BGR

        title = "NO DJI RTMP STREAM CONNECTED"
        subtitle = "Start DJI RTMP broadcast to rtmp://<LAPTOP_IP>:1935/live/drone"

        (tw, _th), _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_SIMPLEX, 1.05, 2)
        (sw, _sh), _ = cv2.getTextSize(subtitle, cv2.FONT_HERSHEY_SIMPLEX, 0.62, 1)

        cv2.putText(
            frame,
            title,
            ((1280 - tw) // 2, 345),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.05,
            (148, 163, 184),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            frame,
            subtitle,
            ((1280 - sw) // 2, 390),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            (100, 116, 139),
            1,
            cv2.LINE_AA,
        )
        return frame

    def start(self) -> None:
        """Start background RTMP reader and AI inference threads."""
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
        self._stop_recording()
        with self._lock:
            self._finalize_stream_session_locked()

    def _finalize_stream_session_locked(self) -> None:
        if self._stream_start_ts is not None:
            self._total_stream_seconds += max(0.0, time.time() - self._stream_start_ts)
            self._stream_start_ts = None
        self.rtmp_live = False
        self.fps = 0.0
        self._raw_frame = None
        self._raw_frame_id = 0
        self._last_processed_frame_id = -1
        self._annotated_frame = None
        self._latest_detections = []
        self._class_streaks.clear()

    def _rtmp_reader_loop(self) -> None:
        """Continuously read live RTMP frames into a single-slot low-latency buffer."""
        while not self._stop_event.is_set():
            cap = cv2.VideoCapture(self.rtmp_url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                self._stop_recording()
                with self._lock:
                    self._finalize_stream_session_locked()
                self._stop_event.wait(1.0)
                continue

            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            frame_counter = 0
            fps_window_start = time.time()
            connected = False

            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                now = time.time()
                if not connected:
                    connected = True
                    fps_window_start = now
                    with self._lock:
                        self.rtmp_live = True
                        self._stream_start_ts = now

                frame_counter += 1
                elapsed = now - fps_window_start
                if elapsed >= 1.0:
                    measured_fps = round(frame_counter / elapsed, 1)
                    frame_counter = 0
                    fps_window_start = now
                else:
                    measured_fps = None

                with self._lock:
                    self._raw_frame = frame
                    self._raw_frame_id += 1
                    if measured_fps is not None:
                        self.fps = measured_fps

            cap.release()
            self._stop_recording()
            with self._lock:
                self._finalize_stream_session_locked()
            self._stop_event.wait(1.0)

    def _processing_loop(self) -> None:
        """Run AI inference on each newest frame and lock masks directly onto that exact frame."""
        while not self._stop_event.is_set():
            with self._lock:
                live = self.rtmp_live
                frame_id = self._raw_frame_id
                has_new = (
                    live
                    and self._raw_frame is not None
                    and frame_id != self._last_processed_frame_id
                )
                raw = self._raw_frame.copy() if has_new else None

            if not live or raw is None:
                self._stop_event.wait(0.01)
                continue

            detections = self.yolo.infer(raw) if self.yolo.model_loaded else []
            annotated = (
                self.yolo.draw_detections(raw, detections) if detections else raw.copy()
            )

            with self._lock:
                if not self.rtmp_live:
                    continue
                self._last_processed_frame_id = frame_id
                self._latest_detections = detections
                self._annotated_frame = annotated

            self._handle_auto_capture(raw, annotated, detections)

    # ------------------------------------------------------------------
    # Pixel-Locked Display & Wall-Clock Paced 1.0x Video Recorder
    # ------------------------------------------------------------------
    def _get_display_frame_locked(self, boxes: bool = True) -> np.ndarray | None:
        """Return the frame pixel-locked to its own AI mask/boxes so overlays never float."""
        if not self.rtmp_live or self._raw_frame is None:
            return None
        if boxes and self.yolo.model_loaded and self._annotated_frame is not None:
            return self._annotated_frame.copy()
        return self._raw_frame.copy()

    def _recording_loop(self) -> None:
        """Write pixel-locked frames at fixed wall-clock 1.0x FPS so saved MP4 plays at normal speed."""
        target_fps = self._active_record_fps
        frame_interval = 1.0 / target_fps
        start_perf = time.perf_counter()
        frames_written = 0

        while not self._record_stop_event.is_set() and not self._stop_event.is_set():
            with self._lock:
                frame_out = self._get_display_frame_locked(boxes=True)

            if frame_out is not None:
                with self._record_lock:
                    writer = self._video_writer
                    target_size = self._record_size
                    if self.is_recording and writer is not None and target_size is not None:
                        if (frame_out.shape[1], frame_out.shape[0]) != target_size:
                            frame_out = cv2.resize(frame_out, target_size)

                        elapsed = time.perf_counter() - start_perf
                        expected = max(frames_written + 1, int(elapsed * target_fps) + 1)
                        repeat_count = min(3, max(1, expected - frames_written))
                        for _ in range(repeat_count):
                            writer.write(frame_out)
                            frames_written += 1

            next_tick = start_perf + (frames_written * frame_interval)
            sleep_for = next_tick - time.perf_counter()
            if sleep_for > 0:
                self._record_stop_event.wait(sleep_for)

    def _stop_recording(self) -> str | None:
        """Stop the 1.0x recorder thread and release the VideoWriter safely."""
        self._record_stop_event.set()
        thread = self._record_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._record_thread = None

        with self._record_lock:
            stopped_file = self._current_video_file
            if self._video_writer is not None:
                self._video_writer.release()
                self._video_writer = None
            self.is_recording = False
            self._current_video_file = None
            self._record_size = None
            return stopped_file

    def update_drone_gps(
        self,
        lat: float,
        lon: float,
        alt: float | None = None,
        heading: float | None = None,
        speed: float | None = None,
        drone_battery_pct: float | None = None,
    ) -> dict[str, Any]:
        """Store fallback drone GPS telemetry when no external TelemetryManager is attached."""
        now = time.time()
        payload = {
            "lat": round(float(lat), 7),
            "lon": round(float(lon), 7),
            "alt": round(float(alt), 2) if alt is not None else None,
            "heading": round(float(heading), 1) if heading is not None else None,
            "speed": round(float(speed), 2) if speed is not None else None,
            "drone_battery_pct": (
                round(float(drone_battery_pct), 1)
                if drone_battery_pct is not None
                else None
            ),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._drone_gps = payload
            self._drone_gps_ts = now
        return payload

    def get_drone_gps_status(self) -> tuple[bool, dict[str, Any] | None]:
        """Return (gps_connected, gps_payload). Uses TelemetryManager if wired."""
        with self._lock:
            gps = self._current_gps_locked()
            return (gps is not None), gps

    def _current_gps_locked(self) -> dict[str, Any] | None:
        if self._gps_provider is not None:
            try:
                gps = self._gps_provider()
                return dict(gps) if gps else None
            except Exception:
                return None

        if self._drone_gps is None or self._drone_gps_ts is None:
            return None
        if (time.time() - self._drone_gps_ts) > GPS_STALE_TIMEOUT_SEC:
            return None
        return dict(self._drone_gps)

    def _next_auto_filename_locked(self) -> str:
        self._auto_seq = max(self._auto_seq, self._compute_max_auto_seq(self._index_items)) + 1
        return f"AUTO_{self._auto_seq:04d}.jpg"

    def _handle_auto_capture(
        self,
        raw_frame: np.ndarray,
        annotated_frame: np.ndarray,
        detections: list[dict[str, Any]],
    ) -> None:
        """Auto-capture strictly UNIQUE disaster detections with atomic 1:1 photo & pin creation."""
        now = time.time()
        best_by_class: dict[str, dict[str, Any]] = {}

        for det in detections:
            cls_name = str(det.get("class", "")).strip()
            if not cls_name or cls_name in AUTO_CAPTURE_EXCLUDED_CLASSES:
                continue
            conf = float(det.get("confidence") or 0.0)
            if conf < self.auto_conf_threshold:
                continue
            if (
                det.get("is_semantic")
                and float(det.get("coverage_pct") or 0.0) < self.min_semantic_coverage_pct
            ):
                continue

            prev = best_by_class.get(cls_name)
            score = (conf, float(det.get("coverage_pct") or 0.0))
            prev_score = (
                (
                    float(prev.get("confidence") or 0.0),
                    float(prev.get("coverage_pct") or 0.0),
                )
                if prev is not None
                else (-1.0, -1.0)
            )
            if score > prev_score:
                best_by_class[cls_name] = det

        present_classes = set(best_by_class.keys())
        for tracked_cls in list(self._class_streaks.keys()):
            if tracked_cls not in present_classes:
                self._class_streaks.pop(tracked_cls, None)

        confirmed_classes: dict[str, dict[str, Any]] = {}
        for cls_name, det in best_by_class.items():
            streak = self._class_streaks.get(cls_name, 0) + 1
            self._class_streaks[cls_name] = streak
            if streak >= self.min_confirm_frames:
                confirmed_classes[cls_name] = det

        if not confirmed_classes:
            return

        sigs_by_class = {
            cls_name: self._compute_visual_signature(raw_frame, det.get("bbox"))
            for cls_name, det in confirmed_classes.items()
        }

        pending: list[tuple[Path, dict[str, Any], dict[str, Any]]] = []

        with self._lock:
            if not self.rtmp_live:
                return
            gps = self._current_gps_locked()
            auto_dir = self.auto_dir

            for cls_name, det in confirmed_classes.items():
                last_ts = self._last_auto_capture_ts.get(cls_name, 0.0)
                if now - last_ts < self.auto_cooldown_sec:
                    continue

                sig = sigs_by_class[cls_name]
                if self._is_duplicate_case_locked(cls_name, sig, gps):
                    continue

                self._last_auto_capture_ts[cls_name] = now
                self._class_streaks[cls_name] = 0
                self._seen_signatures.setdefault(cls_name, []).append(sig)

                filename = self._next_auto_filename_locked()
                out_path = auto_dir / filename
                ts_iso = datetime.now().isoformat(timespec="seconds")
                time_label = datetime.now().strftime("%H:%M:%S")
                pin_id = f"pin_{int(now * 1000)}_{self._auto_seq}"

                record = {
                    "pin_id": pin_id,
                    "filename": filename,
                    "url": f"/captures/auto/{filename}",
                    "class": cls_name,
                    "raw_class": det.get("raw_class", cls_name),
                    "confidence": det.get("confidence", 1.0),
                    "coverage_pct": det.get("coverage_pct"),
                    "is_semantic": bool(det.get("is_semantic", False)),
                    "timestamp": ts_iso,
                    "time_label": time_label,
                    "bbox": det.get("bbox"),
                    "bbox_norm": det.get("bbox_norm"),
                    "detections": detections,
                    "lat": gps["lat"] if gps else None,
                    "lon": gps["lon"] if gps else None,
                    "alt": gps.get("alt") if gps else None,
                    "source": "auto",
                }

                pin = {
                    "id": pin_id,
                    "class": cls_name,
                    "confidence": det.get("confidence", 1.0),
                    "coverage_pct": det.get("coverage_pct"),
                    "timestamp": ts_iso,
                    "source": "auto",
                    "lat": gps["lat"] if gps else None,
                    "lon": gps["lon"] if gps else None,
                    "alt": gps.get("alt") if gps else None,
                    "gps_pending": gps is None,
                    "photo": filename,
                }

                self._index_items.insert(0, record)
                self._pins.append(pin)
                pending.append((out_path, record, pin))

            if pending:
                self._save_json(self.index_path, self._index_items)
                self._save_json(self.pins_path, self._pins)

        if not pending:
            return

        for out_path, record, _pin in pending:
            cv2.imwrite(str(out_path), annotated_frame)
            self._save_json(out_path.with_suffix(".json"), record)

    def get_jpeg_frame(self, boxes: bool = True, scale: float = 1.0) -> bytes:
        """Return JPEG-encoded pixel-locked frame, or offline status frame."""
        with self._lock:
            out = self._get_display_frame_locked(boxes=boxes)

        if out is None:
            out = self._render_no_signal_frame()

        if scale != 1.0 and 0.2 <= scale <= 1.0:
            new_w = max(160, int(out.shape[1] * scale))
            new_h = max(90, int(out.shape[0] * scale))
            out = cv2.resize(out, (new_w, new_h), interpolation=cv2.INTER_AREA)

        ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        return buf.tobytes() if ok else b""

    def toggle_recording(self) -> dict[str, Any]:
        """Toggle 1.0x real-time MP4 video recording to the configured videos directory."""
        if self.is_recording:
            stopped_file = self._stop_recording()
            return {
                "status": "stopped",
                "recording": False,
                "filename": stopped_file,
            }

        with self._lock:
            if not self.rtmp_live or self._raw_frame is None:
                return {
                    "status": "error",
                    "recording": False,
                    "error": "No live DJI RTMP stream connected.",
                }
            h, w = self._raw_frame.shape[:2]
            videos_dir = self.videos_dir
            live_fps = self.fps

        chosen_fps = (
            max(15.0, min(25.0, float(live_fps)))
            if live_fps >= 10.0
            else self.record_fps
        )

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"DISLOCATE_{stamp}.mp4"
        out_path = videos_dir / filename
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(out_path), fourcc, chosen_fps, (w, h))
        if not writer.isOpened():
            return {
                "status": "error",
                "recording": False,
                "error": "Failed to initialize MP4 VideoWriter.",
            }

        with self._record_lock:
            self._video_writer = writer
            self._current_video_file = filename
            self._record_size = (w, h)
            self._active_record_fps = chosen_fps
            self.is_recording = True
            self._record_stop_event.clear()

        self._record_thread = threading.Thread(
            target=self._recording_loop, name="dislocate-recorder", daemon=True
        )
        self._record_thread.start()

        return {
            "status": "recording",
            "recording": True,
            "filename": filename,
            "fps": round(chosen_fps, 1),
            "saved_path": str(out_path),
            "url": f"/captures/videos/{filename}",
        }

    def get_stream_elapsed_seconds(self) -> int:
        """Return active DJI RTMP connection duration in seconds (0 when offline)."""
        with self._lock:
            if not self.rtmp_live or self._stream_start_ts is None:
                return 0
            return max(0, int(time.time() - self._stream_start_ts))

    def get_total_stream_seconds(self) -> int:
        """Return cumulative RTMP connection seconds across the session."""
        with self._lock:
            active = (
                max(0.0, time.time() - self._stream_start_ts)
                if (self.rtmp_live and self._stream_start_ts is not None)
                else 0.0
            )
            return int(self._total_stream_seconds + active)

    def get_stream_elapsed(self) -> str:
        """Return MM:SS (or HH:MM:SS) matching active DJI RTMP connection duration."""
        secs = self.get_stream_elapsed_seconds()
        hours, rem = divmod(secs, 3600)
        mins, sec = divmod(rem, 60)
        if hours > 0:
            return f"{hours}:{mins:02d}:{sec:02d}"
        return f"{mins:02d}:{sec:02d}"

    def get_gallery(
        self, category: str = "all", sort: str = "newest"
    ) -> list[dict[str, Any]]:
        """Return filtered and sorted AI auto-captured photos."""
        with self._lock:
            items = list(self._index_items)

        cat_norm = category.strip().lower()
        if cat_norm and cat_norm != "all":
            items = [i for i in items if i.get("class", "").lower() == cat_norm]

        if sort == "confidence":
            items.sort(
                key=lambda x: (
                    float(x.get("confidence") or 0.0),
                    float(x.get("coverage_pct") or 0.0),
                ),
                reverse=True,
            )
        else:
            items.sort(key=lambda x: str(x.get("timestamp", "")), reverse=True)
        return items

    def update_gallery_item_gps(
        self, filename: str, lat: float, lon: float, alt: float | None = None
    ) -> bool:
        """Backfill GPS coordinates in-place onto an auto-capture AND its linked 1:1 pin."""
        with self._lock:
            updated = False
            lat_r = round(float(lat), 7)
            lon_r = round(float(lon), 7)
            alt_r = round(float(alt), 2) if alt is not None else None

            for item in self._index_items:
                if item.get("filename") == filename:
                    item["lat"] = lat_r
                    item["lon"] = lon_r
                    if alt_r is not None:
                        item["alt"] = alt_r
                    self._save_json(self.index_path, self._index_items)

                    sidecar = (self.auto_dir / filename).with_suffix(".json")
                    if sidecar.exists():
                        self._save_json(sidecar, item)
                    updated = True
                    break

            if updated:
                for pin in self._pins:
                    if pin.get("photo") == filename:
                        pin["lat"] = lat_r
                        pin["lon"] = lon_r
                        if alt_r is not None:
                            pin["alt"] = alt_r
                        pin["gps_pending"] = False
                        self._save_json(self.pins_path, self._pins)
                        break

            return updated

    def get_pins(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._pins)

    def upsert_pin(self, pin: dict[str, Any]) -> dict[str, Any]:
        """Insert or update a pin by id."""
        with self._lock:
            pin_id = pin.get("id")
            for existing in self._pins:
                if pin_id and existing.get("id") == pin_id:
                    existing.update(pin)
                    self._save_json(self.pins_path, self._pins)
                    return dict(existing)

            self._pins.append(dict(pin))
            self._save_json(self.pins_path, self._pins)
            return dict(pin)

    def add_manual_pin(
        self,
        pin_class: str,
        lat: float,
        lon: float,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Add a manual disaster pin at real map coordinates."""
        with self._lock:
            idx = len(self._pins) + 1
            ts_iso = datetime.now().isoformat(timespec="seconds")
            pin = {
                "id": f"manual_{int(time.time() * 1000)}_{idx}",
                "class": pin_class.strip(),
                "confidence": 1.0,
                "timestamp": ts_iso,
                "source": "manual",
                "lat": round(float(lat), 7),
                "lon": round(float(lon), 7),
                "notes": (notes or "").strip(),
            }
            self._pins.append(pin)
            self._save_json(self.pins_path, self._pins)
            return pin

    def delete_pin(self, pin_id: str) -> bool:
        """Delete a pin; if it is an AI auto-pin, also remove its paired auto-capture to keep 1:1 count."""
        with self._lock:
            target = next((p for p in self._pins if p.get("id") == pin_id), None)
            if target is None:
                return False

            self._pins = [p for p in self._pins if p.get("id") != pin_id]
            self._save_json(self.pins_path, self._pins)

            if target.get("source") == "auto" and target.get("photo"):
                photo = str(target["photo"])
                self._index_items = [
                    i for i in self._index_items if i.get("filename") != photo
                ]
                self._save_json(self.index_path, self._index_items)
                img_path = self.auto_dir / photo
                img_path.unlink(missing_ok=True)
                img_path.with_suffix(".json").unlink(missing_ok=True)

            return True

    def get_counts(self) -> tuple[int, int, int]:
        """Return (auto_photo_count, pin_count, video_count)."""
        with self._lock:
            photo_count = len(self._index_items)
            pin_count = len(self._pins)
            video_count = (
                sum(1 for f in self.videos_dir.iterdir() if f.is_file())
                if self.videos_dir.exists()
                else 0
            )
            return photo_count, pin_count, video_count

    def purge_captures(self) -> dict[str, int]:
        """Delete all captured photos, videos, exports, metadata, and pins."""
        deleted_files = 0
        self._stop_recording()
        with self._lock:
            legacy_manual_dir = self.captures_dir / "manual"
            for folder in (
                self.auto_dir,
                legacy_manual_dir,
                self.videos_dir,
                self.exports_dir,
            ):
                if folder.exists():
                    for item in folder.iterdir():
                        if item.is_file():
                            item.unlink(missing_ok=True)
                            deleted_files += 1

            self._index_items = []
            self._pins = []
            self._auto_seq = 0
            self._last_auto_capture_ts.clear()
            self._class_streaks.clear()
            self._seen_signatures.clear()
            self._save_json(self.index_path, [])
            self._save_json(self.pins_path, [])

        return {"deleted_files": deleted_files}
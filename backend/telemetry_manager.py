"""Single-active-source GPS telemetry lock, flight log import, replay, and auto-pinning."""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from pydantic import BaseModel

VALID_SOURCES = {"msdk_v4", "phone_web", "replay"}
LOCK_STALE_TIMEOUT_SEC = 15.0

_SRT_LAT_RE = re.compile(r"\[latitude\s*:\s*([-+]?\d+(?:\.\d+)?)\]", re.IGNORECASE)
_SRT_LON_RE = re.compile(r"\[longitude\s*:\s*([-+]?\d+(?:\.\d+)?)\]", re.IGNORECASE)
_SRT_ALT_RE = re.compile(
    r"\[(?:rel_alt|abs_alt|altitude)\s*:\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE
)
_SRT_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?)")


class TelemetryGpsPayload(BaseModel):
    lat: float
    lon: float
    alt: Optional[float] = None
    heading: Optional[float] = None
    speed: Optional[float] = None
    drone_battery_pct: Optional[float] = None
    source: str = "msdk_v4"


class TelemetryReleasePayload(BaseModel):
    source: Optional[str] = None


class ReplayStartPayload(BaseModel):
    speed: float = 1.0


class TelemetryManager:
    """Enforces a strict single-active-source lock across MSDK V4, Phone Web GPS, and Log Replay."""

    def __init__(
        self,
        add_pin_cb: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        list_gallery_cb: Callable[[], list[dict[str, Any]]] | None = None,
        update_gallery_gps_cb: Callable[[str, float, float, float | None], bool] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._add_pin_cb = add_pin_cb
        self._list_gallery_cb = list_gallery_cb
        self._update_gallery_gps_cb = update_gallery_gps_cb

        # Active source lock state
        self._active_source: str | None = None
        self._drone_gps: dict[str, Any] | None = None
        self._last_update_ts: float | None = None

        # Imported track & replay state
        self._track_filename: str | None = None
        self._track_points: list[dict[str, Any]] = []
        self._replay_active = False
        self._replay_index = 0
        self._replay_stop_event = threading.Event()
        self._replay_thread: threading.Thread | None = None

    def _expire_if_stale_locked(self) -> None:
        """Expire live source lock only after LOCK_STALE_TIMEOUT_SEC of silence. Never expires active replay."""
        if self._active_source is None:
            return
        if self._active_source == "replay" and self._replay_active:
            return
        if self._last_update_ts is None:
            self._active_source = None
            self._drone_gps = None
            return
        if (time.time() - self._last_update_ts) > LOCK_STALE_TIMEOUT_SEC:
            self._active_source = None
            self._drone_gps = None
            self._last_update_ts = None

    def ingest_gps(self, payload: TelemetryGpsPayload) -> dict[str, Any]:
        """Accept GPS update only if no other source currently holds the lock."""
        src = (payload.source or "msdk_v4").strip().lower()
        if src not in {"msdk_v4", "phone_web"}:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid telemetry source '{src}'. Allowed: msdk_v4, phone_web.",
            )

        with self._lock:
            self._expire_if_stale_locked()

            if self._active_source is not None and self._active_source != src:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Telemetry locked by '{self._active_source}'. "
                        f"'{src}' is blocked until the active source is stopped or released in Settings."
                    ),
                )

            now = time.time()
            gps = {
                "lat": round(float(payload.lat), 7),
                "lon": round(float(payload.lon), 7),
                "alt": round(float(payload.alt), 2) if payload.alt is not None else None,
                "heading": round(float(payload.heading), 1) if payload.heading is not None else None,
                "speed": round(float(payload.speed), 2) if payload.speed is not None else None,
                "drone_battery_pct": (
                    round(float(payload.drone_battery_pct), 1)
                    if payload.drone_battery_pct is not None
                    else None
                ),
                "source": src,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            self._active_source = src
            self._drone_gps = gps
            self._last_update_ts = now

            return {
                "status": "accepted",
                "gps_connected": True,
                "active_source": self._active_source,
                "source_locked": True,
                "drone_gps": dict(gps),
            }

    def release_lock(self, requesting_source: str | None = None) -> dict[str, Any]:
        """Release the active source lock.

        If requesting_source is provided (e.g. from /phone-gps), only release when
        that exact source owns the lock so it can NEVER disconnect another source.
        If requesting_source is None (from GCS Settings), force-release any lock.
        """
        req_src = requesting_source.strip().lower() if requesting_source else None
        stop_replay_needed = False

        with self._lock:
            self._expire_if_stale_locked()

            if req_src is not None and self._active_source != req_src:
                return {
                    "status": "ignored",
                    "released": False,
                    "active_source": self._active_source,
                    "detail": f"Cannot release lock owned by '{self._active_source}'.",
                }

            if self._replay_active:
                stop_replay_needed = True

            self._active_source = None
            self._drone_gps = None
            self._last_update_ts = None

        if stop_replay_needed:
            self.stop_replay()

        return {
            "status": "released",
            "released": True,
            "active_source": None,
        }

    def get_status_fields(self) -> dict[str, Any]:
        """Return fields merged directly into /api/status and /api/telemetry/gps."""
        source_labels = {
            "msdk_v4": "MSDK V4 (P4 / Mini 2)",
            "phone_web": "Phone Web GPS",
            "replay": "Log Replay",
        }
        with self._lock:
            self._expire_if_stale_locked()
            connected = self._drone_gps is not None and self._active_source is not None
            src_key = self._active_source or "none"
            return {
                "gps_connected": connected,
                "drone_gps": dict(self._drone_gps) if connected else None,
                "active_source": self._active_source,
                "source_locked": self._active_source is not None,
                "telemetry_source": src_key,
                "telemetry_source_label": source_labels.get(src_key, "Disconnected"),
                "replay_active": self._replay_active,
                "replay_index": self._replay_index if self._replay_active else 0,
                "replay_total": len(self._track_points),
                "replay_progress": (
                    {"index": self._replay_index, "total": len(self._track_points)}
                    if self._replay_active
                    else None
                ),
                "track_loaded": len(self._track_points) > 0,
                "track_filename": self._track_filename,
                "track_point_count": len(self._track_points),
            }

    def get_track_summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "filename": self._track_filename,
                "point_count": len(self._track_points),
                "points": list(self._track_points),
                "replay_active": self._replay_active,
            }

    def clear_track(self) -> None:
        self.stop_replay()
        with self._lock:
            self._track_filename = None
            self._track_points = []
            self._replay_index = 0

    def import_track_bytes(self, filename: str, raw_bytes: bytes) -> dict[str, Any]:
        """Parse uploaded DJI .SRT, .CSV, or .JSON/.GEOJSON flight track."""
        text = raw_bytes.decode("utf-8", errors="ignore")
        ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
        points: list[dict[str, Any]] = []

        if ext == "srt":
            points = self._parse_srt(text)
        elif ext in {"json", "geojson"}:
            points = self._parse_json_track(text)
        else:
            points = self._parse_csv(text)

        if not points:
            raise HTTPException(
                status_code=400,
                detail="No valid GPS coordinates found in uploaded flight log.",
            )

        self.stop_replay()
        with self._lock:
            self._track_filename = filename
            self._track_points = points
            self._replay_index = 0

        return {
            "status": "imported",
            "filename": filename,
            "point_count": len(points),
            "points": points,
        }

    @staticmethod
    def _parse_csv(text: str) -> list[dict[str, Any]]:
        reader = csv.DictReader(io.StringIO(text))
        points: list[dict[str, Any]] = []
        for row in reader:
            norm = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
            lat_raw = norm.get("lat") or norm.get("latitude") or norm.get("osd.latitude")
            lon_raw = norm.get("lon") or norm.get("lng") or norm.get("longitude") or norm.get("osd.longitude")
            if not lat_raw or not lon_raw:
                continue
            try:
                lat = float(lat_raw)
                lon = float(lon_raw)
            except ValueError:
                continue
            if lat == 0.0 and lon == 0.0:
                continue
            alt_raw = norm.get("alt") or norm.get("altitude") or norm.get("osd.altitude")
            try:
                alt = round(float(alt_raw), 2) if alt_raw else None
            except ValueError:
                alt = None
            ts = norm.get("timestamp") or norm.get("time") or norm.get("datetime") or ""
            points.append({"lat": round(lat, 7), "lon": round(lon, 7), "alt": alt, "timestamp": ts})
        return points

    @staticmethod
    def _parse_srt(text: str) -> list[dict[str, Any]]:
        points: list[dict[str, Any]] = []
        blocks = re.split(r"\r?\n\r?\n+", text.strip())
        for block in blocks:
            lat_m = _SRT_LAT_RE.search(block)
            lon_m = _SRT_LON_RE.search(block)
            if not lat_m or not lon_m:
                continue
            lat = float(lat_m.group(1))
            lon = float(lon_m.group(1))
            if lat == 0.0 and lon == 0.0:
                continue
            alt_m = _SRT_ALT_RE.search(block)
            ts_m = _SRT_TIME_RE.search(block)
            points.append(
                {
                    "lat": round(lat, 7),
                    "lon": round(lon, 7),
                    "alt": round(float(alt_m.group(1)), 2) if alt_m else None,
                    "timestamp": ts_m.group(1) if ts_m else "",
                }
            )
        return points

    @staticmethod
    def _parse_json_track(text: str) -> list[dict[str, Any]]:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        raw_list = data.get("points") if isinstance(data, dict) else data
        if not isinstance(raw_list, list):
            return []
        points: list[dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            if "lat" in item and "lon" in item:
                points.append(
                    {
                        "lat": round(float(item["lat"]), 7),
                        "lon": round(float(item["lon"]), 7),
                        "alt": round(float(item["alt"]), 2) if item.get("alt") is not None else None,
                        "timestamp": str(item.get("timestamp", "")),
                    }
                )
        return points

    def start_replay(self, speed: float = 1.0) -> dict[str, Any]:
        speed = max(0.25, min(10.0, float(speed)))
        with self._lock:
            self._expire_if_stale_locked()
            if not self._track_points:
                raise HTTPException(status_code=400, detail="No flight log loaded to replay.")
            if self._active_source is not None and self._active_source != "replay":
                raise HTTPException(
                    status_code=409,
                    detail=f"Cannot start replay while '{self._active_source}' holds the telemetry lock.",
                )
            self._active_source = "replay"
            self._replay_active = True
            self._replay_index = 0
            self._replay_stop_event.clear()

        self._replay_thread = threading.Thread(
            target=self._replay_loop, args=(speed,), name="telemetry-replay", daemon=True
        )
        self._replay_thread.start()
        return {"status": "replaying", "active_source": "replay", "point_count": len(self._track_points)}

    def stop_replay(self) -> dict[str, Any]:
        self._replay_stop_event.set()
        with self._lock:
            self._replay_active = False
            if self._active_source == "replay":
                self._active_source = None
                self._drone_gps = None
                self._last_update_ts = None
        return {"status": "stopped", "replay_active": False}

    def _replay_loop(self, speed: float) -> None:
        interval = max(0.1, 1.0 / speed)
        while not self._replay_stop_event.is_set():
            with self._lock:
                if not self._replay_active or self._active_source != "replay":
                    break
                if self._replay_index >= len(self._track_points):
                    self._replay_active = False
                    self._active_source = None
                    self._drone_gps = None
                    self._last_update_ts = None
                    break
                pt = self._track_points[self._replay_index]
                self._replay_index += 1
                self._drone_gps = {
                    "lat": pt["lat"],
                    "lon": pt["lon"],
                    "alt": pt.get("alt"),
                    "heading": None,
                    "speed": None,
                    "drone_battery_pct": None,
                    "source": "replay",
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
                self._last_update_ts = time.time()

            self._replay_stop_event.wait(interval)

    def auto_pin_from_track(self) -> dict[str, Any]:
        """Backfill un-geotagged gallery photos using imported track points."""
        with self._lock:
            points = list(self._track_points)
        if not points:
            raise HTTPException(status_code=400, detail="Import a flight log first.")
        if not self._list_gallery_cb or not self._update_gallery_gps_cb or not self._add_pin_cb:
            return {"status": "ok", "updated": 0}

        gallery = self._list_gallery_cb()
        updated = 0
        for idx, item in enumerate(gallery):
            if item.get("lat") is not None and item.get("lon") is not None:
                continue
            pt = points[min(idx, len(points) - 1)]
            filename = item.get("filename", "")
            if filename:
                self._update_gallery_gps_cb(filename, pt["lat"], pt["lon"], pt.get("alt"))
                self._add_pin_cb(
                    {
                        "id": f"track_pin_{filename}",
                        "class": item.get("class", "Manual Capture"),
                        "confidence": item.get("confidence") or 1.0,
                        "timestamp": item.get("timestamp") or datetime.now().isoformat(timespec="seconds"),
                        "source": "track_sync",
                        "lat": pt["lat"],
                        "lon": pt["lon"],
                        "alt": pt.get("alt"),
                        "photo": filename,
                    }
                )
                updated += 1

        return {"status": "synced", "updated": updated}


def register_telemetry_routes(app: FastAPI, manager: TelemetryManager) -> None:
    """Attach all telemetry lock, log import, replay, and auto-pin routes to FastAPI."""

    @app.post("/api/telemetry/gps")
    async def api_post_telemetry_gps(payload: TelemetryGpsPayload) -> dict:
        return manager.ingest_gps(payload)

    @app.post("/api/telemetry/release")
    async def api_release_telemetry(
        source: Optional[str] = Query(default=None),
        payload: Optional[TelemetryReleasePayload] = None,
    ) -> dict:
        req_source = source or (payload.source if payload else None)
        return manager.release_lock(requesting_source=req_source)

    @app.get("/api/telemetry/track")
    async def api_get_track() -> dict:
        return manager.get_track_summary()

    @app.post("/api/telemetry/import")
    async def api_import_track(file: UploadFile = File(...)) -> dict:
        raw = await file.read()
        return manager.import_track_bytes(file.filename or "track.csv", raw)

    @app.post("/api/telemetry/replay/start")
    async def api_replay_start(payload: Optional[ReplayStartPayload] = None) -> dict:
        speed = payload.speed if payload else 1.0
        return manager.start_replay(speed=speed)

    @app.post("/api/telemetry/replay/stop")
    async def api_replay_stop() -> dict:
        return manager.stop_replay()

    @app.post("/api/telemetry/auto-pin")
    async def api_auto_pin() -> dict:
        return manager.auto_pin_from_track()
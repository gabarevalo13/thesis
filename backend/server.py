"""FastAPI server for DISLOCATE local Ground Control Station."""

from __future__ import annotations

import csv
import io
import json
import os
import socket
import time
import zipfile
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

import psutil
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from stream_manager import StreamManager
from telemetry_manager import TelemetryManager, register_telemetry_routes
from yolo_engine import YoloEngine

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ without external dependencies."""
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


_load_dotenv(BASE_DIR / ".env")


def _resolve_project_path(raw_path: str, fallback: Path) -> Path:
    if not raw_path.strip():
        return fallback
    p = Path(raw_path.strip()).expanduser()
    return p if p.is_absolute() else (BASE_DIR / p)


FRONTEND_DIR = BASE_DIR / "frontend"
DEFAULT_CAPTURES_DIR = _resolve_project_path(
    os.getenv("DISLOCATE_CAPTURES_DIR", ""), BASE_DIR / "captures"
)
MODELS_DIR = BASE_DIR / "models"
SETTINGS_FILE = BASE_DIR / "settings.json"

MODEL_PATH = _resolve_project_path(
    os.getenv("DISLOCATE_MODEL_PATH", ""), MODELS_DIR / "yolo26n_dislocate.pt"
)
RTMP_LOCAL_URL = os.getenv("DISLOCATE_RTMP_URL", "rtmp://127.0.0.1:1935/live/drone")


def load_settings() -> dict:
    defaults = {"capture_dir": str(DEFAULT_CAPTURES_DIR)}
    if not SETTINGS_FILE.exists():
        return defaults
    try:
        with SETTINGS_FILE.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            defaults.update(data)
    except Exception:
        pass
    return defaults


def save_settings(data: dict) -> None:
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    tmp.replace(SETTINGS_FILE)


def detect_local_ipv4() -> str:
    """Detect the laptop's active LAN / Windows Mobile Hotspot IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        for iface_addrs in psutil.net_if_addrs().values():
            for addr in iface_addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    if not addr.address.startswith("169.254."):
                        return addr.address
    except Exception:
        pass

    return "127.0.0.1"


def read_host_battery() -> dict:
    """Read actual device/laptop battery via psutil (no synthetic fallback)."""
    try:
        batt = psutil.sensors_battery()
        if batt is None:
            return {
                "battery_available": False,
                "battery_percent": None,
                "battery_plugged": None,
            }
        return {
            "battery_available": True,
            "battery_percent": round(float(batt.percent), 1),
            "battery_plugged": bool(batt.power_plugged),
        }
    except Exception:
        return {
            "battery_available": False,
            "battery_percent": None,
            "battery_plugged": None,
        }


app_settings = load_settings()
initial_captures_dir = Path(app_settings.get("capture_dir", str(DEFAULT_CAPTURES_DIR)))

yolo_engine = YoloEngine(model_path=MODEL_PATH, conf_threshold=0.35)
stream_manager = StreamManager(
    rtmp_url=RTMP_LOCAL_URL,
    captures_dir=initial_captures_dir,
    yolo_engine=yolo_engine,
    auto_conf_threshold=0.75,
    auto_cooldown_sec=12.0,
)

# Single-active-source telemetry manager (MSDK V4 | Phone Web GPS | Neo/DJI Log Replay)
telemetry_manager = TelemetryManager(
    add_pin_cb=stream_manager.upsert_pin,
    list_gallery_cb=lambda: stream_manager.get_gallery(category="all", sort="newest"),
    update_gallery_gps_cb=stream_manager.update_gallery_item_gps,
)
stream_manager.set_gps_provider(
    lambda: telemetry_manager.get_status_fields()["drone_gps"]
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stream_manager.start()
    yield
    telemetry_manager.stop_replay()
    stream_manager.stop()


app = FastAPI(title="DISLOCATE Local GCS", lifespan=lifespan)

# Register telemetry lock, log import, replay, and auto-pin routes
register_telemetry_routes(app, telemetry_manager)

# Static mounts (guarded so missing assets folder never crashes startup)
ASSETS_DIR = FRONTEND_DIR / "assets"
if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")
app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")

CSS_DIR = FRONTEND_DIR / "css"
FONTS_DIR = FRONTEND_DIR / "fonts"
CSS_DIR.mkdir(parents=True, exist_ok=True)
FONTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/css", StaticFiles(directory=str(CSS_DIR)), name="css")
app.mount("/fonts", StaticFiles(directory=str(FONTS_DIR)), name="fonts")


VENDOR_DIR = FRONTEND_DIR / "vendor"
TILES_DIR = FRONTEND_DIR / "tiles"
DATA_DIR = FRONTEND_DIR / "data"
for _d in (VENDOR_DIR, TILES_DIR, DATA_DIR):
    _d.mkdir(parents=True, exist_ok=True)

app.mount("/vendor", StaticFiles(directory=str(VENDOR_DIR)), name="vendor")
app.mount("/tiles", StaticFiles(directory=str(TILES_DIR)), name="tiles")
app.mount("/data", StaticFiles(directory=str(DATA_DIR)), name="data")


# Dynamic capture file serving (supports changing capture_dir in Settings at runtime)
@app.get("/captures/{subpath:path}")
async def serve_capture_file(subpath: str) -> FileResponse:
    base = stream_manager.captures_dir.resolve()
    target = (base / subpath).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise HTTPException(status_code=403, detail="Invalid capture path.")
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Capture file not found.")
    return FileResponse(str(target))


# HTML page routes — default startup tab is Settings
@app.get("/")
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/settings")


@app.get("/settings")
async def page_settings() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "settings" / "index.html"))


@app.get("/ai-capture")
async def page_ai_capture() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "ai-capture" / "index.html"))


@app.get("/map")
async def page_map() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "map" / "index.html"))


@app.get("/gallery")
async def page_gallery() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "gallery" / "index.html"))


@app.get("/phone-gps")
async def page_phone_gps() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "phone-gps" / "index.html"))


# MJPEG live video stream
def _mjpeg_generator(boxes: bool, scale: float):
    while True:
        jpeg = stream_manager.get_jpeg_frame(boxes=boxes, scale=scale)
        if jpeg:
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            )
        time.sleep(0.04)


@app.get("/api/stream/video")
async def api_stream_video(
    boxes: int = Query(default=1),
    scale: float = Query(default=1.0, ge=0.2, le=1.0),
) -> StreamingResponse:
    return StreamingResponse(
        _mjpeg_generator(boxes=(boxes != 0), scale=scale),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@app.get("/api/health")
async def api_health() -> dict:
    return {
        "status": "ok",
        "ready": True,
        "model_loaded": yolo_engine.model_loaded,
    }


@app.get("/api/status")
async def api_status() -> dict:
    ip = detect_local_ipv4()
    model_info = yolo_engine.get_status()
    photo_count, pin_count, video_count = stream_manager.get_counts()
    battery = read_host_battery()
    telemetry_status = telemetry_manager.get_status_fields()

    return {
        "rtmp_live": stream_manager.rtmp_live,
        "fps": stream_manager.fps,
        "stream_elapsed": stream_manager.get_stream_elapsed(),
        "stream_elapsed_sec": stream_manager.get_stream_elapsed_seconds(),
        "hotspot_ip": ip,
        "rtmp_url": f"rtmp://{ip}:1935/live/drone",
        "recording": stream_manager.is_recording,
        "auto_capture_count": photo_count,
        "photo_count": photo_count,
        "video_count": video_count,
        "pin_count": pin_count,
        "capture_dir": str(stream_manager.captures_dir),
        **telemetry_status,
        **battery,
        **model_info,
    }


@app.get("/api/system/info")
async def api_system_info() -> dict:
    captures_root = stream_manager.captures_dir
    disk = psutil.disk_usage(str(captures_root))
    free_gb = round(disk.free / (1024 ** 3), 1)
    photo_count, pin_count, video_count = stream_manager.get_counts()
    model_info = yolo_engine.get_status()
    battery = read_host_battery()
    return {
        **model_info,
        **battery,
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_percent": psutil.virtual_memory().percent,
        "free_disk_gb": free_gb,
        "auto_capture_count": photo_count,
        "photo_count": photo_count,
        "video_count": video_count,
        "pin_count": pin_count,
        "capture_folder": str(captures_root),
    }


# Settings management
class SettingsUpdateRequest(BaseModel):
    capture_dir: str


@app.get("/api/settings")
async def api_get_settings() -> dict:
    return {
        "capture_dir": str(stream_manager.captures_dir),
        "default_capture_dir": str(DEFAULT_CAPTURES_DIR),
    }


@app.get("/api/config/public")
async def api_public_config() -> dict:
    return {
        "google_maps_api_key": os.getenv("GOOGLE_MAPS_JS_API_KEY", "").strip(),
    }


@app.post("/api/settings")
async def api_update_settings(payload: SettingsUpdateRequest) -> dict:
    raw_dir = payload.capture_dir.strip()
    if not raw_dir:
        raise HTTPException(status_code=400, detail="Capture directory cannot be empty.")
    try:
        updated_path = stream_manager.set_captures_dir(Path(raw_dir))
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Cannot access or create directory: {exc}"
        )

    app_settings["capture_dir"] = str(updated_path)
    save_settings(app_settings)
    return {
        "status": "saved",
        "capture_dir": str(updated_path),
    }


# Read current GPS telemetry & active source lock
@app.get("/api/telemetry/gps")
async def api_get_gps() -> dict:
    return telemetry_manager.get_status_fields()


# Record Video (manual photo capture removed; AI handles unique disaster captures)
@app.post("/api/capture/record/toggle")
async def api_toggle_record() -> dict:
    result = stream_manager.toggle_recording()
    if result.get("status") == "error":
        raise HTTPException(status_code=409, detail=result["error"])
    return result


@app.get("/api/gallery")
async def api_gallery(
    category: str = Query(default="all"),
    sort: str = Query(default="newest"),
) -> dict:
    items = stream_manager.get_gallery(category=category, sort=sort)
    all_items = stream_manager.get_gallery(category="all", sort="newest")
    return {
        "items": items,
        "filtered_count": len(items),
        "total_count": len(all_items),
    }


# Disaster Pins
class ManualPinRequest(BaseModel):
    pin_class: str
    lat: float
    lon: float
    notes: Optional[str] = None


@app.get("/api/detections/pins")
async def api_get_pins() -> dict:
    pins = stream_manager.get_pins()
    return {"pins": pins, "count": len(pins)}


@app.post("/api/detections/pins")
async def api_create_pin(payload: ManualPinRequest) -> dict:
    pin = stream_manager.add_manual_pin(
        pin_class=payload.pin_class,
        lat=payload.lat,
        lon=payload.lon,
        notes=payload.notes,
    )
    return {"pin": pin, "count": len(stream_manager.get_pins())}


@app.delete("/api/detections/pins/{pin_id}")
async def api_delete_pin(pin_id: str) -> dict:
    removed = stream_manager.delete_pin(pin_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Pin not found.")
    return {"status": "deleted", "id": pin_id, "count": len(stream_manager.get_pins())}


# Mission Export
@app.post("/api/mission/export")
async def api_export_mission() -> dict:
    captures_root = stream_manager.captures_dir
    exports_dir = captures_root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_name = f"dislocate_mission_{stamp}.zip"
    zip_path = exports_dir / zip_name

    pins = stream_manager.get_pins()
    gallery = stream_manager.get_gallery(category="all", sort="newest")
    photo_count, pin_count, video_count = stream_manager.get_counts()
    track_summary = telemetry_manager.get_track_summary()

    pins_csv_buf = io.StringIO()
    pins_writer = csv.DictWriter(
        pins_csv_buf,
        fieldnames=["id", "class", "confidence", "timestamp", "source", "lat", "lon", "alt", "notes"],
    )
    pins_writer.writeheader()
    for p in pins:
        pins_writer.writerow(
            {
                "id": p.get("id", ""),
                "class": p.get("class", ""),
                "confidence": p.get("confidence", ""),
                "timestamp": p.get("timestamp", ""),
                "source": p.get("source", ""),
                "lat": p.get("lat", ""),
                "lon": p.get("lon", ""),
                "alt": p.get("alt", ""),
                "notes": p.get("notes", ""),
            }
        )

    pins_geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [p["lon"], p["lat"]],
                },
                "properties": {
                    "id": p.get("id"),
                    "class": p.get("class"),
                    "confidence": p.get("confidence"),
                    "timestamp": p.get("timestamp"),
                    "source": p.get("source"),
                    "alt": p.get("alt"),
                    "notes": p.get("notes", ""),
                },
            }
            for p in pins
            if p.get("lat") is not None and p.get("lon") is not None
        ],
    }

    photos_csv_buf = io.StringIO()
    photos_writer = csv.DictWriter(
        photos_csv_buf,
        fieldnames=[
            "filename",
            "source",
            "class",
            "confidence",
            "timestamp",
            "lat",
            "lon",
            "alt",
            "bbox",
        ],
    )
    photos_writer.writeheader()
    for item in gallery:
        photos_writer.writerow(
            {
                "filename": item.get("filename", ""),
                "source": item.get("source", ""),
                "class": item.get("class", ""),
                "confidence": item.get("confidence", ""),
                "timestamp": item.get("timestamp", ""),
                "lat": item.get("lat", ""),
                "lon": item.get("lon", ""),
                "alt": item.get("alt", ""),
                "bbox": json.dumps(item.get("bbox")) if item.get("bbox") else "",
            }
        )

    pin_counts_by_class = dict(Counter(p.get("class", "Unknown") for p in pins))
    photo_counts_by_class = dict(Counter(g.get("class", "Unknown") for g in gallery))
    mission_stats = {
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "capture_directory": str(captures_root),
        "total_stream_seconds": stream_manager.get_total_stream_seconds(),
        "photo_count": photo_count,
        "video_count": video_count,
        "pin_count": pin_count,
        "pins_by_class": pin_counts_by_class,
        "photos_by_class": photo_counts_by_class,
        "imported_track_filename": track_summary.get("filename") or None,
        "imported_track_points": track_summary.get("point_count", 0),
        "ai_model": yolo_engine.get_status(),
    }

    captured_files = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mission_stats.json", json.dumps(mission_stats, indent=2))
        zf.writestr("pins.json", json.dumps(pins, indent=2))
        zf.writestr("pins.geojson", json.dumps(pins_geojson, indent=2))
        zf.writestr("pins.csv", pins_csv_buf.getvalue())
        zf.writestr("photos_metadata.json", json.dumps(gallery, indent=2))
        zf.writestr("photos_metadata.csv", photos_csv_buf.getvalue())

        if track_summary.get("points"):
            zf.writestr("imported_track.json", json.dumps(track_summary, indent=2))

        for sub in ("auto", "videos"):
            folder = captures_root / sub
            if folder.exists():
                for file_path in folder.iterdir():
                    if file_path.is_file():
                        zf.write(file_path, arcname=f"{sub}/{file_path.name}")
                        captured_files += 1

    return {
        "status": "exported",
        "filename": zip_name,
        "url": f"/captures/exports/{zip_name}",
        "saved_path": str(zip_path),
        "frame_count": len(gallery),
        "video_count": video_count,
        "pin_count": len(pins),
        "file_count": captured_files,
        "stats": mission_stats,
    }


# Purge Captures with Confirmation Guard
@app.delete("/api/mission/purge")
async def api_purge_mission(confirm: bool = Query(default=False)) -> dict:
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Purge requires explicit confirmation (?confirm=true).",
        )
    telemetry_manager.clear_track()
    result = stream_manager.purge_captures()
    return {
        "status": "purged",
        **result,
    }
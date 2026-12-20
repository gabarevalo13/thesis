"""FastAPI server for DISLOCATE local Ground Control Station."""

from __future__ import annotations

import csv
import io
import json
import socket
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

import psutil
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from stream_manager import StreamManager
from yolo_engine import YoloEngine

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
CAPTURES_DIR = BASE_DIR / "captures"
MODELS_DIR = BASE_DIR / "models"

MODEL_PATH = MODELS_DIR / "yolo26n_dislocate.pt"
RTMP_LOCAL_URL = "rtmp://127.0.0.1:1935/live/drone"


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

    # Fallback: inspect non-loopback IPv4 addresses via psutil
    try:
        for iface_addrs in psutil.net_if_addrs().values():
            for addr in iface_addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    if not addr.address.startswith("169.254."):
                        return addr.address
    except Exception:
        pass

    return "127.0.0.1"


yolo_engine = YoloEngine(model_path=MODEL_PATH, conf_threshold=0.70)
stream_manager = StreamManager(
    rtmp_url=RTMP_LOCAL_URL,
    assets_images_dir=FRONTEND_DIR / "assets" / "images",
    captures_dir=CAPTURES_DIR,
    yolo_engine=yolo_engine,
    auto_conf_threshold=0.75,
    auto_cooldown_sec=3.0,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stream_manager.start()
    yield
    stream_manager.stop()


app = FastAPI(title="DISLOCATE Local GCS", lifespan=lifespan)

# Static mounts
app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR / "assets")), name="assets")
app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")
CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/captures", StaticFiles(directory=str(CAPTURES_DIR)), name="captures")


# HTML page routes
@app.get("/")
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/ai-capture")


@app.get("/ai-capture")
async def page_ai_capture() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "ai-capture" / "index.html"))


@app.get("/map")
async def page_map() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "map" / "index.html"))


@app.get("/gallery")
async def page_gallery() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "gallery" / "index.html"))


@app.get("/settings")
async def page_settings() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "settings" / "index.html"))


# MJPEG live video stream
def _mjpeg_generator(boxes: bool, scale: float):
    while True:
        jpeg = stream_manager.get_jpeg_frame(boxes=boxes, scale=scale)
        if jpeg:
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            )
        time.sleep(0.05)


@app.get("/api/stream/video")
async def api_stream_video(
    boxes: int = Query(default=1),
    scale: float = Query(default=1.0, ge=0.2, le=1.0),
) -> StreamingResponse:
    return StreamingResponse(
        _mjpeg_generator(boxes=(boxes != 0), scale=scale),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@app.get("/api/status")
async def api_status() -> dict:
    ip = detect_local_ipv4()
    model_info = yolo_engine.get_status()
    auto_count, pin_count = stream_manager.get_counts()
    return {
        "rtmp_live": stream_manager.rtmp_live,
        "fps": stream_manager.fps,
        "stream_elapsed": stream_manager.get_stream_elapsed(),
        "hotspot_ip": ip,
        "rtmp_url": f"rtmp://{ip}:1935/live/drone",
        "recording": stream_manager.is_recording,
        "auto_capture_count": auto_count,
        "pin_count": pin_count,
        **model_info,
    }


@app.get("/api/system/info")
async def api_system_info() -> dict:
    disk = psutil.disk_usage(str(BASE_DIR))
    free_gb = round(disk.free / (1024 ** 3), 1)
    auto_count, pin_count = stream_manager.get_counts()
    model_info = yolo_engine.get_status()
    return {
        **model_info,
        "free_disk_gb": free_gb,
        "auto_capture_count": auto_count,
        "pin_count": pin_count,
        "capture_folder": "./captures/auto/",
    }


@app.post("/api/capture/photo")
async def api_capture_photo() -> dict:
    return stream_manager.capture_manual_photo()


@app.post("/api/capture/record/toggle")
async def api_toggle_record() -> dict:
    return stream_manager.toggle_recording()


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


class ManualPinRequest(BaseModel):
    pin_class: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    x_pct: Optional[float] = None
    y_pct: Optional[float] = None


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
        x_pct=payload.x_pct,
        y_pct=payload.y_pct,
    )
    return {"pin": pin, "count": len(stream_manager.get_pins())}


@app.post("/api/mission/export")
async def api_export_mission() -> dict:
    exports_dir = CAPTURES_DIR / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_name = f"dislocate_mission_{stamp}.zip"
    zip_path = exports_dir / zip_name

    pins = stream_manager.get_pins()
    gallery = stream_manager.get_gallery(category="all", sort="newest")

    csv_buf = io.StringIO()
    writer = csv.DictWriter(
        csv_buf,
        fieldnames=["id", "class", "confidence", "timestamp", "source", "lat", "lon"],
    )
    writer.writeheader()
    for p in pins:
        writer.writerow(
            {
                "id": p.get("id", ""),
                "class": p.get("class", ""),
                "confidence": p.get("confidence", ""),
                "timestamp": p.get("timestamp", ""),
                "source": p.get("source", ""),
                "lat": p.get("lat", ""),
                "lon": p.get("lon", ""),
            }
        )

    captured_files = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pins.json", json.dumps(pins, indent=2))
        zf.writestr("pins.csv", csv_buf.getvalue())
        zf.writestr("gallery_index.json", json.dumps(gallery, indent=2))

        for sub in ("auto", "manual", "videos"):
            folder = CAPTURES_DIR / sub
            if folder.exists():
                for file_path in folder.iterdir():
                    if file_path.is_file():
                        zf.write(file_path, arcname=f"{sub}/{file_path.name}")
                        captured_files += 1

    return {
        "status": "exported",
        "filename": zip_name,
        "url": f"/captures/exports/{zip_name}",
        "relative_path": f"./captures/exports/{zip_name}",
        "frame_count": len(gallery),
        "pin_count": len(pins),
        "file_count": captured_files,
    }


@app.delete("/api/mission/purge")
async def api_purge_mission() -> dict:
    result = stream_manager.purge_captures()
    return {
        "status": "purged",
        **result,
    }

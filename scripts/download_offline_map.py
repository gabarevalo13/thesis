"""Download local Leaflet.js assets and offline map tiles for Subic Ilaya, Batangas."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
VENDOR_DIR = FRONTEND_DIR / "vendor" / "leaflet"
TILES_DIR = FRONTEND_DIR / "tiles"
DATA_DIR = FRONTEND_DIR / "data"

# Fallback bounding box from subic_ilaya_boundary.geojson (Agoncillo, Batangas)
DEFAULT_BBOX = (120.9315, 13.9492, 120.9665, 13.9821)  # (min_lon, min_lat, max_lon, max_lat)

LEAFLET_FILES = {
    "leaflet.css": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
    "leaflet.js": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
    "images/marker-icon.png": "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png",
    "images/marker-icon-2x.png": "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png",
    "images/marker-shadow.png": "https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png",
    "images/layers.png": "https://unpkg.com/leaflet@1.9.4/dist/images/layers.png",
    "images/layers-2x.png": "https://unpkg.com/leaflet@1.9.4/dist/images/layers-2x.png",
}

TILE_LAYERS = {
    "satellite": {
        "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "ext": "jpg",
        "workers": 8,
        "delay": 0.0,
    },
    "street": {
        "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "ext": "png",
        "workers": 2,  # Respect OSM tile usage policy
        "delay": 0.08,
    },
}

USER_AGENT = "DISLOCATE-GCS-OfflineMap/1.0 (Local Disaster Response Ground Control)"


def _fetch(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_leaflet() -> None:
    print("[LEAFLET] Downloading Leaflet 1.9.4 locally...")
    for rel_path, url in LEAFLET_FILES.items():
        target = VENDOR_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size > 0:
            continue
        target.write_bytes(_fetch(url))
    print(f"[LEAFLET] Ready in {VENDOR_DIR}")


def find_and_stage_geojson() -> tuple[float, float, float, float]:
    """Locate subic_ilaya_boundary.geojson, copy to frontend/data/, and return its padded bbox."""
    candidates = [
        DATA_DIR / "subic_ilaya_boundary.geojson",
        BASE_DIR / "subic_ilaya_boundary.geojson",
        BASE_DIR / "backend" / "subic_ilaya_boundary.geojson",
        FRONTEND_DIR / "subic_ilaya_boundary.geojson",
    ]
    geojson_path = next((p for p in candidates if p.exists()), None)
    if geojson_path is None:
        print("[GEOJSON] subic_ilaya_boundary.geojson not found; using default Subic Ilaya bbox.")
        return DEFAULT_BBOX

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    staged = DATA_DIR / "subic_ilaya_boundary.geojson"
    if geojson_path.resolve() != staged.resolve():
        staged.write_bytes(geojson_path.read_bytes())
        print(f"[GEOJSON] Copied boundary to {staged}")

    try:
        data = json.loads(staged.read_text(encoding="utf-8"))
        lons: list[float] = []
        lats: list[float] = []

        def _walk(coords):
            if isinstance(coords, (list, tuple)) and len(coords) >= 2 and isinstance(coords[0], (int, float)):
                lons.append(float(coords[0]))
                lats.append(float(coords[1]))
            elif isinstance(coords, (list, tuple)):
                for item in coords:
                    _walk(item)

        for feat in data.get("features", []):
            _walk(feat.get("geometry", {}).get("coordinates", []))

        if lons and lats:
            return (min(lons), min(lats), max(lons), max(lats))
    except Exception as exc:
        print(f"[GEOJSON WARN] Could not parse bbox ({exc}); using default.")
    return DEFAULT_BBOX


def deg2num(lat_deg: float, lon_deg: float, zoom: int) -> tuple[int, int]:
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return xtile, ytile


def build_tile_list(
    bbox: tuple[float, float, float, float],
    min_zoom: int,
    max_zoom: int,
    pad_deg: float = 0.008,
) -> list[tuple[int, int, int]]:
    min_lon, min_lat, max_lon, max_lat = bbox
    min_lon -= pad_deg
    max_lon += pad_deg
    min_lat -= pad_deg
    max_lat += pad_deg

    tiles: list[tuple[int, int, int]] = []
    for z in range(min_zoom, max_zoom + 1):
        x_min, y_max = deg2num(min_lat, min_lon, z)
        x_max, y_min = deg2num(max_lat, max_lon, z)
        for x in range(min(x_min, x_max), max(x_min, x_max) + 1):
            for y in range(min(y_min, y_max), max(y_min, y_max) + 1):
                tiles.append((z, x, y))
    return tiles


def download_layer(layer_name: str, tiles: list[tuple[int, int, int]]) -> None:
    cfg = TILE_LAYERS[layer_name]
    ext = cfg["ext"]
    url_tpl = cfg["url"]
    delay = float(cfg["delay"])
    workers = int(cfg["workers"])

    pending: list[tuple[int, int, int, Path]] = []
    for z, x, y in tiles:
        out_path = TILES_DIR / layer_name / str(z) / str(x) / f"{y}.{ext}"
        if not (out_path.exists() and out_path.stat().st_size > 0):
            pending.append((z, x, y, out_path))

    total = len(tiles)
    already = total - len(pending)
    print(f"[TILES:{layer_name}] Total={total}, Cached={already}, To download={len(pending)}")
    if not pending:
        return

    ok = 0
    failed = 0

    def _download_one(item: tuple[int, int, int, Path]) -> bool:
        z, x, y, out_path = item
        url = url_tpl.format(z=z, x=x, y=y)
        for attempt in range(3):
            try:
                data = _fetch(url, timeout=15.0)
                if data:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(data)
                    if delay > 0:
                        time.sleep(delay)
                    return True
            except Exception:
                time.sleep(0.4 * (attempt + 1))
        return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for i, success in enumerate(pool.map(_download_one, pending), start=1):
            if success:
                ok += 1
            else:
                failed += 1
            if i % 100 == 0 or i == len(pending):
                pct = (i / len(pending)) * 100.0
                print(f"  [{layer_name}] {i}/{len(pending)} ({pct:.1f}%) — ok={ok} fail={failed}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-download Leaflet + Subic Ilaya offline map tiles.")
    parser.add_argument("--min-zoom", type=int, default=13)
    parser.add_argument("--max-zoom", type=int, default=18, help="18 (~45MB/layer) or 19 (~180MB/layer)")
    parser.add_argument("--layers", type=str, default="satellite,street", help="Comma-separated: satellite,street")
    args = parser.parse_args()

    download_leaflet()
    bbox = find_and_stage_geojson()
    tiles = build_tile_list(bbox, args.min_zoom, args.max_zoom)
    print(f"[TILES] Subic Ilaya bbox={bbox}, zooms={args.min_zoom}..{args.max_zoom}, tiles/layer={len(tiles)}")

    for name in [s.strip().lower() for s in args.layers.split(",") if s.strip()]:
        if name not in TILE_LAYERS:
            print(f"[WARN] Unknown layer '{name}', skipping.")
            continue
        download_layer(name, tiles)

    print("[DONE] Offline Leaflet assets and Subic Ilaya map tiles are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
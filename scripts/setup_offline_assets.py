"""Offline asset builder (Tailwind Standalone CLI + Local Fonts/Icons) & backend readiness waiter."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
TOOLS_DIR = BASE_DIR / "tools"
TAILWIND_EXE = TOOLS_DIR / "tailwindcss.exe"
FRONTEND_DIR = BASE_DIR / "frontend"
CSS_DIR = FRONTEND_DIR / "css"
FONTS_DIR = FRONTEND_DIR / "fonts"

TAILWIND_V3_URL = (
    "https://github.com/tailwindlabs/tailwindcss/releases/download/"
    "v3.4.17/tailwindcss-windows-x64.exe"
)

FONT_STYLESHEETS = [
    "https://fonts.googleapis.com/css2?family=Alatsi&family=Instrument+Sans:wght@400;600;700&family=Red+Hat+Mono:wght@500&display=swap",
    "https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:wght,FILL@100..700,0..1&display=block",
]

# Modern Chrome User-Agent so Google Fonts returns compact .woff2 files
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)


def _fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": CHROME_UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def ensure_tailwind_cli() -> None:
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    if TAILWIND_EXE.exists() and TAILWIND_EXE.stat().st_size > 1_000_000:
        print(f"[OFFLINE] Found Tailwind Standalone CLI: {TAILWIND_EXE}")
        return
    print("[OFFLINE] Downloading Tailwind Standalone CLI v3.4.17 (Windows x64)...")
    data = _fetch_bytes(TAILWIND_V3_URL)
    TAILWIND_EXE.write_bytes(data)
    print(f"[OFFLINE] Saved {TAILWIND_EXE} ({len(data) / (1024 * 1024):.1f} MB)")


def bundle_local_fonts() -> None:
    CSS_DIR.mkdir(parents=True, exist_ok=True)
    FONTS_DIR.mkdir(parents=True, exist_ok=True)

    combined_css_parts: list[str] = []
    downloaded = 0

    for sheet_url in FONT_STYLESHEETS:
        print(f"[OFFLINE] Fetching font CSS: {sheet_url}")
        css_text = _fetch_bytes(sheet_url).decode("utf-8")

        def _replace_font_url(match: re.Match[str]) -> str:
            nonlocal downloaded
            font_url = match.group(1).strip("'\"")
            if not font_url.startswith("http"):
                return match.group(0)
            ext = ".woff2" if ".woff2" in font_url else (
                ".ttf" if ".ttf" in font_url else ".woff2"
            )
            digest = hashlib.sha1(font_url.encode("utf-8")).hexdigest()[:12]
            filename = f"font_{digest}{ext}"
            target = FONTS_DIR / filename
            if not target.exists():
                target.write_bytes(_fetch_bytes(font_url))
                downloaded += 1
            return f"url(/fonts/{filename})"

        localized = re.sub(r"url\(([^)]+)\)", _replace_font_url, css_text)
        combined_css_parts.append(localized)

    fonts_css = CSS_DIR / "fonts.css"
    fonts_css.write_text("\n\n".join(combined_css_parts), encoding="utf-8")
    print(f"[OFFLINE] Bundled local fonts ({downloaded} new files) -> {fonts_css}")


def compile_tailwind_css() -> None:
    input_css = CSS_DIR / "input.css"
    output_css = CSS_DIR / "dislocate.css"
    config_js = BASE_DIR / "tailwind.config.js"

    if not input_css.exists():
        raise FileNotFoundError(f"Missing {input_css}")
    if not config_js.exists():
        raise FileNotFoundError(f"Missing {config_js}")

    print("[OFFLINE] Compiling Tailwind CSS locally...")
    cmd = [
        str(TAILWIND_EXE),
        "-c",
        str(config_js),
        "-i",
        str(input_css),
        "-o",
        str(output_css),
        "--minify",
    ]
    subprocess.run(cmd, cwd=str(BASE_DIR), check=True)
    print(f"[OFFLINE] Compiled {output_css} ({output_css.stat().st_size / 1024:.1f} KB)")


def wait_for_backend_health(timeout_sec: float = 120.0) -> int:
    url = "http://127.0.0.1:8000/api/health"
    start = time.time()
    print("[WAIT] Waiting for DISLOCATE Backend & AI model to finish loading...", flush=True)
    while (time.time() - start) < timeout_sec:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    elapsed = time.time() - start
                    print(f"[READY] Backend is online ({elapsed:.1f}s). Launching browser...", flush=True)
                    return 0
        except Exception:
            pass
        time.sleep(0.5)
    print("[WARN] Timed out waiting for backend health check. Opening browser anyway...", flush=True)
    return 1


def main() -> int:
    args = set(sys.argv[1:])
    if "--wait-health" in args:
        return wait_for_backend_health()

    ensure_tailwind_cli()
    if "--css-only" not in args:
        bundle_local_fonts()
    compile_tailwind_css()
    print("[DONE] Offline CSS & local fonts are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
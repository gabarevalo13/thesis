/* DISLOCATE Local GCS Frontend Client */
(function () {
  "use strict";

  const PATH = window.location.pathname;
  let currentFilter = "All";
  let currentSort = "newest";
  let liveGalleryItems = [];

  // ---------------------------------------------------------------------------
  // 1. Real-Time Laptop Clock in Top Header (All Pages)
  // ---------------------------------------------------------------------------
  function updateHeaderClock() {
    const header = document.querySelector("header");
    if (!header) return;
    const timeEl = header.querySelector(".font-title.text-headline-md");
    const dateLabels = header.querySelectorAll(".flex.flex-col.leading-none .font-label.text-label-sm");
    if (!timeEl) return;

    const now = new Date();
    let hours = now.getHours();
    const mins = String(now.getMinutes()).padStart(2, "0");
    const ampm = hours >= 12 ? "PM" : "AM";
    hours = hours % 12 || 12;
    timeEl.textContent = `${hours}:${mins} ${ampm}`;

    if (dateLabels.length >= 2) {
      const days = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
      const months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
      dateLabels[0].textContent = days[now.getDay()];
      dateLabels[1].textContent = `${String(now.getDate()).padStart(2, "0")} ${months[now.getMonth()]}`;
    }
  }

  // ---------------------------------------------------------------------------
  // 2. Shared Status & Mini AI Feed Helpers
  // ---------------------------------------------------------------------------
  function wireMiniAiFeed() {
    if (PATH.startsWith("/ai-capture")) return;
    const miniLink = document.querySelector('a[href="/ai-capture"]');
    if (!miniLink) return;
    const img = miniLink.querySelector("img");
    if (img && !img.dataset.streamWired) {
      img.dataset.streamWired = "1";
      img.src = "/api/stream/video?boxes=1&scale=0.5";
      img.addEventListener("load", function () {
        // Hide static sample bounding-box divs inside mini preview once live stream renders
        const overlays = miniLink.querySelectorAll("div.border-2");
        overlays.forEach((el) => el.setAttribute("hidden", ""));
      });
    }
  }

  async function refreshStatus() {
    try {
      const res = await fetch("/api/status");
      if (!res.ok) return;
      const data = await res.json();

      // Update STREAM TIME labels across pages
      const streamTimeLabel = document.querySelector("section[aria-label='AI Capture Live Feed'] .font-mono.text-mono-md");
      if (streamTimeLabel && streamTimeLabel.textContent.includes("Stream Time:")) {
        streamTimeLabel.textContent = `Stream Time: ${data.stream_elapsed}`;
      }
      document.querySelectorAll(".font-display.text-display-md").forEach((el) => {
        el.textContent = data.stream_elapsed;
      });

      // AI Capture page updates
      if (PATH.startsWith("/ai-capture")) {
        const savedStatus = document.getElementById("saved-status");
        if (savedStatus) savedStatus.textContent = `${data.auto_capture_count} Frames`;

        const galleryCount = document.getElementById("gallery-count-label");
        if (galleryCount) galleryCount.textContent = `GALLERY (${data.auto_capture_count})`;

        const strip = document.querySelector("section[aria-label='AI Capture Live Feed'] .bottom-3.left-3");
        if (strip) {
          const spans = strip.querySelectorAll("span.font-mono");
          if (spans.length >= 2) {
            spans[0].textContent = data.model_mode || `${data.model_name || "YOLO26"} · ${data.model_file || "yolo26n_dislocate.pt"}`;
            const fpsText = data.rtmp_live ? `${data.fps} FPS` : "Standby";
            spans[1].textContent = `Conf ≥ ${(data.conf_threshold || 0.7).toFixed(2)} · ${fpsText}`;
          }
        }

        const recLabel = document.getElementById("record-label");
        const recBtn = document.getElementById("record-btn");
        if (recLabel && recBtn) {
          if (data.recording) {
            recLabel.textContent = "Stop Recording";
            recBtn.classList.add("border-collapsed");
          } else {
            recLabel.textContent = "Record Video";
            recBtn.classList.remove("border-collapsed");
          }
        }
      }

      // Settings page RTMP URL & status updates
      if (PATH.startsWith("/settings")) {
        const rtmpText = document.querySelector("section[aria-label*='Local Settings'] .bg-light-primary .font-mono");
        if (rtmpText && data.rtmp_url) {
          rtmpText.textContent = data.rtmp_url;
        }
        const liveBadge = document.querySelector("section[aria-label*='Local Settings'] .bg-light-primary span.font-label");
        if (liveBadge) {
          liveBadge.textContent = data.rtmp_live ? "Live" : "Standby";
        }
        const headerBadge = document.querySelector("section[aria-label*='Local Settings'] header span[role='status'] span.text-label-md");
        if (headerBadge) {
          headerBadge.textContent = data.rtmp_live ? "RTMP Active" : "RTMP Standby";
        }
        const galleryHeading = document.querySelector("aside h2");
        const allHeadings = document.querySelectorAll("aside h2");
        allHeadings.forEach((h) => {
          if (h.textContent.includes("AUTO-CAPTURED GALLERY")) {
            h.textContent = `AUTO-CAPTURED GALLERY (${data.auto_capture_count})`;
          }
        });
      }
    } catch (_err) {
      // Ignore transient polling errors
    }
  }

  // ---------------------------------------------------------------------------
  // 3. AI Capture Page Wiring
  // ---------------------------------------------------------------------------
  function initAiCapturePage() {
    const feedSection = document.querySelector("section[aria-label='AI Capture Live Feed']");
    if (!feedSection) return;
    const mainImg = feedSection.querySelector("img");
    const staticBoxes = document.getElementById("yolo-boxes");

    if (mainImg) {
      mainImg.src = "/api/stream/video?boxes=1";
      if (staticBoxes) {
        staticBoxes.setAttribute("hidden", "");
      }
    }

    window.toggleBoxes = function () {
      const checked = document.getElementById("hide-boxes-toggle")?.checked;
      if (mainImg) {
        mainImg.src = `/api/stream/video?boxes=${checked ? 0 : 1}&t=${Date.now()}`;
      }
      if (staticBoxes) {
        staticBoxes.setAttribute("hidden", "");
      }
    };

    window.capturePhoto = async function () {
      try {
        const res = await fetch("/api/capture/photo", { method: "POST" });
        if (!res.ok) return;
        const data = await res.json();
        const savedStatus = document.getElementById("saved-status");
        if (savedStatus) {
          savedStatus.textContent = `Saved ${data.filename}`;
        }
        refreshStatus();
      } catch (_err) {}
    };

    window.toggleRecord = async function () {
      try {
        const res = await fetch("/api/capture/record/toggle", { method: "POST" });
        if (!res.ok) return;
        const data = await res.json();
        const label = document.getElementById("record-label");
        const btn = document.getElementById("record-btn");
        if (label && btn) {
          if (data.recording) {
            label.textContent = "Stop Recording";
            btn.classList.add("border-collapsed");
          } else {
            label.textContent = "Record Video";
            btn.classList.remove("border-collapsed");
          }
        }
      } catch (_err) {}
    };
  }

  // ---------------------------------------------------------------------------
  // 4. Gallery Page Wiring
  // ---------------------------------------------------------------------------
  function classColorTokens(cls) {
    if (cls === "Collapsed") return { dot: "bg-collapsed", border: "border-collapsed", bg: "bg-collapsed/15", text: "text-light-on-primary", raw: "collapsed" };
    if (cls === "Flooded Area") return { dot: "bg-flooded", border: "border-flooded", bg: "bg-flooded/15", text: "text-light-primary", raw: "flooded_area" };
    if (cls === "Survivor") return { dot: "bg-live", border: "border-live", bg: "bg-live/15", text: "text-light-primary", raw: "survivor" };
    return { dot: "bg-landslide", border: "border-landslide", bg: "bg-landslide/15", text: "text-light-primary", raw: "landslide" };
  }

  function renderGalleryGrid(items, totalCount) {
    const grid = document.getElementById("thumb-grid");
    const heading = document.getElementById("gallery-heading");
    if (!grid) return;

    if (heading) {
      heading.textContent = `Auto-Captured Dataset Gallery (${items.length}/${totalCount} frames)`;
    }

    grid.innerHTML = "";
    items.forEach((item, idx) => {
      const tokens = classColorTokens(item.class);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("data-class", item.class);
      btn.setAttribute("data-conf", String(item.confidence));
      btn.setAttribute("data-file", item.filename);
      btn.setAttribute("data-time", item.time_label || item.timestamp || "");
      btn.setAttribute("data-img", item.url);
      btn.className =
        idx === 0
          ? "thumb-card text-left rounded-md border-2 border-light-primary p-gutter-xs bg-light-surface-container-lowest flex flex-col gap-gutter-xs"
          : "thumb-card text-left rounded-md border border-light-outline-variant p-gutter-xs bg-light-surface-container-lowest hover:border-light-primary flex flex-col gap-gutter-xs";
      btn.onclick = function () {
        window.selectFrame(btn);
      };
      btn.innerHTML =
        `<div class="relative h-14 rounded-sm overflow-hidden bg-tactical-map">` +
        `<img src="${item.url}" alt="${item.filename}" class="w-full h-full object-cover opacity-85">` +
        `<div class="absolute inset-2 border ${tokens.border} rounded-sm"></div>` +
        `<span data-design-text-token="mono-sm" class="font-mono text-mono-sm absolute bottom-1 right-1 px-gutter-xs rounded-sm bg-tactical-map/90 text-on-tactical-map tabular-nums">${Number(item.confidence).toFixed(2)}</span>` +
        `</div>` +
        `<div class="flex items-center gap-gutter-xs">` +
        `<span class="w-2 h-2 rounded-full ${tokens.dot} shrink-0"></span>` +
        `<span data-design-text-token="title-sm" class="font-title text-title-sm text-light-on-surface">${item.class}</span>` +
        `</div>` +
        `<span data-design-text-token="mono-sm" class="font-mono text-mono-sm text-light-on-surface-variant">${item.filename}</span>`;
      grid.appendChild(btn);
    });

    const firstCard = grid.querySelector(".thumb-card");
    if (firstCard && typeof window.selectFrame === "function") {
      window.selectFrame(firstCard);
    }
  }

  async function fetchGallery() {
    try {
      const cat = encodeURIComponent(currentFilter.toLowerCase());
      const sort = encodeURIComponent(currentSort);
      const res = await fetch(`/api/gallery?category=${cat}&sort=${sort}`);
      if (!res.ok) return;
      const data = await res.json();
      if (data.total_count > 0) {
        liveGalleryItems = data.items || [];
        renderGalleryGrid(liveGalleryItems, data.total_count);
      }
    } catch (_err) {}
  }

  function initGalleryPage() {
    if (!document.getElementById("thumb-grid")) return;

    const origFilter = window.filterGallery;
    const origSort = window.sortGallery;

    window.filterGallery = function (filterClass, tabBtn) {
      currentFilter = filterClass;
      const tabs = document.querySelectorAll(".filter-tab");
      tabs.forEach((t) => {
        t.setAttribute("aria-selected", "false");
        t.className = "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label transition-colors duration-state-change";
      });
      if (tabBtn) {
        tabBtn.setAttribute("aria-selected", "true");
        tabBtn.className = "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-primary text-light-on-primary font-label transition-colors duration-state-change";
      }
      if (liveGalleryItems.length > 0) {
        fetchGallery();
      } else if (typeof origFilter === "function") {
        origFilter(filterClass, tabBtn);
      }
    };

    window.sortGallery = function (mode) {
      currentSort = mode;
      if (liveGalleryItems.length > 0) {
        fetchGallery();
      } else if (typeof origSort === "function") {
        origSort(mode);
      }
    };

    fetchGallery();
  }

  // ---------------------------------------------------------------------------
  // 5. Map Page Wiring
  // ---------------------------------------------------------------------------
  function pinColorClass(cls) {
    if (cls === "Collapsed") return "bg-collapsed";
    if (cls === "Flooded Area") return "bg-flooded";
    if (cls === "Survivor") return "bg-live";
    return "bg-landslide";
  }

  function renderMapPins(pins) {
    const layer = document.getElementById("pins-layer");
    const counter = document.getElementById("pin-counter");
    if (!layer || !counter) return;

    layer.innerHTML = "";
    pins.forEach((p) => {
      const div = document.createElement("div");
      div.className = "absolute flex items-center gap-gutter-sm";
      div.style.left = `${p.x_pct ?? 45}%`;
      div.style.top = `${p.y_pct ?? 45}%`;
      const labelSuffix = p.source === "manual" ? "(Manual)" : `(${Number(p.confidence || 0).toFixed(2)})`;
      div.innerHTML =
        `<span class="w-5 h-5 rounded-full ${pinColorClass(p.class)} border-2 border-light-on-primary shadow-md shrink-0"></span>` +
        `<span data-design-text-token="label-lg" class="font-label text-label-lg text-on-tactical-map bg-tactical-map-surface/90 border border-tactical-map-border px-gutter-sm py-gutter-xs rounded-sm tabular-nums whitespace-nowrap">${p.class} ${labelSuffix}</span>`;
      layer.appendChild(div);
    });
    counter.textContent = `${pins.length} Pins Active`;
  }

  async function refreshMapPins() {
    try {
      const res = await fetch("/api/detections/pins");
      if (!res.ok) return;
      const data = await res.json();
      if (data.pins && data.pins.length > 0) {
        renderMapPins(data.pins);
      }
    } catch (_err) {}
  }

  function initMapPage() {
    if (!document.getElementById("pins-layer")) return;

    window.dropManualPin = async function (label, _colorClass) {
      try {
        const res = await fetch("/api/detections/pins", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin_class: label }),
        });
        if (res.ok) {
          await refreshMapPins();
        }
      } catch (_err) {}
      if (typeof window.togglePinMenu === "function") {
        window.togglePinMenu();
      }
    };

    refreshMapPins();
  }

  // ---------------------------------------------------------------------------
  // 6. Settings Page Wiring
  // ---------------------------------------------------------------------------
  async function refreshSystemInfo() {
    if (!PATH.startsWith("/settings")) return;
    try {
      const res = await fetch("/api/system/info");
      if (!res.ok) return;
      const info = await res.json();

      const cards = document.querySelectorAll("section[aria-label*='Local Settings'] .grid.grid-cols-2.gap-gutter-md > div");
      cards.forEach((card) => {
        const title = card.querySelector("h3")?.textContent?.trim();
        const mono = card.querySelector("p.font-mono");
        const sub = card.querySelector("span");

        if (title === "Local AI Model") {
          if (mono) mono.textContent = `${info.model_name || "YOLO26"} (${info.model_file || "yolo26n_dislocate.pt"} · Conf ≥ ${(info.conf_threshold || 0.7).toFixed(2)})`;
          if (sub) sub.textContent = info.model_loaded ? (info.cuda_available ? `GPU Ready (${info.device_label})` : "CPU Mode") : info.model_mode;
        } else if (title === "Auto-Capture Folder") {
          if (mono) mono.textContent = info.capture_folder || "./captures/auto/";
          if (sub) sub.textContent = `${info.auto_capture_count} YOLO frames saved`;
        } else if (title === "Local Disk Storage") {
          if (mono) mono.textContent = `${info.free_disk_gb} GB Free on Laptop`;
        }
      });
    } catch (_err) {}
  }

  function initSettingsPage() {
    if (!PATH.startsWith("/settings")) return;

    window.confirmExport = async function () {
      const statusEl = document.getElementById("export-status");
      if (statusEl) statusEl.textContent = "Bundling mission ZIP...";
      try {
        const res = await fetch("/api/mission/export", { method: "POST" });
        if (!res.ok) {
          if (statusEl) statusEl.textContent = "Export failed.";
          return;
        }
        const data = await res.json();
        if (statusEl) {
          statusEl.textContent = `Mission package ready at ${data.relative_path} (${data.frame_count} frames, ${data.pin_count} localized pins).`;
        }
      } catch (_err) {
        if (statusEl) statusEl.textContent = "Export error.";
      }
    };

    window.purgeCaptures = async function () {
      const statusEl = document.getElementById("export-status");
      if (!window.confirm("Purge all temporary captures, videos, and pins for RA 10173 compliance?")) {
        return;
      }
      try {
        const res = await fetch("/api/mission/purge", { method: "DELETE" });
        if (!res.ok) return;
        const data = await res.json();
        if (statusEl) {
          statusEl.textContent = `RA 10173 purge complete (${data.deleted_files} temporary files removed).`;
        }
        refreshStatus();
        refreshSystemInfo();
      } catch (_err) {}
    };

    const purgeBtn = document.getElementById("purge-captures-btn");
    if (purgeBtn) {
      purgeBtn.addEventListener("click", window.purgeCaptures);
    }

    refreshSystemInfo();
  }

  // ---------------------------------------------------------------------------
  // Boot
  // ---------------------------------------------------------------------------
  document.addEventListener("DOMContentLoaded", function () {
    updateHeaderClock();
    setInterval(updateHeaderClock, 1000);

    wireMiniAiFeed();
    initAiCapturePage();
    initGalleryPage();
    initMapPage();
    initSettingsPage();

    refreshStatus();
    setInterval(refreshStatus, 2000);
    setInterval(refreshSystemInfo, 5000);
  });
})();

/* DISLOCATE Local GCS Frontend Client */
(function () {
  "use strict";

  const PATH = window.location.pathname;
  const SUBIC_ILAYA_CENTER = { lat: 13.9656, lng: 120.9374 };
  const SUBIC_ILAYA_FALLBACK_POLYGON = [
    { lat: 13.9728, lng: 120.9285 },
    { lat: 13.9735, lng: 120.9388 },
    { lat: 13.9702, lng: 120.9462 },
    { lat: 13.9622, lng: 120.9475 },
    { lat: 13.9574, lng: 120.9410 },
    { lat: 13.9582, lng: 120.9312 },
    { lat: 13.9650, lng: 120.9268 },
  ];

  let currentFilter = "all";
  let currentSort = "newest";
  let requestedPhoto = new URLSearchParams(window.location.search).get("photo");
  let lastStatus = null;
  let lastPinCount = -1;

  // Google Maps state
  let gMap = null;
  let droneMarker = null;
  let droneTrail = null;
  let droneTrailCoords = [];
  let importedTrackLine = null;
  let cachedTrackPoints = [];
  let pinMarkers = new Map();
  let pinDataMap = new Map();
  let activePinClass = null;
  let activeInfoWindow = null;

  function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "\u0026amp;")
    .replace(/</g, "\u0026lt;")
    .replace(/>/g, "\u0026gt;")
    .replace(/"/g, "\u0026quot;")
    .replace(/'/g, "\u0026#39;");
  }

  function pinStyle(cls) {
    const key = String(cls || "").toLowerCase();
    if (key.includes("damage") || key.includes("collapse")) return { hex: "#EF4444", bg: "bg-collapsed" };
    if (key.includes("flood")) return { hex: "#0EA5E9", bg: "bg-flooded" };
    if (key.includes("landslide")) return { hex: "#F59E0B", bg: "bg-landslide" };
    if (key.includes("survivor")) return { hex: "#EC4899", bg: "bg-survivor" };
    if (key.includes("debris")) return { hex: "#A855F7", bg: "bg-debris" };
    if (key.includes("passable") || key.includes("road")) return { hex: "#10B981", bg: "bg-live" };
    if (key.includes("track start")) return { hex: "#10B981", bg: "bg-live" };
    if (key.includes("track end")) return { hex: "#334155", bg: "bg-light-primary" };
    if (key.includes("track waypoint")) return { hex: "#F59E0B", bg: "bg-landslide" };
    if (key.includes("geo-synced")) return { hex: "#06B6D4", bg: "bg-flooded" };
    return { hex: "#64748B", bg: "bg-light-outline" };
  }

  function formatItemBadge(item, fallback) {
    if (item.is_semantic && item.coverage_pct !== null && item.coverage_pct !== undefined) {
      return `${Number(item.coverage_pct).toFixed(1)}%`;
    }
    if (item.confidence !== null && item.confidence !== undefined) {
      return Number(item.confidence).toFixed(2);
    }
    return fallback;
  }

  function setMapFeedback(msg, isError) {
    const el = document.getElementById("telemetry-feedback");
    if (!el) return;
    el.textContent = msg;
    el.className = `font-mono text-mono-sm truncate ${isError ? "text-collapsed" : "text-live"}`;
  }

  // ---------------------------------------------------------------------------
  // 1. Shared Clock & Global Telemetry Actions
  // ---------------------------------------------------------------------------
  function updateHeaderClock() {
    const timeEl = document.getElementById("header-clock");
    const dayEl = document.getElementById("header-day");
    const dateEl = document.getElementById("header-date");
    if (!timeEl) return;

    const now = new Date();
    let hours = now.getHours();
    const mins = String(now.getMinutes()).padStart(2, "0");
    const ampm = hours >= 12 ? "PM" : "AM";
    hours = hours % 12 || 12;
    timeEl.textContent = `${hours}:${mins} ${ampm}`;

    const days = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
    const months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
    if (dayEl) dayEl.textContent = days[now.getDay()];
    if (dateEl) dateEl.textContent = `${String(now.getDate()).padStart(2, "0")} ${months[now.getMonth()]}`;
  }

  window.stopTelemetryReplay = async function () {
    try {
      const res = await fetch("/api/telemetry/replay/stop", { method: "POST" });
      if (res.ok) {
        droneTrailCoords = [];
        if (droneTrail) droneTrail.setPath([]);
        setMapFeedback("Replay stopped — lock released.", false);
        refreshStatus();
      }
    } catch (_err) {
      setMapFeedback("Failed to stop replay.", true);
    }
  };

  window.releaseTelemetrySource = async function () {
    try {
      const res = await fetch("/api/telemetry/release", { method: "POST" });
      if (res.ok) {
        droneTrailCoords = [];
        if (droneTrail) droneTrail.setPath([]);
        setMapFeedback("Telemetry source released.", false);
        refreshStatus();
      }
    } catch (_err) {
      setMapFeedback("Failed to release source lock.", true);
    }
  };

  // ---------------------------------------------------------------------------
  // 2. Shared Status Polling
  // ---------------------------------------------------------------------------
  function updateHeaderStatus(data) {
    const battText = document.getElementById("header-battery-text");
    const battIcon = document.getElementById("header-battery-icon");
    if (battText) {
      if (data.battery_available && data.battery_percent !== null && data.battery_percent !== undefined) {
        battText.textContent = `${Math.round(data.battery_percent)}%${data.battery_plugged ? " ⚡" : ""}`;
        if (battIcon) {
          battIcon.textContent = data.battery_plugged ? "battery_charging_full" : data.battery_percent <= 20 ? "battery_alert" : "battery_5_bar";
          battIcon.className = `material-symbols-outlined text-title-sm ${data.battery_percent <= 20 ? "text-collapsed" : data.battery_plugged ? "text-live" : "text-light-on-surface-variant"}`;
        }
      } else {
        battText.textContent = "AC / N/A";
        if (battIcon) {
          battIcon.textContent = "power";
          battIcon.className = "material-symbols-outlined text-title-sm text-light-on-surface-variant";
        }
      }
    }

    const rtmpDot = document.getElementById("header-rtmp-dot");
    const rtmpLabel = document.getElementById("header-rtmp-label");
    if (rtmpDot) rtmpDot.className = `inline-block w-2.5 h-2.5 rounded-full ${data.rtmp_live ? "bg-live" : "bg-collapsed"}`;
    if (rtmpLabel) {
      rtmpLabel.textContent = data.rtmp_live ? `RTMP Live · ${data.fps} FPS` : "RTMP Disconnected";
      rtmpLabel.className = `font-label text-label-sm ${data.rtmp_live ? "text-live" : "text-collapsed"}`;
    }

    const modelBadge = document.getElementById("header-model-badge");
    if (modelBadge) {
      modelBadge.textContent = data.model_loaded ? `AI: ${data.model_name}` : "AI: No Model";
      modelBadge.className = `px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm ${
        data.model_loaded ? "bg-live-container text-live border-live" : "bg-landslide/15 text-landslide-container border-landslide"
      }`;
    }

    // Active GPS Source Lock Badge + Quick Stop Replay Button (All Pages)
    const srcBadge = document.getElementById("header-telemetry-badge");
    const src = data.telemetry_source || data.active_source || "none";
    if (srcBadge) {
      let text = "GPS: Off";
      let cls = "px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm bg-light-surface-container-low text-collapsed border-collapsed/50";
      if (src === "replay" || data.replay_active) {
        const idx = data.replay_index ?? (data.replay_progress ? data.replay_progress.index : 0);
        const tot = data.replay_total ?? (data.replay_progress ? data.replay_progress.total : 0);
        text = `GPS: Replay ${idx}/${tot}`;
        cls = "px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm bg-landslide/15 text-landslide-container border-landslide";
      } else if (src === "msdk_v4") {
        text = "GPS: MSDK V4";
        cls = "px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm bg-live-container text-live border-live";
      } else if (src === "phone_web") {
        text = "GPS: Phone Web";
        cls = "px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm bg-flooded/15 text-light-secondary border-flooded";
      } else if (src !== "none") {
        text = `GPS: ${data.telemetry_source_label || src}`;
        cls = "px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm bg-live-container text-live border-live";
      }
      srcBadge.textContent = text;
      srcBadge.className = cls;
    }

    const headerStopBtn = document.getElementById("header-stop-replay-btn");
    if (headerStopBtn) {
      if (data.replay_active) headerStopBtn.removeAttribute("hidden");
      else headerStopBtn.setAttribute("hidden", "");
    }

    document.querySelectorAll("[data-stream-time]").forEach((el) => {
      el.textContent = `${el.dataset.prefix || ""}${data.stream_elapsed || "00:00"}`;
    });

    const miniAiStatus = document.getElementById("mini-ai-status");
    if (miniAiStatus) {
      miniAiStatus.textContent = data.rtmp_live ? "LIVE" : "NO STREAM";
      miniAiStatus.className = `font-label text-label-sm ${data.rtmp_live ? "text-live" : "text-collapsed"}`;
    }

    const miniMapGps = document.getElementById("mini-map-gps");
    if (miniMapGps) {
      if (data.gps_connected && data.drone_gps) {
        const tag = src === "replay" ? "REPLAY" : src === "msdk_v4" ? "V4" : src === "phone_web" ? "PHONE" : "GPS";
        miniMapGps.textContent = `${tag}: ${data.drone_gps.lat.toFixed(5)}, ${data.drone_gps.lon.toFixed(5)}`;
        miniMapGps.className = "font-mono text-mono-sm text-live truncate";
      } else {
        miniMapGps.textContent = "Drone GPS: Disconnected";
        miniMapGps.className = "font-mono text-mono-sm text-collapsed truncate";
      }
    }
    const miniMapPins = document.getElementById("mini-map-pins");
    if (miniMapPins) miniMapPins.textContent = `${data.pin_count || 0} Pins`;
  }

  async function refreshMiniGallery() {
    const grid = document.getElementById("mini-gallery-grid");
    const countLabel = document.getElementById("mini-gallery-count");
    if (!grid && !countLabel) return;
    try {
      const res = await fetch("/api/gallery?category=all&sort=newest");
      if (!res.ok) return;
      const data = await res.json();
      const items = data.items || [];
      if (countLabel) countLabel.textContent = `GALLERY (${data.total_count || 0})`;
      if (!grid) return;

      if (items.length === 0) {
        grid.innerHTML = '<div class="col-span-3 flex items-center justify-center h-20 rounded border border-dashed border-light-outline-variant text-light-on-surface-variant text-body-sm">No captures yet</div>';
        return;
      }

      grid.innerHTML = items.slice(0, 6).map((item) => {
        const badge = formatItemBadge(item, "AUTO");
        const targetUrl = `/gallery?photo=${encodeURIComponent(item.filename)}`;
        return `<a href="${escapeHtml(targetUrl)}" class="relative rounded-sm overflow-hidden bg-tactical-map border border-tactical-map-border h-16">` +
          `<img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.filename)}" class="w-full h-full object-cover">` +
          `<span class="font-mono text-mono-sm absolute bottom-0.5 right-0.5 px-1 rounded-sm bg-tactical-map/90 text-on-tactical-map tabular-nums">${escapeHtml(badge)}</span>` +
          `</a>`;
      }).join("");
    } catch (_err) {}
  }

  async function refreshStatus() {
    try {
      const res = await fetch("/api/status");
      if (!res.ok) return;
      const data = await res.json();
      lastStatus = data;
      updateHeaderStatus(data);

      const src = data.telemetry_source || data.active_source || "none";

      // AI Capture page
      if (PATH.startsWith("/ai-capture")) {
        const savedStatus = document.getElementById("saved-status");
        if (savedStatus) savedStatus.textContent = `${data.photo_count || 0} Photos · ${data.video_count || 0} Videos`;

        const offlineOverlay = document.getElementById("offline-stream-overlay");
        if (offlineOverlay) {
          if (data.rtmp_live) offlineOverlay.setAttribute("hidden", "");
          else offlineOverlay.removeAttribute("hidden");
        }

        const noModelBanner = document.getElementById("no-model-banner");
        if (noModelBanner) {
          if (data.model_loaded) noModelBanner.setAttribute("hidden", "");
          else noModelBanner.removeAttribute("hidden");
        }

        const modelStrip = document.getElementById("telemetry-model-label");
        const fpsStrip = document.getElementById("telemetry-fps-label");
        if (modelStrip) modelStrip.textContent = data.model_mode || "No AI Model Loaded";
        if (fpsStrip) {
          fpsStrip.textContent = data.rtmp_live
            ? `Conf ≥ ${(data.conf_threshold || 0.35).toFixed(2)} · ${data.fps} FPS`
            : "Stream Disconnected · 0 FPS";
        }

        const autoBadge = document.getElementById("auto-save-badge");
        if (autoBadge) {
          if (!data.rtmp_live) {
            autoBadge.textContent = "Stream Offline";
            autoBadge.className = "inline-flex items-center px-gutter-md py-gutter-xs rounded-full bg-light-error-container text-light-error border border-collapsed font-label text-label-md";
          } else if (!data.model_loaded) {
            autoBadge.textContent = "Pass-Through";
            autoBadge.className = "inline-flex items-center px-gutter-md py-gutter-xs rounded-full bg-landslide/15 text-landslide-container border border-landslide font-label text-label-md";
          } else {
            autoBadge.textContent = "AI Auto-Saving";
            autoBadge.className = "inline-flex items-center px-gutter-md py-gutter-xs rounded-full bg-live-container text-live border border-live font-label text-label-md";
          }
        }

        const recLabel = document.getElementById("record-label");
        const recBtn = document.getElementById("record-btn");
        if (recLabel && recBtn) {
          if (data.recording) {
            recLabel.textContent = "Stop Recording";
            recBtn.classList.add("border-collapsed", "bg-collapsed/10");
          } else {
            recLabel.textContent = "Record Video";
            recBtn.classList.remove("border-collapsed", "bg-collapsed/10");
          }
        }
      }

      // Map page
      if (PATH.startsWith("/map")) {
        updateDroneOnMap(data.gps_connected, data.drone_gps, src);
        updateMapTelemetryControls(data);
        if ((data.pin_count || 0) !== lastPinCount) {
          lastPinCount = data.pin_count || 0;
          refreshMapPins();
        }
      }

      // Settings page
      if (PATH.startsWith("/settings")) {
        const rtmpUrlEl = document.getElementById("settings-rtmp-url");
        const rtmpBadgeEl = document.getElementById("settings-rtmp-badge");
        const headerBadge = document.getElementById("settings-header-badge");
        if (rtmpUrlEl) rtmpUrlEl.textContent = data.rtmp_url || "rtmp://127.0.0.1:1935/live/drone";
        if (rtmpBadgeEl) {
          rtmpBadgeEl.textContent = data.rtmp_live ? `Live (${data.fps} FPS)` : "Disconnected";
          rtmpBadgeEl.className = `font-label text-label-md px-gutter-sm py-gutter-xs rounded shrink-0 ${data.rtmp_live ? "bg-live text-light-on-primary" : "bg-collapsed text-light-on-primary"}`;
        }
        if (headerBadge) {
          headerBadge.innerHTML = `<span class="w-2 h-2 rounded-full ${data.rtmp_live ? "bg-live" : "bg-collapsed"}"></span>` +
            `<span class="text-label-md">${data.rtmp_live ? "RTMP Connected" : "RTMP Disconnected"}</span>`;
          headerBadge.className = `inline-flex items-center gap-gutter-xs px-gutter-md py-gutter-xs rounded-full border font-label shrink-0 ${
            data.rtmp_live ? "bg-live-container text-live border-live" : "bg-light-error-container text-light-error border-collapsed"
          }`;
        }

        const hostIpEl = document.getElementById("settings-host-ip");
        const hostIpBadge = document.getElementById("settings-host-ip-badge");
        if (hostIpEl) hostIpEl.textContent = `Host LAN/Hotspot IP: ${data.hotspot_ip || "127.0.0.1"}`;
        if (hostIpBadge) hostIpBadge.textContent = data.hotspot_ip && data.hotspot_ip !== "127.0.0.1" ? "Network Ready" : "Localhost Only";

        const gpsCardText = document.getElementById("settings-gps-text");
        const gpsCardSub = document.getElementById("settings-gps-sub");
        const settingsStopBtn = document.getElementById("settings-stop-replay-btn");
        const settingsReleaseBtn = document.getElementById("settings-release-lock-btn");
        const srcLabel = data.telemetry_source_label || (src !== "none" ? src : "Disconnected");

        if (gpsCardText && gpsCardSub) {
          if (data.gps_connected && data.drone_gps) {
            gpsCardText.textContent = `${data.drone_gps.lat.toFixed(6)}, ${data.drone_gps.lon.toFixed(6)}`;
            gpsCardSub.textContent = `Active Source: ${srcLabel}${data.drone_gps.alt !== null ? ` · Alt ${data.drone_gps.alt}m` : ""}`;
            gpsCardSub.className = "font-label text-label-md text-live";
          } else {
            gpsCardText.textContent = "No Active Telemetry";
            gpsCardSub.textContent = `Source Lock: ${srcLabel}`;
            gpsCardSub.className = "font-label text-label-md text-collapsed";
          }
        }
        if (settingsStopBtn) {
          if (data.replay_active) settingsStopBtn.removeAttribute("hidden");
          else settingsStopBtn.setAttribute("hidden", "");
        }
        if (settingsReleaseBtn) {
          if (src && src !== "none") settingsReleaseBtn.removeAttribute("hidden");
          else settingsReleaseBtn.setAttribute("hidden", "");
        }
      }
    } catch (_err) {
      const rtmpLabel = document.getElementById("header-rtmp-label");
      const rtmpDot = document.getElementById("header-rtmp-dot");
      if (rtmpLabel) {
        rtmpLabel.textContent = "Server Disconnected";
        rtmpLabel.className = "font-label text-label-sm text-collapsed";
      }
      if (rtmpDot) rtmpDot.className = "inline-block w-2.5 h-2.5 rounded-full bg-collapsed";
    }
  }

  // ---------------------------------------------------------------------------
  // 3. AI Capture Page
  // ---------------------------------------------------------------------------
  function initAiCapturePage() {
    if (!PATH.startsWith("/ai-capture")) return;
    const mainImg = document.getElementById("live-stream-img");
    const feedback = document.getElementById("capture-feedback");
    if (mainImg) mainImg.src = "/api/stream/video?boxes=1";

    function showFeedback(msg, isError) {
      if (!feedback) return;
      feedback.textContent = msg;
      feedback.className = `font-mono text-mono-sm ${isError ? "text-collapsed" : "text-live"}`;
    }

    window.toggleBoxes = function () {
      const checked = document.getElementById("hide-boxes-toggle")?.checked;
      if (mainImg) mainImg.src = `/api/stream/video?boxes=${checked ? 0 : 1}&t=${Date.now()}`;
    };

    window.toggleRecord = async function () {
      try {
        const res = await fetch("/api/capture/record/toggle", { method: "POST" });
        const data = await res.json();
        if (!res.ok) return showFeedback(data.detail || "Cannot record: no live stream.", true);
        showFeedback(data.recording ? `Recording ${data.filename} (${data.fps || 20} FPS)...` : `Saved video ${data.filename}`, false);
        refreshStatus();
      } catch (_err) {
        showFeedback("Recording request failed.", true);
      }
    };
  }

  // ---------------------------------------------------------------------------
  // 4. Gallery Page
  // ---------------------------------------------------------------------------
  function selectGalleryItem(item, cardEl) {
    document.querySelectorAll(".thumb-card").forEach((c) => {
      c.classList.remove("border-2", "border-light-primary");
      c.classList.add("border", "border-light-outline-variant");
    });
    if (cardEl) {
      cardEl.classList.remove("border", "border-light-outline-variant");
      cardEl.classList.add("border-2", "border-light-primary");
    }

    const emptyEl = document.getElementById("inspector-empty");
    const imgEl = document.getElementById("inspector-img");
    const metaEl = document.getElementById("inspector-meta");
    const timeEl = document.getElementById("inspector-time");

    if (!item) {
      if (emptyEl) emptyEl.removeAttribute("hidden");
      if (imgEl) imgEl.setAttribute("hidden", "");
      if (metaEl) metaEl.textContent = "No frame selected";
      if (timeEl) timeEl.textContent = "--:--";
      return;
    }

    if (emptyEl) emptyEl.setAttribute("hidden", "");
    if (imgEl) {
      imgEl.removeAttribute("hidden");
      imgEl.src = item.url;
      imgEl.alt = item.filename;
    }
    const gpsText = item.lat !== null && item.lat !== undefined && item.lon !== null && item.lon !== undefined
      ? ` · GPS ${Number(item.lat).toFixed(5)}, ${Number(item.lon).toFixed(5)}`
      : " · GPS Pending";
    const metricLabel = formatItemBadge(item, "");
    const metricText = metricLabel ? ` (${metricLabel})` : "";
    if (metaEl) metaEl.textContent = `${item.filename} · ${item.class}${metricText}${gpsText}`;
    if (timeEl) timeEl.textContent = item.timestamp || item.time_label || "";
  }

  async function fetchGallery() {
    const grid = document.getElementById("thumb-grid");
    const heading = document.getElementById("gallery-heading");
    if (!grid) return;

    try {
      const res = await fetch(`/api/gallery?category=${encodeURIComponent(currentFilter)}&sort=${encodeURIComponent(currentSort)}`);
      if (!res.ok) return;
      const data = await res.json();
      const items = data.items || [];
      if (heading) heading.textContent = `Captured Dataset Gallery (${items.length}/${data.total_count || 0} frames)`;

      grid.innerHTML = "";
      if (items.length === 0) {
        grid.innerHTML = '<div class="col-span-2 flex flex-col items-center justify-center p-gutter-xl rounded-md border border-dashed border-light-outline-variant text-center text-light-on-surface-variant text-body-sm">No captured photos yet. Connect a DJI RTMP stream so AI Capture can automatically save unique disaster detections.</div>';
        selectGalleryItem(null, null);
        requestedPhoto = null;
        return;
      }

      let targetIdx = 0;
      if (requestedPhoto) {
        const matchIdx = items.findIndex(
          (item) =>
            item.filename === requestedPhoto ||
            (item.url &&
              (item.url.endsWith(`/${requestedPhoto}`) ||
                item.url.endsWith(`/${encodeURIComponent(requestedPhoto)}`)))
        );
        if (matchIdx >= 0) targetIdx = matchIdx;
      }

      items.forEach((item, idx) => {
        const style = pinStyle(item.class);
        const isSelected = idx === targetIdx;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = isSelected
          ? "thumb-card text-left rounded-md border-2 border-light-primary p-gutter-xs bg-light-surface-container-lowest flex flex-col gap-gutter-xs"
          : "thumb-card text-left rounded-md border border-light-outline-variant p-gutter-xs bg-light-surface-container-lowest hover:border-light-primary flex flex-col gap-gutter-xs";
        btn.onclick = () => selectGalleryItem(item, btn);

        const confBadge = formatItemBadge(item, "AUTO");
        const hasGps = item.lat !== null && item.lat !== undefined && item.lon !== null && item.lon !== undefined;
        const pinBadge = hasGps
          ? `<span class="font-mono text-mono-sm absolute top-1 left-1 px-1 rounded-sm bg-live text-light-on-primary">PIN</span>`
          : `<span class="font-mono text-mono-sm absolute top-1 left-1 px-1 rounded-sm bg-landslide text-light-on-primary">NO GPS</span>`;

        btn.innerHTML =
          `<div class="relative h-14 rounded-sm overflow-hidden bg-tactical-map">` +
          `<img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.filename)}" class="w-full h-full object-cover">` +
          pinBadge +
          `<span class="font-mono text-mono-sm absolute bottom-1 right-1 px-gutter-xs rounded-sm bg-tactical-map/90 text-on-tactical-map tabular-nums">${escapeHtml(confBadge)}</span>` +
          `</div>` +
          `<div class="flex items-center gap-gutter-xs"><span class="w-2 h-2 rounded-full ${style.bg} shrink-0" style="background-color:${style.hex}"></span><span class="font-title text-title-sm text-light-on-surface truncate">${escapeHtml(item.class)}</span></div>` +
          `<span class="font-mono text-mono-sm text-light-on-surface-variant truncate">${escapeHtml(item.filename)}</span>`;
        grid.appendChild(btn);

        if (isSelected) {
          selectGalleryItem(item, btn);
          if (requestedPhoto) {
            btn.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
        }
      });

      // Consume the URL deep-link once so subsequent filter/sort clicks select index 0
      requestedPhoto = null;
    } catch (_err) {}
  }

  function initGalleryPage() {
    if (!PATH.startsWith("/gallery")) return;
    window.filterGallery = function (filterClass, tabBtn) {
      currentFilter = filterClass.toLowerCase();
      document.querySelectorAll(".filter-tab").forEach((t) => {
        t.setAttribute("aria-selected", "false");
        t.className = "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label text-label-lg";
      });
      if (tabBtn) {
        tabBtn.setAttribute("aria-selected", "true");
        tabBtn.className = "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-primary text-light-on-primary font-label text-label-lg";
      }
      fetchGallery();
    };
    window.sortGallery = function (mode) {
      currentSort = mode;
      fetchGallery();
    };
    fetchGallery();
  }

  // ---------------------------------------------------------------------------
  // 5. Map Page: Subic Ilaya, Live Lock, Track Polyline, Replay & Auto-Pin
  // ---------------------------------------------------------------------------
  function updateMapTelemetryControls(data) {
    const srcPill = document.getElementById("map-source-pill");
    const stopReplayBtn = document.getElementById("map-stop-replay-btn");
    const startReplayBtn = document.getElementById("map-start-replay-btn");
    const releaseBtn = document.getElementById("map-release-btn");
    const autoPinBtn = document.getElementById("map-autopin-btn");
    const trackLabel = document.getElementById("map-track-label");

    const src = data.telemetry_source || data.active_source || "none";
    const replayIdx = data.replay_index ?? (data.replay_progress ? data.replay_progress.index : 0);
    const replayTot = data.replay_total ?? (data.replay_progress ? data.replay_progress.total : 0);

    if (srcPill) {
      srcPill.textContent = `Source: ${data.telemetry_source_label || (src !== "none" ? src : "Disconnected")}`;
      srcPill.className = `font-mono text-mono-sm px-gutter-sm py-0.5 rounded border ${
        src === "replay"
          ? "bg-landslide/20 text-landslide border-landslide"
          : src === "none"
            ? "bg-collapsed/15 text-collapsed border-collapsed"
            : "bg-live/20 text-live border-live"
      }`;
    }

    if (stopReplayBtn) {
      if (data.replay_active) stopReplayBtn.removeAttribute("hidden");
      else stopReplayBtn.setAttribute("hidden", "");
    }
    if (startReplayBtn) {
      if (data.track_loaded && !data.replay_active) startReplayBtn.removeAttribute("hidden");
      else startReplayBtn.setAttribute("hidden", "");
    }
    if (autoPinBtn) {
      if (data.track_loaded) autoPinBtn.removeAttribute("hidden");
      else autoPinBtn.setAttribute("hidden", "");
    }
    if (releaseBtn) {
      if (src !== "none" && !data.replay_active) releaseBtn.removeAttribute("hidden");
      else releaseBtn.setAttribute("hidden", "");
    }
    if (trackLabel) {
      trackLabel.textContent = data.track_loaded
        ? `Track: ${data.track_filename} (${data.track_point_count} pts)${data.replay_active ? ` · ${replayIdx}/${replayTot}` : ""}`
        : "No Neo/DJI track loaded";
    }
  }

  function drawImportedTrack(points) {
    cachedTrackPoints = points || [];
    if (!gMap || typeof google === "undefined" || !google.maps) return;

    if (importedTrackLine) {
      importedTrackLine.setMap(null);
      importedTrackLine = null;
    }
    if (!cachedTrackPoints.length) return;

    const path = cachedTrackPoints.map((p) => ({ lat: Number(p.lat), lng: Number(p.lon) }));
    importedTrackLine = new google.maps.Polyline({
      path,
      geodesic: true,
      strokeColor: "#F59E0B",
      strokeOpacity: 0,
      icons: [{ icon: { path: "M 0,-1 0,1", strokeOpacity: 0.9, scale: 3 }, offset: "0", repeat: "14px" }],
      map: gMap,
    });

    const bounds = new google.maps.LatLngBounds();
    path.forEach((pt) => bounds.extend(pt));
    gMap.fitBounds(bounds, 48);
  }

  async function refreshImportedTrack() {
    try {
      const res = await fetch("/api/telemetry/track");
      if (!res.ok) return;
      const data = await res.json();
      if (data.points && data.points.length) drawImportedTrack(data.points);
    } catch (_err) {}
  }

  function updateDroneOnMap(gpsConnected, gps, source) {
    const hudGps = document.getElementById("map-gps-status");
    if (hudGps) {
      if (gpsConnected && gps) {
        const tag = source === "replay" ? "REPLAY" : source === "msdk_v4" ? "MSDK V4" : source === "phone_web" ? "PHONE" : "GPS";
        hudGps.textContent = `${tag}: ${gps.lat.toFixed(6)}, ${gps.lon.toFixed(6)}${gps.alt !== null ? ` · ${gps.alt}m` : ""}`;
        hudGps.className = `font-mono text-mono-sm tabular-nums ${source === "replay" ? "text-landslide" : "text-live"}`;
      } else {
        hudGps.textContent = "Drone GPS: Disconnected";
        hudGps.className = "font-mono text-mono-sm tabular-nums text-collapsed";
      }
    }

    if (!gMap || typeof google === "undefined" || !google.maps) return;
    if (!gpsConnected || !gps) {
      if (droneMarker) {
        droneMarker.setMap(null);
        droneMarker = null;
      }
      return;
    }

    const pos = { lat: Number(gps.lat), lng: Number(gps.lon) };
    const fillHex = source === "replay" ? "#F59E0B" : source === "phone_web" ? "#06B6D4" : "#0EA5E9";

    if (!droneMarker) {
      droneMarker = new google.maps.Marker({
        position: pos,
        map: gMap,
        title: `Drone Position (${source || "gps"})`,
        icon: {
          path: google.maps.SymbolPath.FORWARD_CLOSED_ARROW,
          scale: 6,
          fillColor: fillHex,
          fillOpacity: 1,
          strokeColor: "#FFFFFF",
          strokeWeight: 2,
          rotation: Number(gps.heading || 0),
        },
        zIndex: 999,
      });
    } else {
      droneMarker.setPosition(pos);
      const icon = droneMarker.getIcon();
      if (icon && typeof icon === "object") {
        icon.fillColor = fillHex;
        icon.rotation = Number(gps.heading || 0);
        droneMarker.setIcon(icon);
      }
    }

    const prev = droneTrailCoords[droneTrailCoords.length - 1];
    if (!prev || Math.abs(prev.lat - pos.lat) > 0.00001 || Math.abs(prev.lng - pos.lng) > 0.00001) {
      droneTrailCoords.push(pos);
      if (droneTrail) droneTrail.setPath(droneTrailCoords);
    }
  }

  function renderGoogleMapPins(pins) {
    const counter = document.getElementById("pin-counter");
    const pendingCount = pins.filter((p) => p.lat === null || p.lat === undefined || p.lon === null || p.lon === undefined).length;
    if (counter) {
      counter.textContent = pendingCount > 0
        ? `${pins.length} Pins (${pendingCount} No GPS)`
        : `${pins.length} Pins Active`;
    }
    if (!gMap || typeof google === "undefined" || !google.maps) return;

    const activeIds = new Set(pins.map((p) => p.id));
    for (const [id, marker] of pinMarkers.entries()) {
      if (!activeIds.has(id)) {
        marker.setMap(null);
        pinMarkers.delete(id);
        pinDataMap.delete(id);
      }
    }

    pins.forEach((p) => {
      if (p.lat === null || p.lat === undefined || p.lon === null || p.lon === undefined) return;
      pinDataMap.set(p.id, p);
      if (pinMarkers.has(p.id)) {
        const existingMarker = pinMarkers.get(p.id);
        existingMarker.setPosition({ lat: Number(p.lat), lng: Number(p.lon) });
        existingMarker.setTitle(`${p.class} (${p.source})`);
        return;
      }

      const style = pinStyle(p.class);
      const marker = new google.maps.Marker({
        position: { lat: Number(p.lat), lng: Number(p.lon) },
        map: gMap,
        title: `${p.class} (${p.source})`,
        icon: {
          path: google.maps.SymbolPath.CIRCLE,
          scale: 9,
          fillColor: style.hex,
          fillOpacity: 0.95,
          strokeColor: "#FFFFFF",
          strokeWeight: 2,
        },
      });

      marker.addListener("click", () => {
        const pin = pinDataMap.get(p.id) || p;
        if (!activeInfoWindow) activeInfoWindow = new google.maps.InfoWindow();
        const safeId = escapeHtml(pin.id);
        const galleryUrl = pin.photo ? `/gallery?photo=${encodeURIComponent(pin.photo)}` : "/gallery";
        const photoHtml = pin.photo
          ? `<a href="${escapeHtml(galleryUrl)}" style="display:block; margin:6px 0;"><img src="/captures/auto/${encodeURIComponent(pin.photo)}" alt="${escapeHtml(pin.class)}" style="width:185px; height:104px; object-fit:cover; border-radius:4px; border:1px solid #CBD5E1;"></a>`
          : "";
        const covHtml = pin.coverage_pct !== null && pin.coverage_pct !== undefined
          ? `<div style="font-size:12px; color:#45464D;">Mask Area: ${Number(pin.coverage_pct).toFixed(1)}%</div>`
          : "";

        activeInfoWindow.setContent(
          `<div style="font-family: 'Instrument Sans', sans-serif; color:#0F172A; min-width:190px;">` +
            `<div style="font-weight:700; margin-bottom:4px;">${escapeHtml(pin.class)}</div>` +
            photoHtml +
            `<div style="font-size:12px; color:#45464D;">Source: ${escapeHtml(pin.source)}</div>` +
            covHtml +
            `<div style="font-size:12px; color:#45464D;">Coords: ${Number(pin.lat).toFixed(5)}, ${Number(pin.lon).toFixed(5)}</div>` +
            (pin.alt !== null && pin.alt !== undefined ? `<div style="font-size:12px; color:#45464D;">Alt: ${Number(pin.alt).toFixed(1)} m</div>` : "") +
            `<div style="font-size:12px; color:#45464D;">Time: ${escapeHtml(pin.timestamp || "")}</div>` +
            (pin.notes ? `<div style="font-size:12px; margin-top:4px;">Notes: ${escapeHtml(pin.notes)}</div>` : "") +
            `<div style="display:flex; gap:6px; margin-top:8px;">` +
              (pin.photo ? `<a href="${escapeHtml(galleryUrl)}" style="padding:4px 8px; background:#0F172A; color:#fff; border-radius:4px; font-size:12px; text-decoration:none;">View in Gallery</a>` : "") +
              `<button type="button" onclick="window.deleteMapPin('${safeId}')" style="padding:4px 8px; background:#EF4444; color:#fff; border:none; border-radius:4px; font-size:12px; cursor:pointer;">Delete</button>` +
            `</div>` +
          `</div>`
        );
        activeInfoWindow.open(gMap, marker);
      });
      pinMarkers.set(p.id, marker);
    });
  }

  async function refreshMapPins() {
    try {
      const res = await fetch("/api/detections/pins");
      if (!res.ok) return;
      const data = await res.json();
      renderGoogleMapPins(data.pins || []);
    } catch (_err) {}
  }

  function updatePinModeBanner() {
    const banner = document.getElementById("pin-mode-banner");
    const label = document.getElementById("pin-mode-label");
    if (!banner || !label) return;
    if (activePinClass) {
      label.textContent = `Pin Mode: ${activePinClass} — Click map to place pin`;
      banner.removeAttribute("hidden");
      if (gMap) gMap.setOptions({ draggableCursor: "crosshair" });
    } else {
      banner.setAttribute("hidden", "");
      if (gMap) gMap.setOptions({ draggableCursor: null });
    }
  }

  async function loadSubicIlayaBoundary(map) {
    try {
      const res = await fetch("/assets/subic_ilaya_boundary.geojson");
      if (res.ok) {
        map.data.addGeoJson(await res.json());
        map.data.setStyle({ strokeColor: "#0EA5E9", strokeWeight: 3, strokeOpacity: 0.95, fillColor: "#0EA5E9", fillOpacity: 0.12, clickable: false });
        return;
      }
    } catch (_err) {}
    new google.maps.Polygon({
      paths: SUBIC_ILAYA_FALLBACK_POLYGON,
      strokeColor: "#0EA5E9",
      strokeOpacity: 0.95,
      strokeWeight: 3,
      fillColor: "#0EA5E9",
      fillOpacity: 0.12,
      clickable: false,
      map,
    });
  }

  window.initDislocateGoogleMap = function () {
    const mapEl = document.getElementById("google-map");
    const fallbackEl = document.getElementById("map-key-warning");
    if (!mapEl) return;
    if (fallbackEl) fallbackEl.setAttribute("hidden", "");

    gMap = new google.maps.Map(mapEl, {
      center: SUBIC_ILAYA_CENTER,
      zoom: 15,
      mapTypeId: "hybrid",
      disableDefaultUI: true,
      mapTypeControl: true,
      mapTypeControlOptions: { position: google.maps.ControlPosition.TOP_RIGHT },
    });

    droneTrail = new google.maps.Polyline({
      path: droneTrailCoords,
      geodesic: true,
      strokeColor: "#0EA5E9",
      strokeOpacity: 0.95,
      strokeWeight: 3,
      map: gMap,
    });

    loadSubicIlayaBoundary(gMap);

    gMap.addListener("click", async (event) => {
      if (!activePinClass) return;
      try {
        const res = await fetch("/api/detections/pins", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin_class: activePinClass, lat: event.latLng.lat(), lon: event.latLng.lng() }),
        });
        if (res.ok) {
          await refreshMapPins();
          refreshStatus();
        }
      } catch (_err) {}
    });

    refreshMapPins();
    refreshImportedTrack();
    if (lastStatus) {
      updateDroneOnMap(
        lastStatus.gps_connected,
        lastStatus.drone_gps,
        lastStatus.telemetry_source || lastStatus.active_source || "none"
      );
    }
  };

  function initMapPage() {
    if (!PATH.startsWith("/map")) return;

    window.setPinMode = function (disasterClass) {
      activePinClass = activePinClass === disasterClass ? null : disasterClass;
      updatePinModeBanner();
      const menu = document.getElementById("pin-menu");
      if (menu) menu.setAttribute("hidden", "");
    };
    window.cancelPinMode = function () { activePinClass = null; updatePinModeBanner(); };
    window.togglePinMenu = function () {
      const menu = document.getElementById("pin-menu");
      const btn = document.getElementById("pin-toggle-btn");
      if (!menu || !btn) return;
      const isHidden = menu.hasAttribute("hidden");
      if (isHidden) { menu.removeAttribute("hidden"); btn.setAttribute("aria-expanded", "true"); }
      else { menu.setAttribute("hidden", ""); btn.setAttribute("aria-expanded", "false"); }
    };
    window.adjustMapZoom = function (delta) { if (gMap) gMap.setZoom((gMap.getZoom() || 15) + delta); };
    window.recenterSubicIlaya = function () { if (gMap) { gMap.panTo(SUBIC_ILAYA_CENTER); gMap.setZoom(15); } };
    window.centerOnDrone = function () { if (gMap && droneMarker) gMap.panTo(droneMarker.getPosition()); };
    window.deleteMapPin = async function (pinId) {
      try {
        const res = await fetch(`/api/detections/pins/${encodeURIComponent(pinId)}`, { method: "DELETE" });
        if (res.ok) {
          if (activeInfoWindow) activeInfoWindow.close();
          await refreshMapPins();
          refreshStatus();
          refreshMiniGallery();
        }
      } catch (_err) {}
    };

    // Import Neo / DJI log (.SRT / .MP4 / .MOV / .CSV / .JSON / .TXT) + 1:1 GPS Sync
    const fileInput = document.getElementById("telemetry-file-input");
    if (fileInput) {
      fileInput.addEventListener("change", async () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) return;
        const form = new FormData();
        form.append("file", file);

        setMapFeedback(`Parsing ${file.name}...`, false);
        try {
          const res = await fetch("/api/telemetry/import", { method: "POST", body: form });
          const data = await res.json();
          if (!res.ok) {
            setMapFeedback(data.detail || "Failed to import flight log.", true);
            fileInput.value = "";
            return;
          }
          drawImportedTrack(data.points || []);
          await refreshMapPins();
          setMapFeedback(
            `Loaded ${data.point_count} pts · ${data.gallery_synced || 0} auto-captures & pins GPS-synced`,
            false
          );
          refreshStatus();
        } catch (_err) {
          setMapFeedback("Upload failed while importing log.", true);
        } finally {
          fileInput.value = "";
        }
      });
    }

    window.startTelemetryReplay = async function () {
      const speedEl = document.getElementById("replay-speed-select");
      const speed = speedEl ? parseFloat(speedEl.value) : 2.0;
      droneTrailCoords = [];
      if (droneTrail) droneTrail.setPath([]);

      try {
        const res = await fetch("/api/telemetry/replay/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ speed }),
        });
        const data = await res.json();
        if (!res.ok) {
          setMapFeedback(data.detail || "Cannot start replay.", true);
          return;
        }
        setMapFeedback(`Replay started at ${speed}x (${data.total_points || data.point_count} pts).`, false);
        refreshStatus();
      } catch (_err) {
        setMapFeedback("Failed to start replay.", true);
      }
    };

    window.triggerAutoPin = async function () {
      try {
        const res = await fetch("/api/telemetry/auto-pin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
        });
        const data = await res.json();
        if (!res.ok) return setMapFeedback(data.detail || "Auto-pin failed.", true);
        await refreshMapPins();
        setMapFeedback(`GPS-synced ${data.gallery_synced || 0} un-geotagged auto-captures & pins.`, false);
      } catch (_err) {
        setMapFeedback("Auto-pin request failed.", true);
      }
    };

    setTimeout(() => {
      if (!gMap) {
        const warning = document.getElementById("map-key-warning");
        if (warning) warning.removeAttribute("hidden");
      }
    }, 2500);

    refreshMapPins();
    refreshImportedTrack();
  }

  // ---------------------------------------------------------------------------
  // 6. Settings Page
  // ---------------------------------------------------------------------------
  async function refreshSystemInfo() {
    if (!PATH.startsWith("/settings")) return;
    try {
      const res = await fetch("/api/system/info");
      if (!res.ok) return;
      const info = await res.json();

      const modelText = document.getElementById("settings-model-text");
      const modelSub = document.getElementById("settings-model-sub");
      if (modelText) {
        modelText.textContent = info.model_loaded
          ? `${info.model_mode || info.model_name} · Conf ≥ ${(info.conf_threshold || 0.35).toFixed(2)}`
          : "No AI Model Found";
      }
      if (modelSub) {
        modelSub.textContent = info.model_loaded ? `${info.device_label}` : info.model_mode || "Pass-Through Mode";
        modelSub.className = `font-label text-label-md ${info.model_loaded ? "text-live" : "text-landslide"}`;
      }

      const diskText = document.getElementById("settings-disk-text");
      const diskSub = document.getElementById("settings-disk-sub");
      if (diskText) diskText.textContent = `${info.free_disk_gb} GB Free`;
      if (diskSub) diskSub.textContent = `${info.photo_count || 0} Photos · ${info.video_count || 0} Videos · ${info.pin_count || 0} Pins`;

      const sysMetrics = document.getElementById("settings-sys-metrics");
      if (sysMetrics) {
        const battStr = info.battery_available ? `Batt ${Math.round(info.battery_percent)}%` : "AC Power";
        sysMetrics.textContent = `CPU ${Math.round(info.cpu_percent || 0)}% · RAM ${Math.round(info.ram_percent || 0)}% · ${battStr}`;
      }
    } catch (_err) {}
  }

  async function loadCaptureSettings() {
    const input = document.getElementById("capture-dir-input");
    if (!input) return;
    try {
      const res = await fetch("/api/settings");
      if (!res.ok) return;
      input.value = (await res.json()).capture_dir || "";
    } catch (_err) {}
  }

  function initSettingsPage() {
    if (!PATH.startsWith("/settings")) return;
    loadCaptureSettings();
    refreshSystemInfo();

    const saveBtn = document.getElementById("save-capture-dir-btn");
    const dirInput = document.getElementById("capture-dir-input");
    const dirFeedback = document.getElementById("capture-dir-feedback");

    if (saveBtn && dirInput) {
      saveBtn.addEventListener("click", async () => {
        const newPath = dirInput.value.trim();
        if (!newPath) return;
        try {
          const res = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ capture_dir: newPath }),
          });
          const data = await res.json();
          if (!res.ok) {
            if (dirFeedback) {
              dirFeedback.textContent = data.detail || "Failed to update folder.";
              dirFeedback.className = "font-mono text-mono-sm text-collapsed";
            }
            return;
          }
          dirInput.value = data.capture_dir;
          if (dirFeedback) {
            dirFeedback.textContent = `Saved: ${data.capture_dir}`;
            dirFeedback.className = "font-mono text-mono-sm text-live";
          }
          refreshStatus();
          refreshSystemInfo();
          refreshMiniGallery();
        } catch (_err) {
          if (dirFeedback) {
            dirFeedback.textContent = "Error saving capture path.";
            dirFeedback.className = "font-mono text-mono-sm text-collapsed";
          }
        }
      });
    }

    window.confirmExport = async function () {
      const statusEl = document.getElementById("export-status");
      if (statusEl) statusEl.textContent = "Bundling photos, bounding boxes, metadata, videos, GPS pins & stats...";
      try {
        const res = await fetch("/api/mission/export", { method: "POST" });
        const data = await res.json();
        if (!res.ok) {
          if (statusEl) statusEl.textContent = data.detail || "Export failed.";
          return;
        }
        if (statusEl) statusEl.textContent = `Exported ${data.filename} (${data.frame_count} photos, ${data.video_count} videos, ${data.pin_count} pins).`;
        const a = document.createElement("a");
        a.href = data.url;
        a.download = data.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
      } catch (_err) {
        if (statusEl) statusEl.textContent = "Export error.";
      }
    };

    const purgeModal = document.getElementById("purge-modal");
    const openPurgeBtn = document.getElementById("purge-captures-btn");
    const cancelPurgeBtn = document.getElementById("cancel-purge-btn");
    const confirmPurgeBtn = document.getElementById("confirm-purge-btn");

    if (openPurgeBtn && purgeModal) openPurgeBtn.addEventListener("click", () => purgeModal.removeAttribute("hidden"));
    if (cancelPurgeBtn && purgeModal) cancelPurgeBtn.addEventListener("click", () => purgeModal.setAttribute("hidden", ""));
    if (confirmPurgeBtn && purgeModal) {
      confirmPurgeBtn.addEventListener("click", async () => {
        const statusEl = document.getElementById("export-status");
        try {
          const res = await fetch("/api/mission/purge?confirm=true", { method: "DELETE" });
          const data = await res.json();
          purgeModal.setAttribute("hidden", "");
          if (!res.ok) {
            if (statusEl) statusEl.textContent = data.detail || "Purge failed.";
            return;
          }
          if (statusEl) statusEl.textContent = `Purge complete (${data.deleted_files} captured files removed, pins & logs cleared).`;
          refreshStatus();
          refreshSystemInfo();
          refreshMiniGallery();
        } catch (_err) {
          purgeModal.setAttribute("hidden", "");
          if (statusEl) statusEl.textContent = "Purge request failed.";
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    updateHeaderClock();
    setInterval(updateHeaderClock, 1000);

    const miniAiImg = document.getElementById("mini-ai-img");
    if (miniAiImg && !PATH.startsWith("/ai-capture")) {
      miniAiImg.src = "/api/stream/video?boxes=1&scale=0.5";
    }

    initAiCapturePage();
    initGalleryPage();
    initMapPage();
    initSettingsPage();

    refreshStatus();
    refreshMiniGallery();
    setInterval(refreshStatus, 1000);
    setInterval(refreshSystemInfo, 4000);
    setInterval(refreshMiniGallery, 6000);
    if (PATH.startsWith("/map")) {
      setInterval(refreshMapPins, 5000);
    }
  });
})();
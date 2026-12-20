/* DISLOCATE Local GCS Frontend Client */
(function () {
  "use strict";

  const PATH = window.location.pathname;
  const SUBIC_ILAYA_CENTER = { lat: 13.9656, lng: 120.9374 };

  // Approximate Barangay Subic Ilaya, Agoncillo, Batangas boundary polygon
  // (Automatically replaced if /assets/subic_ilaya_boundary.geojson is provided)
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
  let lastStatus = null;

  // Google Maps state
  let gMap = null;
  let droneMarker = null;
  let droneTrail = null;
  let droneTrailCoords = [];
  let pinMarkers = new Map();
  let activePinClass = null;
  let activeInfoWindow = null;

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&")
      .replace(/</g, "<")
      .replace(/>/g, ">")
      .replace(/"/g, """);
  }

  function disasterColor(cls) {
    const key = String(cls || "").toLowerCase();
    if (key.includes("damage") || key.includes("collapse")) return { hex: "#EF4444", bg: "bg-collapsed", border: "border-collapsed" };
    if (key.includes("flood")) return { hex: "#0EA5E9", bg: "bg-flooded", border: "border-flooded" };
    if (key.includes("landslide")) return { hex: "#F59E0B", bg: "bg-landslide", border: "border-landslide" };
    if (key.includes("survivor")) return { hex: "#10B981", bg: "bg-live", border: "border-live" };
    return { hex: "#64748B", bg: "bg-light-outline", border: "border-light-outline" };
  }

  // ---------------------------------------------------------------------------
  // 1. Real-Time Host Clock (All Pages)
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

  // ---------------------------------------------------------------------------
  // 2. Shared Status Polling (Battery, RTMP, AI Model, Stream Time, GPS)
  // ---------------------------------------------------------------------------
  function updateHeaderStatus(data) {
    // Host Battery (real psutil sensor)
    const battText = document.getElementById("header-battery-text");
    const battIcon = document.getElementById("header-battery-icon");
    if (battText) {
      if (data.battery_available && data.battery_percent !== null && data.battery_percent !== undefined) {
        battText.textContent = `${Math.round(data.battery_percent)}%${data.battery_plugged ? " ⚡" : ""}`;
        if (battIcon) {
          battIcon.textContent = data.battery_plugged
            ? "battery_charging_full"
            : data.battery_percent <= 20
              ? "battery_alert"
              : "battery_5_bar";
          battIcon.className = `material-symbols-outlined text-title-sm ${
            data.battery_percent <= 20 ? "text-collapsed" : data.battery_plugged ? "text-live" : "text-light-on-surface-variant"
          }`;
        }
      } else {
        battText.textContent = "AC / N/A";
        if (battIcon) {
          battIcon.textContent = "power";
          battIcon.className = "material-symbols-outlined text-title-sm text-light-on-surface-variant";
        }
      }
    }

    // Header RTMP status dot & pill
    const rtmpDot = document.getElementById("header-rtmp-dot");
    const rtmpLabel = document.getElementById("header-rtmp-label");
    if (rtmpDot) {
      rtmpDot.className = `inline-block w-2.5 h-2.5 rounded-full ${data.rtmp_live ? "bg-live" : "bg-collapsed"}`;
    }
    if (rtmpLabel) {
      rtmpLabel.textContent = data.rtmp_live ? `RTMP Live · ${data.fps} FPS` : "RTMP Disconnected";
      rtmpLabel.className = `font-label text-label-sm ${data.rtmp_live ? "text-live" : "text-collapsed"}`;
    }

    // Header AI Model pill
    const modelBadge = document.getElementById("header-model-badge");
    if (modelBadge) {
      modelBadge.textContent = data.model_loaded ? `AI: ${data.model_name}` : "AI: No Model";
      modelBadge.className = `px-gutter-sm py-gutter-xs rounded border font-mono text-mono-sm ${
        data.model_loaded
          ? "bg-live-container text-live border-live"
          : "bg-landslide/15 text-landslide-container border-landslide"
      }`;
    }

    // Stream time across all pages (00:00 when disconnected)
    document.querySelectorAll("[data-stream-time]").forEach((el) => {
      const prefix = el.dataset.prefix || "";
      el.textContent = `${prefix}${data.stream_elapsed || "00:00"}`;
    });

    // Mini AI preview offline badge
    const miniAiStatus = document.getElementById("mini-ai-status");
    if (miniAiStatus) {
      miniAiStatus.textContent = data.rtmp_live ? "LIVE" : "NO STREAM";
      miniAiStatus.className = `font-label text-label-sm ${data.rtmp_live ? "text-live" : "text-collapsed"}`;
    }

    // Mini Map GPS & Pin summary
    const miniMapGps = document.getElementById("mini-map-gps");
    if (miniMapGps) {
      if (data.gps_connected && data.drone_gps) {
        miniMapGps.textContent = `GPS: ${data.drone_gps.lat.toFixed(5)}, ${data.drone_gps.lon.toFixed(5)}`;
        miniMapGps.className = "font-mono text-mono-sm text-live truncate";
      } else {
        miniMapGps.textContent = "Drone GPS: Disconnected";
        miniMapGps.className = "font-mono text-mono-sm text-collapsed truncate";
      }
    }
    const miniMapPins = document.getElementById("mini-map-pins");
    if (miniMapPins) {
      miniMapPins.textContent = `${data.pin_count || 0} Pins`;
    }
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

      if (countLabel) {
        countLabel.textContent = `GALLERY (${data.total_count || 0})`;
      }
      if (!grid) return;

      if (items.length === 0) {
        grid.innerHTML =
          '<div class="col-span-3 flex items-center justify-center h-20 rounded border border-dashed border-light-outline-variant text-light-on-surface-variant text-body-sm">No captures yet</div>';
        return;
      }

      grid.innerHTML = items
        .slice(0, 6)
        .map((item) => {
          const conf = item.confidence !== null && item.confidence !== undefined ? Number(item.confidence).toFixed(2) : "MAN";
          return (
            `<a href="/gallery" class="relative rounded-sm overflow-hidden bg-tactical-map border border-tactical-map-border h-16">` +
            `<img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.filename)}" class="w-full h-full object-cover">` +
            `<span class="font-mono text-mono-sm absolute bottom-0.5 right-0.5 px-1 rounded-sm bg-tactical-map/90 text-on-tactical-map tabular-nums">${conf}</span>` +
            `</a>`
          );
        })
        .join("");
    } catch (_err) {}
  }

  async function refreshStatus() {
    try {
      const res = await fetch("/api/status");
      if (!res.ok) return;
      const data = await res.json();
      lastStatus = data;

      updateHeaderStatus(data);

      // AI Capture page live bindings
      if (PATH.startsWith("/ai-capture")) {
        const savedStatus = document.getElementById("saved-status");
        if (savedStatus) {
          savedStatus.textContent = `${data.photo_count || 0} Photos · ${data.video_count || 0} Videos`;
        }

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
            ? `Conf ≥ ${(data.conf_threshold || 0.7).toFixed(2)} · ${data.fps} FPS`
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

      // Map page drone GPS update
      if (PATH.startsWith("/map")) {
        updateDroneOnMap(data.gps_connected, data.drone_gps);
      }

      // Settings page RTMP & GPS cards
      if (PATH.startsWith("/settings")) {
        const rtmpUrlEl = document.getElementById("settings-rtmp-url");
        const rtmpBadgeEl = document.getElementById("settings-rtmp-badge");
        const headerBadge = document.getElementById("settings-header-badge");
        if (rtmpUrlEl) rtmpUrlEl.textContent = data.rtmp_url || "rtmp://127.0.0.1:1935/live/drone";
        if (rtmpBadgeEl) {
          rtmpBadgeEl.textContent = data.rtmp_live ? `Live (${data.fps} FPS)` : "Disconnected";
          rtmpBadgeEl.className = `font-label text-label-md px-gutter-sm py-gutter-xs rounded shrink-0 ${
            data.rtmp_live ? "bg-live text-light-on-primary" : "bg-collapsed text-light-on-primary"
          }`;
        }
        if (headerBadge) {
          headerBadge.innerHTML =
            `<span class="w-2 h-2 rounded-full ${data.rtmp_live ? "bg-live" : "bg-collapsed"}"></span>` +
            `<span class="text-label-md">${data.rtmp_live ? "RTMP Connected" : "RTMP Disconnected"}</span>`;
          headerBadge.className = `inline-flex items-center gap-gutter-xs px-gutter-md py-gutter-xs rounded-full border font-label shrink-0 ${
            data.rtmp_live
              ? "bg-live-container text-live border-live"
              : "bg-light-error-container text-light-error border-collapsed"
          }`;
        }

        const hostIpEl = document.getElementById("settings-host-ip");
        const hostIpBadge = document.getElementById("settings-host-ip-badge");
        if (hostIpEl) hostIpEl.textContent = `Host LAN/Hotspot IP: ${data.hotspot_ip || "127.0.0.1"}`;
        if (hostIpBadge) {
          const online = data.hotspot_ip && data.hotspot_ip !== "127.0.0.1";
          hostIpBadge.textContent = online ? "Network Ready" : "Localhost Only";
        }

        const gpsCardText = document.getElementById("settings-gps-text");
        const gpsCardSub = document.getElementById("settings-gps-sub");
        if (gpsCardText && gpsCardSub) {
          if (data.gps_connected && data.drone_gps) {
            gpsCardText.textContent = `${data.drone_gps.lat.toFixed(6)}, ${data.drone_gps.lon.toFixed(6)}`;
            gpsCardSub.textContent = `Connected${data.drone_gps.alt !== null ? ` · Alt ${data.drone_gps.alt}m` : ""}`;
            gpsCardSub.className = "font-label text-label-md text-live";
          } else {
            gpsCardText.textContent = "No GPS Telemetry";
            gpsCardSub.textContent = "Disconnected (POST /api/telemetry/gps)";
            gpsCardSub.className = "font-label text-label-md text-collapsed";
          }
        }
      }
    } catch (_err) {
      // Backend unreachable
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
    if (mainImg) {
      mainImg.src = "/api/stream/video?boxes=1";
    }

    function showFeedback(msg, isError) {
      if (!feedback) return;
      feedback.textContent = msg;
      feedback.className = `font-mono text-mono-sm ${isError ? "text-collapsed" : "text-live"}`;
    }

    window.toggleBoxes = function () {
      const checked = document.getElementById("hide-boxes-toggle")?.checked;
      if (mainImg) {
        mainImg.src = `/api/stream/video?boxes=${checked ? 0 : 1}&t=${Date.now()}`;
      }
    };

    window.capturePhoto = async function () {
      try {
        const res = await fetch("/api/capture/photo", { method: "POST" });
        const data = await res.json();
        if (!res.ok) {
          showFeedback(data.detail || "Cannot capture: no live stream.", true);
          return;
        }
        showFeedback(`Saved ${data.filename}`, false);
        refreshStatus();
        refreshMiniGallery();
      } catch (_err) {
        showFeedback("Capture request failed.", true);
      }
    };

    window.toggleRecord = async function () {
      try {
        const res = await fetch("/api/capture/record/toggle", { method: "POST" });
        const data = await res.json();
        if (!res.ok) {
          showFeedback(data.detail || "Cannot record: no live stream.", true);
          return;
        }
        showFeedback(data.recording ? `Recording ${data.filename}...` : `Saved video ${data.filename}`, false);
        refreshStatus();
      } catch (_err) {
        showFeedback("Recording request failed.", true);
      }
    };
  }

  // ---------------------------------------------------------------------------
  // 4. Gallery Page (Real Captures Only)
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
    const gpsText =
      item.lat !== null && item.lat !== undefined && item.lon !== null && item.lon !== undefined
        ? ` · GPS ${Number(item.lat).toFixed(5)}, ${Number(item.lon).toFixed(5)}`
        : " · No GPS";
    const confText =
      item.confidence !== null && item.confidence !== undefined
        ? ` (${Number(item.confidence).toFixed(2)})`
        : "";
    if (metaEl) metaEl.textContent = `${item.filename} · ${item.class}${confText}${gpsText}`;
    if (timeEl) timeEl.textContent = item.timestamp || item.time_label || "";
  }

  async function fetchGallery() {
    const grid = document.getElementById("thumb-grid");
    const heading = document.getElementById("gallery-heading");
    if (!grid) return;

    try {
      const res = await fetch(
        `/api/gallery?category=${encodeURIComponent(currentFilter)}&sort=${encodeURIComponent(currentSort)}`
      );
      if (!res.ok) return;
      const data = await res.json();
      const items = data.items || [];

      if (heading) {
        heading.textContent = `Captured Dataset Gallery (${items.length}/${data.total_count || 0} frames)`;
      }

      grid.innerHTML = "";
      if (items.length === 0) {
        grid.innerHTML =
          '<div class="col-span-2 flex flex-col items-center justify-center p-gutter-xl rounded-md border border-dashed border-light-outline-variant text-center text-light-on-surface-variant text-body-sm">No captured photos yet. Connect a DJI RTMP stream and capture frames in AI Capture.</div>';
        selectGalleryItem(null, null);
        return;
      }

      items.forEach((item, idx) => {
        const style = disasterColor(item.class);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className =
          idx === 0
            ? "thumb-card text-left rounded-md border-2 border-light-primary p-gutter-xs bg-light-surface-container-lowest flex flex-col gap-gutter-xs"
            : "thumb-card text-left rounded-md border border-light-outline-variant p-gutter-xs bg-light-surface-container-lowest hover:border-light-primary flex flex-col gap-gutter-xs";
        btn.onclick = () => selectGalleryItem(item, btn);

        const confBadge =
          item.confidence !== null && item.confidence !== undefined
            ? Number(item.confidence).toFixed(2)
            : "MANUAL";

        btn.innerHTML =
          `<div class="relative h-14 rounded-sm overflow-hidden bg-tactical-map">` +
          `<img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.filename)}" class="w-full h-full object-cover">` +
          `<span class="font-mono text-mono-sm absolute bottom-1 right-1 px-gutter-xs rounded-sm bg-tactical-map/90 text-on-tactical-map tabular-nums">${confBadge}</span>` +
          `</div>` +
          `<div class="flex items-center gap-gutter-xs">` +
          `<span class="w-2 h-2 rounded-full ${style.bg} shrink-0"></span>` +
          `<span class="font-title text-title-sm text-light-on-surface truncate">${escapeHtml(item.class)}</span>` +
          `</div>` +
          `<span class="font-mono text-mono-sm text-light-on-surface-variant truncate">${escapeHtml(item.filename)}</span>`;
        grid.appendChild(btn);

        if (idx === 0) selectGalleryItem(item, btn);
      });
    } catch (_err) {}
  }

  function initGalleryPage() {
    if (!PATH.startsWith("/gallery")) return;

    window.filterGallery = function (filterClass, tabBtn) {
      currentFilter = filterClass.toLowerCase();
      document.querySelectorAll(".filter-tab").forEach((t) => {
        t.setAttribute("aria-selected", "false");
        t.className =
          "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label transition-colors duration-state-change";
      });
      if (tabBtn) {
        tabBtn.setAttribute("aria-selected", "true");
        tabBtn.className =
          "filter-tab px-gutter-md py-gutter-xs rounded-full bg-light-primary text-light-on-primary font-label transition-colors duration-state-change";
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
  // 5. Google Maps Page: Subic Ilaya Boundary, Drone GPS, & Manual Pinning
  // ---------------------------------------------------------------------------
  function updateDroneOnMap(gpsConnected, gps) {
    const hudGps = document.getElementById("map-gps-status");
    if (hudGps) {
      if (gpsConnected && gps) {
        hudGps.textContent = `Drone GPS: ${gps.lat.toFixed(6)}, ${gps.lon.toFixed(6)}${gps.alt !== null ? ` · ${gps.alt}m` : ""}`;
        hudGps.className = "font-mono text-mono-sm tabular-nums text-live";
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
    if (!droneMarker) {
      droneMarker = new google.maps.Marker({
        position: pos,
        map: gMap,
        title: "Live Drone Position",
        icon: {
          path: google.maps.SymbolPath.FORWARD_CLOSED_ARROW,
          scale: 6,
          fillColor: "#0EA5E9",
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
    if (counter) counter.textContent = `${pins.length} Pins Active`;
    if (!gMap || typeof google === "undefined" || !google.maps) return;

    const activeIds = new Set(pins.map((p) => p.id));
    for (const [id, marker] of pinMarkers.entries()) {
      if (!activeIds.has(id)) {
        marker.setMap(null);
        pinMarkers.delete(id);
      }
    }

    pins.forEach((p) => {
      if (p.lat === null || p.lat === undefined || p.lon === null || p.lon === undefined) return;
      if (pinMarkers.has(p.id)) return;

      const style = disasterColor(p.class);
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
        if (!activeInfoWindow) activeInfoWindow = new google.maps.InfoWindow();
        const safeId = escapeHtml(p.id);
        activeInfoWindow.setContent(
          `<div style="font-family: 'Instrument Sans', sans-serif; color:#0F172A; min-width:170px;">` +
            `<div style="font-weight:700; margin-bottom:4px;">${escapeHtml(p.class)}</div>` +
            `<div style="font-size:12px; color:#45464D;">Source: ${escapeHtml(p.source)}</div>` +
            `<div style="font-size:12px; color:#45464D;">Coords: ${Number(p.lat).toFixed(5)}, ${Number(p.lon).toFixed(5)}</div>` +
            `<div style="font-size:12px; color:#45464D;">Time: ${escapeHtml(p.timestamp || "")}</div>` +
            (p.notes ? `<div style="font-size:12px; margin-top:4px;">Notes: ${escapeHtml(p.notes)}</div>` : "") +
            `<button type="button" onclick="window.deleteMapPin('${safeId}')" style="margin-top:8px; padding:4px 8px; background:#EF4444; color:#fff; border:none; border-radius:4px; font-size:12px; cursor:pointer;">Delete Pin</button>` +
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
      label.textContent = `Pin Mode: ${activePinClass} — Click anywhere on the map to place pin`;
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
        const geojson = await res.json();
        map.data.addGeoJson(geojson);
        map.data.setStyle({
          strokeColor: "#0EA5E9",
          strokeWeight: 3,
          strokeOpacity: 0.95,
          fillColor: "#0EA5E9",
          fillOpacity: 0.12,
          clickable: false,
        });
        return;
      }
    } catch (_err) {}

    // Fallback Subic Ilaya boundary polygon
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
      strokeOpacity: 0.9,
      strokeWeight: 3,
      map: gMap,
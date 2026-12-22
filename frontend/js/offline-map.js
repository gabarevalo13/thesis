/**
 * DISLOCATE Offline Leaflet Map Controller (Lazy Fallback)
 * Only activates when Google Maps is unavailable, timed out, or offline.
 */
(function () {
  "use strict";

  const SUBIC_CENTER = [13.9656, 120.9374];
  const SUBIC_DEFAULT_ZOOM = 15;
  const SUBIC_ILAYA_FALLBACK_POLYGON = [
    [13.9728, 120.9285],
    [13.9735, 120.9388],
    [13.9702, 120.9462],
    [13.9622, 120.9475],
    [13.9574, 120.9410],
    [13.9582, 120.9312],
    [13.9650, 120.9268],
  ];

  let map = null;
  let syncTimer = null;
  let activeLayerName = "satellite";
  let satelliteLayer = null;
  let streetLayer = null;
  let boundaryLayer = null;
  let pinsLayerGroup = null;
  let droneMarker = null;
  let liveTrailLine = null;
  let importedTrackLine = null;
  let importedStartMarker = null;

  let lastDronePos = null;
  let liveTrailCoords = [];
  let activePinClass = null;
  let lastPinsSignature = "";
  let lastTrackSignature = "";
  let tileErrorCount = 0;

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "\u0026amp;")
      .replace(/</g, "\u0026lt;")
      .replace(/>/g, "\u0026gt;")
      .replace(/"/g, "\u0026quot;")
      .replace(/'/g, "\u0026#39;");
  }

  function colorForClass(cls) {
    const key = String(cls || "").toLowerCase();
    if (key.includes("damage") || key.includes("collapse")) return "#EF4444";
    if (key.includes("flood")) return "#0EA5E9";
    if (key.includes("landslide")) return "#F59E0B";
    if (key.includes("survivor")) return "#EC4899";
    if (key.includes("debris")) return "#A855F7";
    if (key.includes("passable") || key.includes("road")) return "#10B981";
    if (key.includes("track start")) return "#10B981";
    if (key.includes("track end")) return "#334155";
    if (key.includes("track waypoint")) return "#F59E0B";
    if (key.includes("geo-synced")) return "#06B6D4";
    return "#64748B";
  }

  function setNotice(message) {
    const notice = document.getElementById("offline-tiles-notice");
    if (!notice) return;
    notice.textContent = message;
    notice.hidden = false;
  }

  function hasValidCoords(obj) {
    if (!obj || obj.lat === null || obj.lat === undefined || obj.lon === null || obj.lon === undefined) {
      return false;
    }
    return Number.isFinite(Number(obj.lat)) && Number.isFinite(Number(obj.lon));
  }

  function updatePinModeBanner() {
    const banner = document.getElementById("pin-mode-banner");
    const label = document.getElementById("pin-mode-label");
    if (!banner || !label) return;
    if (activePinClass) {
      label.textContent = `Pin Mode: ${activePinClass} — Click map to place pin`;
      banner.hidden = false;
      if (map) map.getContainer().style.cursor = "crosshair";
    } else {
      banner.hidden = true;
      if (map) map.getContainer().style.cursor = "";
    }
  }

  function bindOfflineHudControls() {
    window.togglePinMenu = function () {
      const menu = document.getElementById("pin-menu");
      const btn = document.getElementById("pin-toggle-btn");
      if (!menu) return;
      menu.hidden = !menu.hidden;
      if (btn) btn.setAttribute("aria-expanded", String(!menu.hidden));
    };

    window.setPinMode = function (disasterClass) {
      activePinClass = activePinClass === disasterClass ? null : disasterClass;
      const menu = document.getElementById("pin-menu");
      if (menu) menu.hidden = true;
      updatePinModeBanner();
    };

    window.cancelPinMode = function () {
      activePinClass = null;
      updatePinModeBanner();
    };

    window.centerOnDrone = function () {
      if (!map) return;
      if (lastDronePos) {
        map.setView(lastDronePos, Math.max(map.getZoom(), 17), { animate: true });
      } else {
        const fb = document.getElementById("telemetry-feedback");
        if (fb) fb.textContent = "No active drone GPS fix yet.";
      }
    };

    window.recenterSubicIlaya = function () {
      if (!map) return;
      if (boundaryLayer) {
        map.fitBounds(boundaryLayer.getBounds(), { padding: [24, 24] });
      } else {
        map.setView(SUBIC_CENTER, SUBIC_DEFAULT_ZOOM, { animate: true });
      }
    };

    window.adjustMapZoom = function (delta) {
      if (!map) return;
      map.setZoom(map.getZoom() + delta);
    };

    window.toggleMapLayer = function () {
      if (!map) return;
      const btnLabel = document.getElementById("layer-toggle-label");
      if (activeLayerName === "satellite") {
        map.removeLayer(satelliteLayer);
        streetLayer.addTo(map);
        activeLayerName = "street";
        if (btnLabel) btnLabel.textContent = "Street";
      } else {
        map.removeLayer(streetLayer);
        satelliteLayer.addTo(map);
        activeLayerName = "satellite";
        if (btnLabel) btnLabel.textContent = "Satellite";
      }
    };

    window.deleteMapPin = async function (pinId) {
      try {
        const res = await fetch(`/api/detections/pins/${encodeURIComponent(pinId)}`, {
          method: "DELETE",
        });
        if (res.ok) {
          if (map) map.closePopup();
          lastPinsSignature = "";
          await syncMapState();
        }
      } catch (_err) {}
    };
  }

  async function loadBoundaryGeoJson() {
    const urls = [
      "/data/subic_ilaya_boundary.geojson",
      "/assets/subic_ilaya_boundary.geojson",
    ];
    for (const url of urls) {
      try {
        const res = await fetch(url);
        if (!res.ok) continue;
        const geojson = await res.json();
        boundaryLayer = L.geoJSON(geojson, {
          interactive: false,
          style: {
            color: "#0EA5E9",
            weight: 3,
            dashArray: "6 6",
            fillColor: "#0EA5E9",
            fillOpacity: 0.12,
          },
        }).addTo(map);
        return;
      } catch (_err) {}
    }

    boundaryLayer = L.polygon(SUBIC_ILAYA_FALLBACK_POLYGON, {
      interactive: false,
      color: "#0EA5E9",
      weight: 3,
      dashArray: "6 6",
      fillColor: "#0EA5E9",
      fillOpacity: 0.12,
    }).addTo(map);
  }

  function renderPins(pins) {
    if (!pinsLayerGroup || !Array.isArray(pins)) return;

    const pendingCount = pins.filter((p) => !hasValidCoords(p)).length;
    const counter = document.getElementById("pin-counter");
    if (counter) {
      counter.textContent = pendingCount > 0
        ? `${pins.length} Pins (${pendingCount} No GPS)`
        : `${pins.length} Pins Active`;
    }
    const miniPins = document.getElementById("mini-map-pins");
    if (miniPins) miniPins.textContent = `${pins.length} Pins`;

    const sig = JSON.stringify(
      pins.map((p) => [
        p.id || "",
        p.lat ?? null,
        p.lon ?? null,
        p.class || "",
        p.source || "",
        p.photo || "",
        p.notes || "",
        p.coverage_pct ?? null,
      ])
    );
    if (sig === lastPinsSignature) return;
    lastPinsSignature = sig;

    pinsLayerGroup.clearLayers();

    for (const pin of pins) {
      if (!hasValidCoords(pin)) continue;

      const lat = Number(pin.lat);
      const lon = Number(pin.lon);
      const cls = pin.class || "Disaster";
      const color = colorForClass(cls);
      const safeId = escapeHtml(pin.id || "");
      const galleryUrl = pin.photo
        ? `/gallery?photo=${encodeURIComponent(pin.photo)}`
        : "/gallery";

      const photoHtml = pin.photo
        ? `<a href="${escapeHtml(galleryUrl)}" style="display:block;margin:6px 0;"><img src="/captures/auto/${encodeURIComponent(pin.photo)}" alt="${escapeHtml(cls)}" style="width:185px;height:104px;object-fit:cover;border-radius:4px;border:1px solid #CBD5E1;"></a>`
        : "";
      const covHtml = pin.coverage_pct !== null && pin.coverage_pct !== undefined
        ? `<div style="font-size:12px;color:#45464D;">Mask Area: ${Number(pin.coverage_pct).toFixed(1)}%</div>`
        : "";
      const altHtml = pin.alt !== null && pin.alt !== undefined
        ? `<div style="font-size:12px;color:#45464D;">Alt: ${Number(pin.alt).toFixed(1)} m</div>`
        : "";
      const notesHtml = pin.notes
        ? `<div style="font-size:12px;margin-top:4px;">Notes: ${escapeHtml(pin.notes)}</div>`
        : "";
      const deleteBtnHtml = pin.id
        ? `<button type="button" onclick="window.deleteMapPin('${safeId}')" style="padding:4px 8px;background:#EF4444;color:#fff;border:none;border-radius:4px;font-size:12px;cursor:pointer;">Delete</button>`
        : "";
      const galleryBtnHtml = pin.photo
        ? `<a href="${escapeHtml(galleryUrl)}" style="padding:4px 8px;background:#0F172A;color:#fff;border-radius:4px;font-size:12px;text-decoration:none;">View in Gallery</a>`
        : "";

      const marker = L.circleMarker([lat, lon], {
        radius: 8,
        color: "#FFFFFF",
        weight: 2,
        fillColor: color,
        fillOpacity: 0.95,
      });

      marker.bindPopup(
        `<div style="font-family:'Instrument Sans',sans-serif;color:#0F172A;min-width:190px;font-size:12px;line-height:1.4;">
          <div style="font-weight:700;display:flex;align-items:center;gap:6px;margin-bottom:4px;">
            <span style="display:inline-block;width:9px;height:9px;border-radius:9999px;background:${color};"></span>
            ${escapeHtml(cls)}
          </div>
          ${photoHtml}
          <div style="color:#45464D;">Source: ${escapeHtml(pin.source || "manual")}</div>
          ${covHtml}
          <div style="font-family:'Red Hat Mono',monospace;font-size:11px;color:#45464D;">${lat.toFixed(5)}, ${lon.toFixed(5)}</div>
          ${altHtml}
          ${pin.timestamp ? `<div style="color:#45464D;">Time: ${escapeHtml(pin.timestamp)}</div>` : ""}
          ${notesHtml}
          <div style="display:flex;gap:6px;margin-top:8px;">
            ${galleryBtnHtml}
            ${deleteBtnHtml}
          </div>
        </div>`
      );

      marker.addTo(pinsLayerGroup);
    }
  }

  function updateDroneTelemetry(statusData) {
    if (!map || !statusData) return;

    const src = statusData.telemetry_source || statusData.active_source || "none";
    const connected = Boolean(statusData.gps_connected);
    const gps = statusData.drone_gps;

    if (!connected || !hasValidCoords(gps)) {
      if (droneMarker) {
        map.removeLayer(droneMarker);
        droneMarker = null;
      }
      lastDronePos = null;
      if (src === "none" && liveTrailCoords.length > 0) {
        liveTrailCoords = [];
        if (liveTrailLine) liveTrailLine.setLatLngs([]);
      }
      return;
    }

    const lat = Number(gps.lat);
    const lon = Number(gps.lon);
    const fillHex = src === "replay" ? "#F59E0B" : src === "phone_web" ? "#06B6D4" : "#0EA5E9";
    lastDronePos = [lat, lon];

    if (!droneMarker) {
      const icon = L.divIcon({
        className: "",
        iconSize: [18, 18],
        iconAnchor: [9, 9],
        html: `<div id="offline-drone-dot" style="width:18px;height:18px;border-radius:9999px;background:${fillHex};border:3px solid #FFFFFF;box-shadow:0 0 0 4px rgba(14,165,233,0.35);"></div>`,
      });
      droneMarker = L.marker(lastDronePos, { icon, zIndexOffset: 1000 }).addTo(map);
    } else {
      droneMarker.setLatLng(lastDronePos);
      const dot = document.getElementById("offline-drone-dot");
      if (dot) dot.style.background = fillHex;
    }

    const prev = liveTrailCoords[liveTrailCoords.length - 1];
    if (!prev || Math.abs(prev[0] - lat) > 1e-5 || Math.abs(prev[1] - lon) > 1e-5) {
      liveTrailCoords.push(lastDronePos);
      if (liveTrailCoords.length > 500) liveTrailCoords.shift();
      if (liveTrailLine) liveTrailLine.setLatLngs(liveTrailCoords);
    }
  }

  function renderImportedTrack(trackData) {
    if (!map || !trackData) return;
    const pts = Array.isArray(trackData.points)
      ? trackData.points
      : Array.isArray(trackData.track)
      ? trackData.track
      : [];

    const coords = pts
      .filter((p) => hasValidCoords(p))
      .map((p) => [Number(p.lat), Number(p.lon)]);

    const sig = coords.length
      ? `${coords.length}:${coords[0][0]},${coords[0][1]}:${coords[coords.length - 1][0]},${coords[coords.length - 1][1]}`
      : "0";
    if (sig === lastTrackSignature) return;
    lastTrackSignature = sig;

    if (importedTrackLine) {
      map.removeLayer(importedTrackLine);
      importedTrackLine = null;
    }
    if (importedStartMarker) {
      map.removeLayer(importedStartMarker);
      importedStartMarker = null;
    }

    if (coords.length < 2) return;

    importedTrackLine = L.polyline(coords, {
      color: "#F59E0B",
      weight: 3,
      dashArray: "8 6",
      opacity: 0.9,
    }).addTo(map);

    importedStartMarker = L.circleMarker(coords[0], {
      radius: 6,
      color: "#FFFFFF",
      weight: 2,
      fillColor: "#10B981",
      fillOpacity: 1,
    })
      .bindPopup("Imported Track Start")
      .addTo(map);
  }

  async function syncMapState() {
    try {
      const [pinsRes, gpsRes, trackRes] = await Promise.all([
        fetch("/api/detections/pins").catch(() => null),
        fetch("/api/telemetry/gps").catch(() => null),
        fetch("/api/telemetry/track").catch(() => null),
      ]);

      if (pinsRes && pinsRes.ok) {
        const data = await pinsRes.json();
        renderPins(Array.isArray(data) ? data : data.pins || []);
      }

      if (gpsRes && gpsRes.ok) {
        updateDroneTelemetry(await gpsRes.json());
      }

      if (trackRes && trackRes.ok) {
        renderImportedTrack(await trackRes.json());
      }
    } catch (_err) {}
  }

  async function handleMapClick(e) {
    if (!activePinClass) return;
    const { lat, lng } = e.latlng;

    try {
      const res = await fetch("/api/detections/pins", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pin_class: activePinClass,
          lat: Number(lat.toFixed(7)),
          lon: Number(lng.toFixed(7)),
        }),
      });
      if (res.ok) {
        window.cancelPinMode();
        lastPinsSignature = "";
        await syncMapState();
      } else {
        const fb = document.getElementById("telemetry-feedback");
        if (fb) fb.textContent = `Failed to save pin (HTTP ${res.status}).`;
      }
    } catch (_err) {}
  }

  window.activateOfflineLeafletMap = function (reason) {
    const googleEl = document.getElementById("google-map");
    const offlineEl = document.getElementById("offline-map");
    const layerBtn = document.getElementById("layer-toggle-btn");
    const badge = document.getElementById("map-engine-badge");

    if (googleEl) googleEl.hidden = true;
    if (offlineEl) offlineEl.hidden = false;
    if (layerBtn) layerBtn.hidden = false;
    if (badge) {
      badge.textContent = "Offline Tiles";
      badge.className = "font-mono text-mono-sm text-landslide";
    }

    if (reason) {
      console.info("[MAP] Using Offline Leaflet:", reason);
    }

    if (!offlineEl || typeof L === "undefined") {
      if (badge) {
        badge.textContent = "Leaflet Missing";
        badge.className = "font-mono text-mono-sm text-collapsed";
      }
      setNotice("Leaflet JS not found in frontend/vendor/leaflet/ — run download_offline_map.bat once while online.");
      return;
    }

    bindOfflineHudControls();

    if (map) {
      setTimeout(() => map.invalidateSize(), 100);
      return;
    }

    map = L.map(offlineEl, {
      center: SUBIC_CENTER,
      zoom: SUBIC_DEFAULT_ZOOM,
      minZoom: 13,
      maxZoom: 20,
      zoomControl: false,
      attributionControl: false,
    });

    satelliteLayer = L.tileLayer("/tiles/satellite/{z}/{x}/{y}.jpg", {
      minZoom: 13,
      maxNativeZoom: 18,
      maxZoom: 20,
    });

    streetLayer = L.tileLayer("/tiles/street/{z}/{x}/{y}.png", {
      minZoom: 13,
      maxNativeZoom: 18,
      maxZoom: 20,
    });

    const onTileError = () => {
      tileErrorCount += 1;
      if (tileErrorCount >= 6) {
        setNotice("Tiles not found in frontend/tiles/ — run download_offline_map.bat once while online.");
      }
    };
    satelliteLayer.on("tileerror", onTileError);
    streetLayer.on("tileerror", onTileError);

    satelliteLayer.addTo(map);
    pinsLayerGroup = L.layerGroup().addTo(map);

    liveTrailLine = L.polyline([], {
      color: "#0EA5E9",
      weight: 3,
      opacity: 0.95,
    }).addTo(map);

    map.on("click", handleMapClick);

    loadBoundaryGeoJson();
    syncMapState();
    setTimeout(() => map.invalidateSize(), 100);

    if (!syncTimer) {
      syncTimer = setInterval(syncMapState, 1500);
    }
  };
})();
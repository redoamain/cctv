(() => {
  const captureCanvas = document.createElement("canvas");
  const captureCtx = captureCanvas.getContext("2d");

  const els = {
    liveDot: document.getElementById("liveDot"),
    cameraInfo: document.getElementById("cameraInfo"),
    quickCameraSelect: document.getElementById("quickCameraSelect"),
    selectedCamBadge: document.getElementById("selectedCamBadge"),
    gridLayoutSelect: document.getElementById("gridLayoutSelect"),
    btnCameraPicker: document.getElementById("btnCameraPicker"),
    visibleCamCount: document.getElementById("visibleCamCount"),
    cameraPickerMenu: document.getElementById("cameraPickerMenu"),
    cameraGrid: document.getElementById("cameraGrid"),
    streamBadge: document.getElementById("streamBadge"),
    aiBadge: document.getElementById("aiBadge"),
    fpsBadge: document.getElementById("fpsBadge"),
    pwaBadge: document.getElementById("pwaBadge"),
    telegramBadge: document.getElementById("telegramBadge"),
    appClockBadge: document.getElementById("appClockBadge"),
    btnInstallPwa: document.getElementById("btnInstallPwa"),
    userTag: document.getElementById("userTag"),
    btnLogout: document.getElementById("btnLogout"),
    alertBanner: document.getElementById("alertBanner"),
    alertTime: document.getElementById("alertTime"),
    btnDrawZone: document.getElementById("btnDrawZone"),
    btnFinishZone: document.getElementById("btnFinishZone"),
    btnCancelZone: document.getElementById("btnCancelZone"),
    btnResetZone: document.getElementById("btnResetZone"),
    btnTestSound: document.getElementById("btnTestSound"),
    btnEnablePwa: document.getElementById("btnEnablePwa"),
    btnClearEvents: document.getElementById("btnClearEvents"),
    chkZoneEnabled: document.getElementById("chkZoneEnabled"),
    chkSoundAlert: document.getElementById("chkSoundAlert"),
    chkPwaEnabled: document.getElementById("chkPwaEnabled"),
    pwaControlDesc: document.getElementById("pwaControlDesc"),
    chkTelegramEnabled: document.getElementById("chkTelegramEnabled"),
    telegramScheduleDesc: document.getElementById("telegramScheduleDesc"),
    rangeConf: document.getElementById("rangeConf"),
    confVal: document.getElementById("confVal"),
    rangeCooldown: document.getElementById("rangeCooldown"),
    cooldownVal: document.getElementById("cooldownVal"),
    eventsList: document.getElementById("eventsList"),
    eventCount: document.getElementById("eventCount"),
    snapshotModal: document.getElementById("snapshotModal"),
    modalImg: document.getElementById("modalImg"),
    modalTitle: document.getElementById("modalTitle"),
    btnCloseModal: document.getElementById("btnCloseModal"),
  };

  const DEFAULT_POLYGON = [[0.2, 0.25], [0.8, 0.25], [0.8, 0.9], [0.2, 0.9]];

  let config = {
    zone_enabled: false,
    zone_polygon: DEFAULT_POLYGON,
    confidence_threshold: 0.45,
    cooldown_seconds: 10,
    sound_alert: true,
    pwa_enabled: true,
    pwa_schedule_enabled: true,
    telegram_enabled: true,
    grid_layout: "auto",
    camera_zones: {},
  };
  let deferredInstallPrompt = null;
  let appClockDeltaMs = null;
  let appTzLabel = "";

  let aiMode = "browser";
  let serverFallbackWarning = "";
  let browserModelState = "loading";
  let cocoModel = null;

  let camerasList = [];
  let activeCameraId = null;
  let selectedCameraId = null;
  let focusedCameraId = null;
  const tileStates = new Map(); // camId -> state object

  let isDrawingZone = false;
  let drawingCameraId = null;
  let draftPoints = [];
  let alertTimer = null;
  let audioCtx = null;

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    if (resp.status === 401) {
      window.location.href = "/login";
      throw new Error("Unauthorized");
    }
    return resp;
  }

  function getCameraZone(camId) {
    const defEnabled = Boolean(config.zone_enabled);
    const defPoly =
      Array.isArray(config.zone_polygon) && config.zone_polygon.length >= 3
        ? config.zone_polygon
        : DEFAULT_POLYGON;
    if (camId == null) return { zone_enabled: defEnabled, zone_polygon: defPoly };
    const zones = config.camera_zones || {};
    const entry = zones[String(camId)];
    if (entry && typeof entry === "object") {
      return {
        zone_enabled: entry.zone_enabled !== undefined ? Boolean(entry.zone_enabled) : defEnabled,
        zone_polygon:
          Array.isArray(entry.zone_polygon) && entry.zone_polygon.length >= 3
            ? entry.zone_polygon
            : defPoly,
      };
    }
    const cam = camerasList.find((c) => c.id === camId);
    if (cam && Array.isArray(cam.zone_polygon) && cam.zone_polygon.length >= 3) {
      return { zone_enabled: Boolean(cam.zone_enabled), zone_polygon: cam.zone_polygon };
    }
    return { zone_enabled: defEnabled, zone_polygon: defPoly };
  }

  function pointInPolygon(x, y, polygon) {
    if (!polygon || polygon.length < 3) return false;
    let inside = false;
    for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
      const xi = polygon[i][0], yi = polygon[i][1];
      const xj = polygon[j][0], yj = polygon[j][1];
      const intersect =
        yi > y !== yj > y &&
        x < ((xj - xi) * (y - yi)) / (yj - yi + 1e-9) + xi;
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function boxEntersZone(box, polygon, zoneEnabled) {
    if (!zoneEnabled || !polygon || polygon.length < 3) return true;
    const [x1, y1, x2, y2] = box;
    const cx = (x1 + x2) / 2;
    const cy = (y1 + y2) / 2;
    const footY = y2 - (y2 - y1) * 0.08;
    return pointInPolygon(cx, footY, polygon) || pointInPolygon(cx, cy, polygon);
  }

  function playAlertSound() {
    if (!config.sound_alert) return;
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      [880, 1174].forEach((freq, idx) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + idx * 0.14);
        gain.gain.setValueAtTime(0.14, now + idx * 0.14);
        gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.14 + 0.13);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * 0.14);
        osc.stop(now + idx * 0.14 + 0.14);
      });
    } catch (_) {
      // Ignore audio errors if browser blocks unprompted audio
    }
  }

  function updateAppClockTick() {
    if (!els.appClockBadge || appClockDeltaMs === null) return;
    const d = new Date(Date.now() + appClockDeltaMs);
    const hh = String(d.getUTCHours()).padStart(2, "0");
    const mm = String(d.getUTCMinutes()).padStart(2, "0");
    const ss = String(d.getUTCSeconds()).padStart(2, "0");
    els.appClockBadge.textContent = appTzLabel ? `${hh}:${mm}:${ss} ${appTzLabel}` : `${hh}:${mm}:${ss}`;
  }

  function showAlertBanner(displayTime, camLabel = "") {
    const suffix = camLabel ? `${camLabel} · ` : "";
    els.alertTime.textContent = `${suffix}${displayTime || new Date().toLocaleTimeString("id-ID")}`;
    els.alertBanner.classList.remove("hidden");
    clearTimeout(alertTimer);
    alertTimer = setTimeout(() => els.alertBanner.classList.add("hidden"), 4500);
  }

  function syncControlsFromConfig() {
    const targetId = selectedCameraId ?? activeCameraId;
    const zone = getCameraZone(targetId);
    els.chkZoneEnabled.checked = Boolean(zone.zone_enabled);

    const selCam = camerasList.find((c) => c.id === targetId);
    if (els.selectedCamBadge) {
      els.selectedCamBadge.textContent = selCam
        ? `· ${selCam.name} (CH ${selCam.nvr_channel})`
        : "";
    }

    if (els.gridLayoutSelect && config.grid_layout) {
      els.gridLayoutSelect.value = config.grid_layout;
    }

    els.chkSoundAlert.checked = Boolean(config.sound_alert);
    if (els.chkPwaEnabled) {
      els.chkPwaEnabled.checked = config.pwa_enabled !== false;
    }
    els.chkTelegramEnabled.checked = Boolean(config.telegram_enabled);
    if (els.telegramScheduleDesc) {
      if (config.telegram_schedule_enabled === false) {
        els.telegramScheduleDesc.textContent = "Jadwal: 24 jam (ubah di Admin).";
      } else {
        const sTime = config.telegram_start_time || "16:05";
        const eTime = config.telegram_end_time || "06:00";
        els.telegramScheduleDesc.textContent = `Jadwal aktif: ${sTime} - ${eTime}`;
      }
    }
    const pct = Math.round((config.confidence_threshold || 0.45) * 100);
    els.rangeConf.value = String(pct);
    els.confVal.textContent = `${pct}%`;
    els.rangeCooldown.value = String(config.cooldown_seconds || 10);
    els.cooldownVal.textContent = `${config.cooldown_seconds || 10} dtk`;
  }

  async function saveConfig(patch) {
    const resp = await apiFetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    if (resp.ok) {
      config = await resp.json();
      syncControlsFromConfig();
      applyGridLayoutClass();
    }
  }

  // ------------------------------------------------------------------
  // Multi-Camera Tile Management & Layout
  // ------------------------------------------------------------------
  function getVisibleCameras() {
    if (!camerasList.length) return [];
    const layout = config.grid_layout || "auto";
    if (layout === "1x1" || focusedCameraId !== null) {
      const targetId = focusedCameraId ?? selectedCameraId ?? activeCameraId ?? camerasList[0].id;
      const single = camerasList.find((c) => c.id === targetId) || camerasList[0];
      return single ? [single] : [];
    }
    const visible = camerasList.filter((c) => c.show_in_grid);
    if (visible.length > 0) return visible;
    const fallback = camerasList.find((c) => c.is_active) || camerasList[0];
    return fallback ? [fallback] : [];
  }

  function computeGridCols(count, layout) {
    if (layout === "1x1" || focusedCameraId !== null || count <= 1) return 1;
    if (layout === "2x2") return 2;
    if (layout === "3x3") return 3;
    if (count <= 4) return 2;
    return 3;
  }

  function applyGridLayoutClass() {
    const visible = getVisibleCameras();
    const cols = computeGridCols(visible.length, config.grid_layout || "auto");
    els.cameraGrid.className = `camera-grid cols-${cols}`;
  }

  function reloadTileVideo(state, delayMs = 0) {
    if (state.useSnapshotFallback) {
      clearTimeout(state.snapshotFallbackTimer);
      state.snapshotFallbackTimer = setTimeout(() => {
        if (state.useSnapshotFallback && tileStates.has(state.cam.id)) {
          state.imgEl.src = `/api/frame.jpg?camera_id=${state.cam.id}&t=${Date.now()}`;
        }
      }, delayMs);
      return;
    }
    if (state.streamRetryTimer) return;
    state.streamRetryTimer = setTimeout(() => {
      state.streamRetryTimer = null;
      if (state.useSnapshotFallback || !tileStates.has(state.cam.id)) return;
      state.imgEl.src = `/api/stream?camera_id=${state.cam.id}&t=${Date.now()}`;
    }, delayMs);
  }

  function startTileSnapshotFallback(state) {
    if (state.useSnapshotFallback) return;
    state.useSnapshotFallback = true;
    if (state.streamRetryTimer) {
      clearTimeout(state.streamRetryTimer);
      state.streamRetryTimer = null;
    }
    state.imgEl.src = `/api/frame.jpg?camera_id=${state.cam.id}&t=${Date.now()}`;
  }

  function createTileState(cam) {
    const tileEl = document.createElement("div");
    tileEl.className = "camera-tile";
    tileEl.dataset.cameraId = String(cam.id);

    tileEl.innerHTML = `
      <div class="tile-head">
        <div class="tile-head-left">
          <span class="status-dot"></span>
          <span class="tile-name"></span>
          <span class="mono" style="color:var(--text-dim);font-size:10.5px;"></span>
        </div>
        <div class="tile-head-right">
          <span class="tile-roi-pill hidden">ROI</span>
          <span class="tile-fps">0.0 FPS</span>
          <button class="tile-focus-btn" type="button" title="Fokus 1 layar / kembali ke grid">Fokus</button>
        </div>
      </div>
      <div class="video-stage">
        <img alt="Live CCTV Stream" />
        <canvas></canvas>
        <div class="draw-hint hidden">
          Klik minimal 3 titik pada frame ini, lalu tekan <b>Simpan Zona</b>.
        </div>
        <div class="stream-overlay hidden">Menghubungkan ke NVR...</div>
      </div>
    `;

    const imgEl = tileEl.querySelector("img");
    const canvasEl = tileEl.querySelector("canvas");
    const state = {
      cam,
      el: tileEl,
      stageEl: tileEl.querySelector(".video-stage"),
      imgEl,
      canvasEl,
      ctx: canvasEl.getContext("2d"),
      dotEl: tileEl.querySelector(".status-dot"),
      nameEl: tileEl.querySelector(".tile-name"),
      chEl: tileEl.querySelector(".tile-head-left .mono"),
      roiBadge: tileEl.querySelector(".tile-roi-pill"),
      fpsEl: tileEl.querySelector(".tile-fps"),
      focusBtn: tileEl.querySelector(".tile-focus-btn"),
      drawHintEl: tileEl.querySelector(".draw-hint"),
      overlayMsgEl: tileEl.querySelector(".stream-overlay"),
      boxes: [],
      lastStreamState: "",
      streamFailCount: 0,
      zeroWidthTicks: 0,
      streamRetryTimer: null,
      snapshotFallbackTimer: null,
      useSnapshotFallback: false,
      lastClientPostTs: 0,
      intrusionTimer: null,
    };

    imgEl.addEventListener("load", () => {
      if (imgEl.naturalWidth > 0) {
        state.streamFailCount = 0;
        state.zeroWidthTicks = 0;
      }
      if (state.useSnapshotFallback) {
        clearTimeout(state.snapshotFallbackTimer);
        state.snapshotFallbackTimer = setTimeout(() => {
          if (state.useSnapshotFallback && tileStates.has(state.cam.id)) {
            imgEl.src = `/api/frame.jpg?camera_id=${state.cam.id}&t=${Date.now()}`;
          }
        }, 180);
      }
    });

    imgEl.addEventListener("error", () => {
      if (state.useSnapshotFallback) {
        clearTimeout(state.snapshotFallbackTimer);
        state.snapshotFallbackTimer = setTimeout(() => {
          if (state.useSnapshotFallback && tileStates.has(state.cam.id)) {
            imgEl.src = `/api/frame.jpg?camera_id=${state.cam.id}&t=${Date.now()}`;
          }
        }, 1000);
        return;
      }
      state.streamFailCount += 1;
      if (state.streamFailCount >= 2) {
        startTileSnapshotFallback(state);
      } else {
        reloadTileVideo(state, 1200);
      }
    });

    imgEl.src = `/api/stream?camera_id=${cam.id}&t=${Date.now()}`;

    tileEl.addEventListener("click", (evt) => {
      if (evt.target === state.focusBtn) return;
      selectCamera(state.cam.id);
    });

    state.focusBtn.addEventListener("click", async (evt) => {
      evt.stopPropagation();
      selectCamera(state.cam.id);
      if (focusedCameraId === state.cam.id || (config.grid_layout === "1x1" && selectedCameraId === state.cam.id)) {
        focusedCameraId = null;
        await saveConfig({ grid_layout: "auto" });
      } else {
        focusedCameraId = state.cam.id;
        await saveConfig({ grid_layout: "1x1" });
      }
      syncTiles();
    });

    canvasEl.addEventListener("click", (evt) => {
      if (!isDrawingZone || drawingCameraId !== state.cam.id) return;
      evt.stopPropagation();
      const rect = canvasEl.getBoundingClientRect();
      const cx = evt.clientX - rect.left;
      const cy = evt.clientY - rect.top;
      const { ox, oy, rw, rh } = getTileImageRect(state);
      const nx = Math.max(0, Math.min(1, (cx - ox) / rw));
      const ny = Math.max(0, Math.min(1, (cy - oy) / rh));
      draftPoints.push([Number(nx.toFixed(4)), Number(ny.toFixed(4))]);
    });

    return state;
  }

  function destroyTileState(state) {
    clearTimeout(state.streamRetryTimer);
    clearTimeout(state.snapshotFallbackTimer);
    clearTimeout(state.intrusionTimer);
    state.imgEl.src = "";
    state.el.remove();
  }

  function selectCamera(camId) {
    selectedCameraId = camId;
    tileStates.forEach((st, id) => {
      st.el.classList.toggle("selected", id === selectedCameraId);
    });
    syncControlsFromConfig();
  }

  function updateTileStatus(state, cam) {
    state.cam = cam;
    state.nameEl.textContent = cam.name;
    state.chEl.textContent = cam.demo_mode ? `SIM · CH ${cam.nvr_channel}` : `CH ${cam.nvr_channel}`;
    state.fpsEl.textContent = `${Number(cam.fps || 0).toFixed(1)} FPS`;
    state.el.classList.toggle("selected", cam.id === selectedCameraId);

    const zone = getCameraZone(cam.id);
    state.roiBadge.classList.toggle("hidden", !zone.zone_enabled);

    const isFocused = focusedCameraId === cam.id || config.grid_layout === "1x1";
    state.focusBtn.textContent = isFocused ? "Grid" : "Fokus";

    if (cam.stream_state === "connected" || cam.stream_state === "demo") {
      state.dotEl.className = "status-dot ok";
      state.overlayMsgEl.classList.add("hidden");
      const recovered =
        state.lastStreamState &&
        state.lastStreamState !== "connected" &&
        state.lastStreamState !== "demo";
      if (recovered) {
        state.zeroWidthTicks = 0;
        reloadTileVideo(state, 200);
      } else if (cam.frames_received > 0 && state.imgEl.naturalWidth === 0) {
        state.zeroWidthTicks += 1;
        if (state.zeroWidthTicks >= 2) {
          state.zeroWidthTicks = 0;
          state.streamFailCount += 1;
          if (state.streamFailCount >= 2) {
            startTileSnapshotFallback(state);
          } else {
            reloadTileVideo(state, 300);
          }
        }
      } else if (state.imgEl.naturalWidth > 0) {
        state.zeroWidthTicks = 0;
      }
    } else if (cam.stream_state === "reconnecting" || cam.stream_state === "starting") {
      state.dotEl.className = "status-dot";
      state.overlayMsgEl.textContent = `Menghubungkan ${cam.nvr_ip} (CH ${cam.nvr_channel})...`;
      state.overlayMsgEl.classList.remove("hidden");
    } else {
      state.dotEl.className = "status-dot err";
      state.overlayMsgEl.textContent = `Gagal koneksi: ${cam.last_error || "cek setting NVR di Admin"}`;
      state.overlayMsgEl.classList.remove("hidden");
    }
    state.lastStreamState = cam.stream_state;
  }

  function syncTiles() {
    const visible = getVisibleCameras();
    const visibleIds = visible.map((c) => c.id);
    if (els.visibleCamCount) {
      els.visibleCamCount.textContent = String(visible.length);
    }

    if (selectedCameraId === null || !visibleIds.includes(selectedCameraId)) {
      selectedCameraId = visibleIds.includes(activeCameraId) ? activeCameraId : (visibleIds[0] ?? null);
    }

    const currentIds = Array.from(tileStates.keys());
    const needsRebuild =
      currentIds.length !== visibleIds.length ||
      currentIds.some((id, idx) => id !== visibleIds[idx]);

    if (needsRebuild) {
      const visibleSet = new Set(visibleIds);
      for (const [id, st] of tileStates.entries()) {
        if (!visibleSet.has(id)) {
          destroyTileState(st);
          tileStates.delete(id);
        }
      }
      visible.forEach((cam) => {
        let st = tileStates.get(cam.id);
        if (!st) {
          st = createTileState(cam);
          tileStates.set(cam.id, st);
        }
        els.cameraGrid.appendChild(st.el);
      });
    }

    visible.forEach((cam) => {
      const st = tileStates.get(cam.id);
      if (st) updateTileStatus(st, cam);
    });
    applyGridLayoutClass();
    syncControlsFromConfig();
  }

  function renderCameraPickerMenu() {
    if (!els.cameraPickerMenu) return;
    els.cameraPickerMenu.innerHTML = "";
    if (!camerasList.length) {
      els.cameraPickerMenu.innerHTML = '<div class="empty-state" style="padding:12px;">Belum ada kamera.</div>';
      return;
    }
    camerasList.forEach((cam) => {
      const row = document.createElement("div");
      row.className = "camera-picker-item";
      row.innerHTML = `
        <label>
          <input type="checkbox" ${cam.show_in_grid ? "checked" : ""} />
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${cam.name} (CH ${cam.nvr_channel})</span>
        </label>
      `;
      const chk = row.querySelector("input");
      chk.addEventListener("change", async () => {
        const resp = await apiFetch(`/api/cameras/${cam.id}/grid`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ show_in_grid: chk.checked }),
        });
        if (!resp.ok) {
          const data = await resp.json().catch(() => ({}));
          chk.checked = !chk.checked;
          if (data.error) alert(data.error);
          return;
        }
        if (config.grid_layout === "1x1") {
          focusedCameraId = null;
          await saveConfig({ grid_layout: "auto" });
        }
        await refreshStatus();
      });
      els.cameraPickerMenu.appendChild(row);
    });
  }

  // ------------------------------------------------------------------
  // Overlay Drawing & Browser AI Loop
  // ------------------------------------------------------------------
  function getTileImageRect(state) {
    const cw = state.canvasEl.width;
    const ch = state.canvasEl.height;
    const iw = state.imgEl.naturalWidth || 640;
    const ih = state.imgEl.naturalHeight || 360;
    const scale = Math.min(cw / iw, ch / ih);
    const rw = iw * scale;
    const rh = ih * scale;
    const ox = (cw - rw) / 2;
    const oy = (ch - rh) / 2;
    return { ox, oy, rw, rh };
  }

  function drawTileOverlay(state) {
    const rect = state.stageEl.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    if (state.canvasEl.width !== w || state.canvasEl.height !== h) {
      state.canvasEl.width = w;
      state.canvasEl.height = h;
    }

    const ctx = state.ctx;
    ctx.clearRect(0, 0, w, h);
    const { ox, oy, rw, rh } = getTileImageRect(state);
    const zone = getCameraZone(state.cam.id);
    const drawingHere = isDrawingZone && drawingCameraId === state.cam.id;
    const anyIntruding = state.boxes.some((b) => b.in_zone);

    const activePoly = drawingHere ? draftPoints : zone.zone_polygon;
    if ((zone.zone_enabled || drawingHere) && activePoly && activePoly.length > 0) {
      ctx.save();
      ctx.beginPath();
      activePoly.forEach(([nx, ny], idx) => {
        const px = ox + nx * rw;
        const py = oy + ny * rh;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      if (!drawingHere && activePoly.length >= 3) {
        ctx.closePath();
        ctx.fillStyle = anyIntruding ? "rgba(239, 68, 68, 0.18)" : "rgba(59, 130, 246, 0.12)";
        ctx.fill();
      }
      ctx.lineWidth = 2;
      ctx.strokeStyle = drawingHere ? "#60a5fa" : anyIntruding ? "#ef4444" : "#3b82f6";
      ctx.stroke();

      if (drawingHere) {
        activePoly.forEach(([nx, ny]) => {
          ctx.beginPath();
          ctx.arc(ox + nx * rw, oy + ny * rh, 4.5, 0, Math.PI * 2);
          ctx.fillStyle = "#60a5fa";
          ctx.fill();
        });
      }
      ctx.restore();
    }

    state.boxes.forEach((item) => {
      const [x1, y1, x2, y2] = item.box;
      const px = ox + x1 * rw;
      const py = oy + y1 * rh;
      const pw = (x2 - x1) * rw;
      const ph = (y2 - y1) * rh;
      const isAlert = Boolean(item.in_zone);
      const color = isAlert ? "#ef4444" : "#f59e0b";
      const label = `${isAlert ? "MASUK" : "ORANG"} ${Math.round((item.score || 0) * 100)}%`;

      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = isAlert ? 2.5 : 1.75;
      ctx.strokeRect(px, py, pw, ph);

      ctx.font = "600 11px ui-monospace, monospace";
      const textW = ctx.measureText(label).width + 10;
      const labelY = Math.max(4, py - 18);
      ctx.fillStyle = color;
      ctx.fillRect(px, labelY, textW, 17);
      ctx.fillStyle = "#ffffff";
      ctx.fillText(label, px + 5, labelY + 12);
      ctx.restore();
    });
  }

  function drawAllOverlays() {
    tileStates.forEach((state) => drawTileOverlay(state));
    requestAnimationFrame(drawAllOverlays);
  }

  async function detectLoop() {
    if (aiMode === "browser" && cocoModel) {
      for (const state of tileStates.values()) {
        if (state.imgEl.naturalWidth <= 0) continue;
        try {
          const w = state.imgEl.naturalWidth;
          const h = state.imgEl.naturalHeight;
          if (captureCanvas.width !== w || captureCanvas.height !== h) {
            captureCanvas.width = w;
            captureCanvas.height = h;
          }
          captureCtx.drawImage(state.imgEl, 0, 0, w, h);

          const preds = await cocoModel.detect(captureCanvas);
          const threshold = config.confidence_threshold || 0.45;
          const zone = getCameraZone(state.cam.id);
          const persons = preds
            .filter((p) => p.class === "person" && p.score >= threshold)
            .map((p) => {
              const [bx, by, bw, bh] = p.bbox;
              const normBox = [
                Math.max(0, bx / w),
                Math.max(0, by / h),
                Math.min(1, (bx + bw) / w),
                Math.min(1, (by + bh) / h),
              ];
              return {
                label: "person",
                score: p.score,
                box: normBox,
                in_zone: boxEntersZone(normBox, zone.zone_polygon, zone.zone_enabled),
              };
            });

          state.boxes = persons;
          const intruding = persons.filter((p) => p.in_zone);
          const now = Date.now();
          if (intruding.length > 0 && now - state.lastClientPostTs > 1500) {
            state.lastClientPostTs = now;
            const frameB64 = captureCanvas.toDataURL("image/jpeg", 0.85);
            apiFetch("/api/events", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                camera_id: state.cam.id,
                boxes: intruding,
                frame_b64: frameB64,
              }),
            }).catch(() => {});
          }
        } catch (_) {
          // Skip single-frame inference glitch cleanly
        }
      }
    }
    setTimeout(detectLoop, 220);
  }

  function updateBrowserAiBadge(text, level) {
    if (serverFallbackWarning) {
      const suffix = browserModelState === "ready" ? " · Browser" : "";
      els.aiBadge.textContent = `AI: Fallback${suffix}`;
      els.aiBadge.className = `status-text ${browserModelState === "ready" ? "warn" : "err"}`;
      return;
    }
    els.aiBadge.textContent = text;
    els.aiBadge.className = `status-text ${level}`;
  }

  async function loadBrowserModel() {
    if (aiMode !== "browser") return;
    browserModelState = "loading";
    updateBrowserAiBadge("AI: MEMUAT", "warn");

    for (let i = 0; i < 40 && !window.cocoSsd; i++) {
      await new Promise((r) => setTimeout(r, 250));
    }
    if (!window.cocoSsd) {
      browserModelState = "error";
      updateBrowserAiBadge("AI: GAGAL CDN", "err");
      return;
    }

    try {
      cocoModel = await window.cocoSsd.load({ base: "lite_mobilenet_v2" });
      browserModelState = "ready";
      updateBrowserAiBadge("AI: BROWSER", "ok");
    } catch (err) {
      browserModelState = "error";
      updateBrowserAiBadge("AI: ERROR", "err");
      console.error(err);
    }
  }

  function renderEvents(events) {
    els.eventCount.textContent = String(events.length);
    if (!events.length) {
      els.eventsList.innerHTML = '<p class="empty-state">Belum ada kejadian tercatat.</p>';
      return;
    }

    els.eventsList.innerHTML = "";
    events.forEach((ev) => {
      const camLabel = ev.camera_name ? `${ev.camera_name} · CH ${ev.channel}` : `CH ${ev.channel}`;
      const card = document.createElement("div");
      card.className = "event-row";
      card.innerHTML = `
        <img src="${ev.snapshot_url}" alt="Snapshot" loading="lazy" />
        <div class="event-meta">
          <strong>${ev.person_count} Manusia Masuk</strong>
          <span>${ev.display_time}</span>
          <span>${camLabel} · ${Math.round((ev.max_confidence || 0) * 100)}%</span>
        </div>
      `;
      card.addEventListener("click", () => {
        els.modalImg.src = ev.snapshot_url;
        els.modalTitle.textContent = `${camLabel} — ${ev.display_time} (${ev.person_count} orang)`;
        els.snapshotModal.classList.remove("hidden");
      });
      els.eventsList.appendChild(card);
    });
  }

  function syncQuickCameraSelect(cameras, activeCamId, currentIp, currentChannel) {
    const sel = els.quickCameraSelect;
    const prevVal = sel.value;
    sel.innerHTML = "";

    if (!cameras || !cameras.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = `${currentIp} · CH ${currentChannel}`;
      sel.appendChild(opt);
      return;
    }

    let matchedActive = false;
    cameras.forEach((cam) => {
      const opt = document.createElement("option");
      opt.value = String(cam.id);
      opt.textContent = `${cam.name} (${cam.nvr_ip} · CH ${cam.nvr_channel})`;
      if (cam.is_active || (activeCamId && cam.id === activeCamId)) {
        opt.selected = true;
        matchedActive = true;
      }
      sel.appendChild(opt);
    });

    if (!matchedActive && prevVal) {
      sel.value = prevVal;
    }
  }

  async function fetchEvents() {
    const resp = await apiFetch("/api/events");
    if (resp.ok) {
      const data = await resp.json();
      renderEvents(data.events || []);
    }
  }

  async function refreshStatus() {
    try {
      const resp = await apiFetch("/api/status");
      if (!resp.ok) return;
      const st = await resp.json();

      aiMode = st.ai_mode || "browser";
      camerasList = Array.isArray(st.cameras) ? st.cameras : [];
      activeCameraId = st.active_camera_id ?? null;

      const visibleCams = getVisibleCameras();
      if (visibleCams.length > 1) {
        els.cameraInfo.textContent = `${visibleCams.length} Kamera Aktif · ${st.demo_mode ? "SIMULASI" : st.nvr_ip}`;
      } else {
        const modeTag = st.demo_mode ? "SIMULASI" : st.nvr_ip;
        els.cameraInfo.textContent = `${modeTag} · CH ${st.channel} · ${st.subtype === 0 ? "MAIN" : "SUB"}`;
      }
      els.fpsBadge.textContent = `${Number(st.fps || 0).toFixed(1)} FPS`;
      if (st.user?.username) {
        els.userTag.textContent = st.user.username;
      }
      syncQuickCameraSelect(camerasList, activeCameraId, st.nvr_ip, st.channel);
      renderCameraPickerMenu();
      syncTiles();

      const anyLive = visibleCams.some((c) => c.stream_state === "connected" || c.stream_state === "demo");
      const anyConnecting = visibleCams.some((c) => c.stream_state === "reconnecting" || c.stream_state === "starting");
      if (anyLive || st.stream_state === "connected" || st.stream_state === "demo") {
        els.streamBadge.textContent = st.demo_mode ? "SIMULASI" : "LIVE";
        els.streamBadge.className = "status-text ok";
        els.liveDot.className = "status-dot ok";
      } else if (anyConnecting || st.stream_state === "reconnecting" || st.stream_state === "starting") {
        els.streamBadge.textContent = "MENGHUBUNGKAN";
        els.streamBadge.className = "status-text warn";
        els.liveDot.className = "status-dot";
      } else {
        els.streamBadge.textContent = "ERROR";
        els.streamBadge.className = "status-text err";
        els.liveDot.className = "status-dot err";
      }

      if (aiMode === "server") {
        serverFallbackWarning = "";
        els.aiBadge.textContent = "AI: SERVER";
        els.aiBadge.className = "status-text ok";
      } else if (st.configured_ai_mode === "server" && !st.server_ai_available) {
        serverFallbackWarning = st.server_ai_status || "Unavailable";
        updateBrowserAiBadge("", "warn");
      } else {
        serverFallbackWarning = "";
        if (browserModelState === "ready") {
          updateBrowserAiBadge("AI: BROWSER", "ok");
        }
      }

      if (typeof st.app_wall_epoch_ms === "number") {
        appClockDeltaMs = st.app_wall_epoch_ms - Date.now();
        appTzLabel = st.app_tz_label || "";
        updateAppClockTick();
      }

      if (els.telegramScheduleDesc) {
        if (st.telegram_schedule_enabled === false) {
          els.telegramScheduleDesc.textContent = "Jadwal: 24 jam (ubah di Admin).";
        } else {
          const sTime = st.telegram_start_time || "16:05";
          const eTime = st.telegram_end_time || "06:00";
          const stateTxt = st.telegram_in_schedule ? "Aktif" : "Di luar jam";
          els.telegramScheduleDesc.textContent = `Jadwal: ${sTime} - ${eTime} (${stateTxt})`;
        }
      }

      if (!st.telegram_configured) {
        els.telegramBadge.textContent = "TG: OFF";
        els.telegramBadge.className = "status-text";
      } else if (st.telegram_schedule_enabled && !st.telegram_in_schedule) {
        els.telegramBadge.textContent = `TG: ${st.telegram_start_time}-${st.telegram_end_time}`;
        els.telegramBadge.className = "status-text warn";
      } else {
        els.telegramBadge.textContent = "TG: SIAP";
        els.telegramBadge.className = "status-text ok";
      }
      updatePwaUi(st);
    } catch (err) {
      if (err && err.message === "Unauthorized") return;
      els.streamBadge.textContent = "OFFLINE";
      els.streamBadge.className = "status-text err";
      els.liveDot.className = "status-dot err";
    }
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onmessage = (msg) => {
      try {
        const data = JSON.parse(msg.data);
        if (data.type === "intrusion") {
          playAlertSound();
          const ev = data.event || {};
          const camLabel = ev.camera_name ? `${ev.camera_name} (CH ${ev.channel})` : `CH ${ev.channel || "-"}`;
          showAlertBanner(ev.display_time, camLabel);

          const tile = tileStates.get(data.camera_id ?? ev.camera_id);
          if (tile) {
            tile.el.classList.add("intruding");
            clearTimeout(tile.intrusionTimer);
            tile.intrusionTimer = setTimeout(() => tile.el.classList.remove("intruding"), 3000);
          }

          const pwaAllowed = data.pwa_notify !== false && config.pwa_enabled !== false;
          if (pwaAllowed && window.cctvPwa && data.event) {
            const zoneNote = ev.zone_enabled ? "di dalam zona pantau" : "di area kamera";
            window.cctvPwa
              .showNotification({
                title: `PERINGATAN CCTV · ${camLabel}`,
                body: `Terdeteksi ${ev.person_count || 1} manusia ${zoneNote} · ${ev.display_time || ""} (${Math.round((ev.max_confidence || 0) * 100)}%)`,
                tag: `cctv-intrusion-${ev.id}`,
                image: ev.snapshot_url || "",
                url: "/",
                requireInteraction: true,
              })
              .catch(() => {});
          }
          fetchEvents();
        } else if (data.type === "detections" && aiMode === "server") {
          const targetId = data.camera_id ?? activeCameraId ?? selectedCameraId;
          const tile = tileStates.get(targetId);
          if (tile) {
            const zone = getCameraZone(targetId);
            tile.boxes = (data.boxes || []).map((b) => ({
              ...b,
              in_zone: boxEntersZone(b.box, zone.zone_polygon, zone.zone_enabled),
            }));
          }
        } else if (data.type === "config") {
          config = data.config;
          syncControlsFromConfig();
          applyGridLayoutClass();
          refreshStatus();
        } else if (data.type === "cameras_updated") {
          refreshStatus();
        } else if (data.type === "events_cleared") {
          renderEvents([]);
        } else if (data.type === "stream_reconfigured") {
          tileStates.forEach((st) => {
            st.boxes = [];
            reloadTileVideo(st, 250);
          });
          refreshStatus();
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(connectWebSocket, 3000);
  }

  function setDrawingMode(active) {
    isDrawingZone = active;
    drawingCameraId = active ? (selectedCameraId ?? activeCameraId) : null;
    draftPoints = [];
    tileStates.forEach((st, id) => {
      const activeHere = active && id === drawingCameraId;
      st.stageEl.classList.toggle("drawing", activeHere);
      st.drawHintEl.classList.toggle("hidden", !activeHere);
    });
    els.btnFinishZone.classList.toggle("hidden", !active);
    els.btnCancelZone.classList.toggle("hidden", !active);
    els.btnDrawZone.classList.toggle("hidden", active);
  }

  els.btnDrawZone.addEventListener("click", () => setDrawingMode(true));
  els.btnCancelZone.addEventListener("click", () => setDrawingMode(false));
  els.btnFinishZone.addEventListener("click", async () => {
    if (draftPoints.length < 3) {
      alert("Klik minimal 3 titik untuk membuat area zona.");
      return;
    }
    const targetId = drawingCameraId ?? selectedCameraId ?? activeCameraId;
    const poly = [...draftPoints];
    setDrawingMode(false);
    await saveConfig({
      camera_id: targetId,
      zone_polygon: poly,
      zone_enabled: true,
    });
  });

  els.btnResetZone.addEventListener("click", () => {
    const targetId = selectedCameraId ?? activeCameraId;
    saveConfig({
      camera_id: targetId,
      zone_polygon: DEFAULT_POLYGON,
      zone_enabled: true,
    });
  });
  els.btnTestSound.addEventListener("click", playAlertSound);

  els.gridLayoutSelect.addEventListener("change", async () => {
    const val = els.gridLayoutSelect.value;
    if (val !== "1x1") focusedCameraId = null;
    await saveConfig({ grid_layout: val });
    syncTiles();
  });

  els.btnCameraPicker.addEventListener("click", (evt) => {
    evt.stopPropagation();
    els.cameraPickerMenu.classList.toggle("hidden");
  });
  document.addEventListener("click", (evt) => {
    if (
      els.cameraPickerMenu &&
      !els.cameraPickerMenu.classList.contains("hidden") &&
      !els.cameraPickerMenu.contains(evt.target) &&
      evt.target !== els.btnCameraPicker
    ) {
      els.cameraPickerMenu.classList.add("hidden");
    }
  });

  function updatePwaUi(st = null) {
    const pwaOn = config.pwa_enabled !== false;
    const perm = window.cctvPwa ? window.cctvPwa.getPermissionState() : "unsupported";
    const subCount = st && typeof st.pwa_subscription_count === "number" ? st.pwa_subscription_count : null;

    if (!pwaOn) {
      els.pwaBadge.textContent = "PWA: OFF";
      els.pwaBadge.className = "status-text";
      els.btnEnablePwa.textContent = "Aktifkan Notif PWA";
      els.btnEnablePwa.className = "btn btn-ghost btn-sm";
      if (els.pwaControlDesc) els.pwaControlDesc.textContent = "Notifikasi PWA dinonaktifkan.";
      return;
    }

    if (perm === "granted") {
      const outsideSchedule =
        st &&
        st.telegram_schedule_enabled &&
        st.pwa_schedule_enabled &&
        !st.pwa_in_schedule;
      if (outsideSchedule) {
        els.pwaBadge.textContent = "PWA: JADWAL";
        els.pwaBadge.className = "status-text warn";
      } else {
        els.pwaBadge.textContent = subCount && subCount > 0 ? `PWA: AKTIF (${subCount})` : "PWA: AKTIF";
        els.pwaBadge.className = "status-text ok";
      }
      els.btnEnablePwa.textContent = "Tes Notif PWA";
      els.btnEnablePwa.className = "btn btn-ghost btn-sm";
      if (els.pwaControlDesc) {
        if (outsideSchedule) {
          els.pwaControlDesc.textContent = `Di luar jadwal (${st.telegram_start_time} - ${st.telegram_end_time}).`;
        } else {
          els.pwaControlDesc.textContent =
            subCount && subCount > 0
              ? "Aktif (Push background + popup browser)."
              : "Aktif (popup saat aplikasi/tab terbuka).";
        }
      }
    } else if (perm === "denied") {
      els.pwaBadge.textContent = "PWA: BLOKIR";
      els.pwaBadge.className = "status-text err";
      els.btnEnablePwa.textContent = "Notif Diblokir";
      els.btnEnablePwa.className = "btn btn-danger btn-sm";
      if (els.pwaControlDesc) {
        els.pwaControlDesc.textContent = "Izin diblokir di browser. Buka izin situs untuk mengaktifkan.";
      }
    } else if (perm === "unsupported") {
      els.pwaBadge.textContent = "PWA: N/A";
      els.pwaBadge.className = "status-text";
      els.btnEnablePwa.classList.add("hidden");
    } else {
      els.pwaBadge.textContent = "PWA: IZINKAN";
      els.pwaBadge.className = "status-text warn";
      els.btnEnablePwa.textContent = "Aktifkan Notif PWA";
      els.btnEnablePwa.className = "btn btn-primary btn-sm";
      if (els.pwaControlDesc) els.pwaControlDesc.textContent = "Klik 'Aktifkan Notif PWA' untuk izin.";
    }
  }

  els.btnEnablePwa.addEventListener("click", async () => {
    if (!window.cctvPwa) return;
    els.btnEnablePwa.disabled = true;
    try {
      if (window.cctvPwa.getPermissionState() === "granted") {
        const res = await window.cctvPwa.testNotification();
        if (!res.ok) alert(res.detail);
      } else {
        const res = await window.cctvPwa.enablePushNotifications();
        if (!res.ok) {
          alert(res.detail);
        } else if (config.pwa_enabled === false) {
          await saveConfig({ pwa_enabled: true });
        }
      }
      await refreshStatus();
    } finally {
      els.btnEnablePwa.disabled = false;
    }
  });

  window.addEventListener("beforeinstallprompt", (evt) => {
    evt.preventDefault();
    deferredInstallPrompt = evt;
    els.btnInstallPwa.classList.remove("hidden");
  });

  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    els.btnInstallPwa.classList.add("hidden");
  });

  els.btnInstallPwa.addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    await deferredInstallPrompt.userChoice.catch(() => {});
    deferredInstallPrompt = null;
    els.btnInstallPwa.classList.add("hidden");
  });

  els.chkZoneEnabled.addEventListener("change", () =>
    saveConfig({
      camera_id: selectedCameraId ?? activeCameraId,
      zone_enabled: els.chkZoneEnabled.checked,
    })
  );
  els.chkSoundAlert.addEventListener("change", () =>
    saveConfig({ sound_alert: els.chkSoundAlert.checked })
  );
  els.chkPwaEnabled.addEventListener("change", async () => {
    const on = els.chkPwaEnabled.checked;
    if (on && window.cctvPwa && window.cctvPwa.getPermissionState() !== "granted") {
      await window.cctvPwa.enablePushNotifications();
    }
    await saveConfig({ pwa_enabled: on });
    updatePwaUi();
  });
  els.chkTelegramEnabled.addEventListener("change", () =>
    saveConfig({ telegram_enabled: els.chkTelegramEnabled.checked })
  );
  els.rangeConf.addEventListener("input", () => {
    els.confVal.textContent = `${els.rangeConf.value}%`;
  });
  els.rangeConf.addEventListener("change", () =>
    saveConfig({ confidence_threshold: Number(els.rangeConf.value) / 100 })
  );
  els.rangeCooldown.addEventListener("input", () => {
    els.cooldownVal.textContent = `${els.rangeCooldown.value} dtk`;
  });
  els.rangeCooldown.addEventListener("change", () =>
    saveConfig({ cooldown_seconds: Number(els.rangeCooldown.value) })
  );

  els.btnClearEvents.addEventListener("click", async () => {
    await apiFetch("/api/events", { method: "DELETE" });
    renderEvents([]);
  });

  els.quickCameraSelect.addEventListener("change", async () => {
    const camId = Number(els.quickCameraSelect.value);
    if (!camId) return;
    await apiFetch(`/api/admin/cameras/${camId}/activate`, { method: "POST" });
    selectedCameraId = camId;
    if (config.grid_layout === "1x1") {
      focusedCameraId = camId;
    }
    await refreshStatus();
  });

  els.btnLogout.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  els.btnCloseModal.addEventListener("click", () => els.snapshotModal.classList.add("hidden"));
  els.snapshotModal.addEventListener("click", (e) => {
    if (e.target === els.snapshotModal) els.snapshotModal.classList.add("hidden");
  });

  async function init() {
    if (window.cctvPwa) {
      await window.cctvPwa.registerServiceWorker();
      await window.cctvPwa.syncExistingSubscription().catch(() => {});
    }
    const cfgResp = await apiFetch("/api/config");
    if (cfgResp.ok) {
      config = await cfgResp.json();
      syncControlsFromConfig();
    }
    updatePwaUi();
    await refreshStatus();
    await fetchEvents();
    connectWebSocket();
    requestAnimationFrame(drawAllOverlays);
    setInterval(updateAppClockTick, 1000);
    setInterval(refreshStatus, 3000);
    loadBrowserModel().then(detectLoop);
  }

  init().catch((err) => {
    console.error("Gagal inisialisasi monitor:", err);
    if (els.cameraInfo) els.cameraInfo.textContent = "Gagal memuat aplikasi (cek console)";
    if (els.streamBadge) {
      els.streamBadge.textContent = "ERROR";
      els.streamBadge.className = "status-text err";
    }
  });
})();

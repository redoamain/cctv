(() => {
  const videoImg = document.getElementById("videoStream");
  const overlayCanvas = document.getElementById("overlayCanvas");
  const ctx = overlayCanvas.getContext("2d");
  const videoStage = document.getElementById("videoStage");

  const captureCanvas = document.createElement("canvas");
  const captureCtx = captureCanvas.getContext("2d");

  const els = {
    liveDot: document.getElementById("liveDot"),
    cameraInfo: document.getElementById("cameraInfo"),
    quickCameraSelect: document.getElementById("quickCameraSelect"),
    streamBadge: document.getElementById("streamBadge"),
    aiBadge: document.getElementById("aiBadge"),
    fpsBadge: document.getElementById("fpsBadge"),
    pwaBadge: document.getElementById("pwaBadge"),
    telegramBadge: document.getElementById("telegramBadge"),
    btnInstallPwa: document.getElementById("btnInstallPwa"),
    userTag: document.getElementById("userTag"),
    btnLogout: document.getElementById("btnLogout"),
    alertBanner: document.getElementById("alertBanner"),
    alertTime: document.getElementById("alertTime"),
    streamOverlayMsg: document.getElementById("streamOverlayMsg"),
    drawHint: document.getElementById("drawHint"),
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

  let config = {
    zone_enabled: false,
    zone_polygon: [[0.2, 0.25], [0.8, 0.25], [0.8, 0.9], [0.2, 0.9]],
    confidence_threshold: 0.45,
    cooldown_seconds: 10,
    sound_alert: true,
    pwa_enabled: true,
    telegram_enabled: true,
  };
  let deferredInstallPrompt = null;

  let aiMode = "browser";
  let serverFallbackWarning = "";
  let browserModelState = "loading";
  let cocoModel = null;
  let currentBoxes = [];
  let isDrawingZone = false;
  let draftPoints = [];
  let lastClientPostTs = 0;
  let alertTimer = null;
  let audioCtx = null;
  let lastStreamState = "";
  let streamRetryTimer = null;
  let streamFailCount = 0;
  let zeroWidthTicks = 0;
  let snapshotFallbackTimer = null;
  let useSnapshotFallback = false;

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    if (resp.status === 401) {
      window.location.href = "/login";
      throw new Error("Unauthorized");
    }
    return resp;
  }

  function reloadVideo(delayMs = 0) {
    if (useSnapshotFallback) {
      clearTimeout(snapshotFallbackTimer);
      snapshotFallbackTimer = setTimeout(() => {
        if (useSnapshotFallback) {
          videoImg.src = `/api/frame.jpg?t=${Date.now()}`;
        }
      }, delayMs);
      return;
    }
    scheduleStreamReload(delayMs);
  }

  function scheduleStreamReload(delayMs = 1500) {
    if (useSnapshotFallback || streamRetryTimer) return;
    streamRetryTimer = setTimeout(() => {
      streamRetryTimer = null;
      if (useSnapshotFallback) return;
      videoImg.src = `/api/stream?t=${Date.now()}`;
    }, delayMs);
  }

  function startSnapshotFallback() {
    if (useSnapshotFallback) return;
    useSnapshotFallback = true;
    if (streamRetryTimer) {
      clearTimeout(streamRetryTimer);
      streamRetryTimer = null;
    }
    videoImg.src = `/api/frame.jpg?t=${Date.now()}`;
  }

  videoImg.addEventListener("load", () => {
    if (videoImg.naturalWidth > 0) {
      streamFailCount = 0;
      zeroWidthTicks = 0;
    }
    if (useSnapshotFallback) {
      clearTimeout(snapshotFallbackTimer);
      snapshotFallbackTimer = setTimeout(() => {
        if (useSnapshotFallback) {
          videoImg.src = `/api/frame.jpg?t=${Date.now()}`;
        }
      }, 150);
    }
  });

  videoImg.addEventListener("error", () => {
    if (useSnapshotFallback) {
      clearTimeout(snapshotFallbackTimer);
      snapshotFallbackTimer = setTimeout(() => {
        if (useSnapshotFallback) {
          videoImg.src = `/api/frame.jpg?t=${Date.now()}`;
        }
      }, 1000);
      return;
    }
    streamFailCount += 1;
    if (streamFailCount >= 3) {
      startSnapshotFallback();
    } else {
      scheduleStreamReload(1500);
    }
  });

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

  function showAlertBanner(displayTime) {
    els.alertTime.textContent = displayTime || new Date().toLocaleTimeString("id-ID");
    els.alertBanner.classList.remove("hidden");
    clearTimeout(alertTimer);
    alertTimer = setTimeout(() => els.alertBanner.classList.add("hidden"), 4500);
  }

  function syncControlsFromConfig() {
    els.chkZoneEnabled.checked = Boolean(config.zone_enabled);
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
    }
  }

  function getImageRenderRect() {
    const cw = overlayCanvas.width;
    const ch = overlayCanvas.height;
    const iw = videoImg.naturalWidth || 640;
    const ih = videoImg.naturalHeight || 360;
    const scale = Math.min(cw / iw, ch / ih);
    const rw = iw * scale;
    const rh = ih * scale;
    const ox = (cw - rw) / 2;
    const oy = (ch - rh) / 2;
    return { ox, oy, rw, rh };
  }

  function drawOverlay() {
    const rect = videoStage.getBoundingClientRect();
    if (overlayCanvas.width !== Math.round(rect.width) || overlayCanvas.height !== Math.round(rect.height)) {
      overlayCanvas.width = Math.max(1, Math.round(rect.width));
      overlayCanvas.height = Math.max(1, Math.round(rect.height));
    }

    ctx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
    const { ox, oy, rw, rh } = getImageRenderRect();
    const anyIntruding = currentBoxes.some((b) => b.in_zone);

    const activePoly = isDrawingZone ? draftPoints : config.zone_polygon;
    if ((config.zone_enabled || isDrawingZone) && activePoly && activePoly.length > 0) {
      ctx.save();
      ctx.beginPath();
      activePoly.forEach(([nx, ny], idx) => {
        const px = ox + nx * rw;
        const py = oy + ny * rh;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      if (!isDrawingZone && activePoly.length >= 3) {
        ctx.closePath();
        ctx.fillStyle = anyIntruding ? "rgba(239, 68, 68, 0.18)" : "rgba(59, 130, 246, 0.12)";
        ctx.fill();
      }
      ctx.lineWidth = 2;
      ctx.strokeStyle = isDrawingZone ? "#60a5fa" : anyIntruding ? "#ef4444" : "#3b82f6";
      ctx.stroke();

      if (isDrawingZone) {
        activePoly.forEach(([nx, ny]) => {
          ctx.beginPath();
          ctx.arc(ox + nx * rw, oy + ny * rh, 4.5, 0, Math.PI * 2);
          ctx.fillStyle = "#60a5fa";
          ctx.fill();
        });
      }
      ctx.restore();
    }

    currentBoxes.forEach((item) => {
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

    requestAnimationFrame(drawOverlay);
  }

  async function detectLoop() {
    if (aiMode === "browser" && cocoModel && videoImg.naturalWidth > 0) {
      try {
        const w = videoImg.naturalWidth;
        const h = videoImg.naturalHeight;
        if (captureCanvas.width !== w || captureCanvas.height !== h) {
          captureCanvas.width = w;
          captureCanvas.height = h;
        }
        captureCtx.drawImage(videoImg, 0, 0, w, h);

        const preds = await cocoModel.detect(captureCanvas);
        const threshold = config.confidence_threshold || 0.45;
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
              in_zone: boxEntersZone(normBox, config.zone_polygon, config.zone_enabled),
            };
          });

        currentBoxes = persons;
        const intruding = persons.filter((p) => p.in_zone);
        const now = Date.now();
        if (intruding.length > 0 && now - lastClientPostTs > 1500) {
          lastClientPostTs = now;
          const frameB64 = captureCanvas.toDataURL("image/jpeg", 0.85);
          apiFetch("/api/events", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ boxes: intruding, frame_b64: frameB64 }),
          }).catch(() => {});
        }
      } catch (_) {
        // Skip single-frame inference glitch cleanly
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
      const card = document.createElement("div");
      card.className = "event-row";
      card.innerHTML = `
        <img src="${ev.snapshot_url}" alt="Snapshot" loading="lazy" />
        <div class="event-meta">
          <strong>${ev.person_count} Manusia Masuk</strong>
          <span>${ev.display_time}</span>
          <span>CH ${ev.channel} · ${Math.round((ev.max_confidence || 0) * 100)}%</span>
        </div>
      `;
      card.addEventListener("click", () => {
        els.modalImg.src = ev.snapshot_url;
        els.modalTitle.textContent = `CH ${ev.channel} — ${ev.display_time} (${ev.person_count} orang)`;
        els.snapshotModal.classList.remove("hidden");
      });
      els.eventsList.appendChild(card);
    });
  }

  function syncQuickCameraSelect(cameras, activeCameraId, currentIp, currentChannel) {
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
      if (cam.is_active || (activeCameraId && cam.id === activeCameraId)) {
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
      const modeTag = st.demo_mode ? "SIMULASI" : st.nvr_ip;
      els.cameraInfo.textContent = `${modeTag} · CH ${st.channel} · ${st.subtype === 0 ? "MAIN" : "SUB"}`;
      els.fpsBadge.textContent = `${Number(st.fps || 0).toFixed(1)} FPS`;
      if (st.user?.username) {
        els.userTag.textContent = st.user.username;
      }
      syncQuickCameraSelect(st.cameras, st.active_camera_id, st.nvr_ip, st.channel);

      if (st.stream_state === "connected" || st.stream_state === "demo") {
        els.streamBadge.textContent = st.demo_mode ? "SIMULASI" : "LIVE";
        els.streamBadge.className = "status-text ok";
        els.liveDot.className = "status-dot ok";
        els.streamOverlayMsg.classList.add("hidden");
        const recoveredFromDisconnect =
          lastStreamState && lastStreamState !== "connected" && lastStreamState !== "demo";
        if (recoveredFromDisconnect) {
          zeroWidthTicks = 0;
          reloadVideo(200);
        } else if (st.frames_received > 0 && videoImg.naturalWidth === 0) {
          zeroWidthTicks += 1;
          if (zeroWidthTicks >= 2) {
            zeroWidthTicks = 0;
            streamFailCount += 1;
            if (streamFailCount >= 3) {
              startSnapshotFallback();
            } else {
              scheduleStreamReload(300);
            }
          }
        } else if (videoImg.naturalWidth > 0) {
          zeroWidthTicks = 0;
        }
      } else if (st.stream_state === "reconnecting" || st.stream_state === "starting") {
        els.streamBadge.textContent = "MENGHUBUNGKAN";
        els.streamBadge.className = "status-text warn";
        els.liveDot.className = "status-dot";
        els.streamOverlayMsg.textContent = `Menghubungkan ke ${st.nvr_ip} (CH ${st.channel})...`;
        els.streamOverlayMsg.classList.remove("hidden");
      } else {
        els.streamBadge.textContent = "ERROR";
        els.streamBadge.className = "status-text err";
        els.liveDot.className = "status-dot err";
        els.streamOverlayMsg.textContent = `Gagal koneksi NVR: ${st.last_error || "cek IP/channel/password di Admin"}`;
        els.streamOverlayMsg.classList.remove("hidden");
      }
      lastStreamState = st.stream_state;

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
      lastStreamState = "offline";
      els.streamBadge.textContent = "OFFLINE";
      els.streamBadge.className = "status-text err";
      els.liveDot.className = "status-dot err";
      els.streamOverlayMsg.textContent = "Koneksi ke server terputus, mencoba ulang...";
      els.streamOverlayMsg.classList.remove("hidden");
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
          showAlertBanner(data.event?.display_time);
          if (config.pwa_enabled !== false && window.cctvPwa && data.event) {
            const ev = data.event;
            const zoneNote = config.zone_enabled ? "di dalam zona pantau" : "di area kamera";
            window.cctvPwa
              .showNotification({
                title: `PERINGATAN CCTV (Channel ${ev.channel || "-"})`,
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
          currentBoxes = (data.boxes || []).map((b) => ({
            ...b,
            in_zone: boxEntersZone(b.box, config.zone_polygon, config.zone_enabled),
          }));
        } else if (data.type === "config") {
          config = data.config;
          syncControlsFromConfig();
        } else if (data.type === "events_cleared") {
          renderEvents([]);
        } else if (data.type === "stream_reconfigured") {
          currentBoxes = [];
          reloadVideo(250);
          refreshStatus();
        }
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(connectWebSocket, 3000);
  }

  function setDrawingMode(active) {
    isDrawingZone = active;
    draftPoints = [];
    videoStage.classList.toggle("drawing", active);
    els.drawHint.classList.toggle("hidden", !active);
    els.btnFinishZone.classList.toggle("hidden", !active);
    els.btnCancelZone.classList.toggle("hidden", !active);
    els.btnDrawZone.classList.toggle("hidden", active);
  }

  overlayCanvas.addEventListener("click", (evt) => {
    if (!isDrawingZone) return;
    const rect = overlayCanvas.getBoundingClientRect();
    const cx = evt.clientX - rect.left;
    const cy = evt.clientY - rect.top;
    const { ox, oy, rw, rh } = getImageRenderRect();
    const nx = Math.max(0, Math.min(1, (cx - ox) / rw));
    const ny = Math.max(0, Math.min(1, (cy - oy) / rh));
    draftPoints.push([Number(nx.toFixed(4)), Number(ny.toFixed(4))]);
  });

  els.btnDrawZone.addEventListener("click", () => setDrawingMode(true));
  els.btnCancelZone.addEventListener("click", () => setDrawingMode(false));
  els.btnFinishZone.addEventListener("click", async () => {
    if (draftPoints.length < 3) {
      alert("Klik minimal 3 titik untuk membuat area zona.");
      return;
    }
    const poly = [...draftPoints];
    setDrawingMode(false);
    await saveConfig({ zone_polygon: poly, zone_enabled: true });
  });

  els.btnResetZone.addEventListener("click", () =>
    saveConfig({ zone_polygon: [[0.2, 0.25], [0.8, 0.25], [0.8, 0.9], [0.2, 0.9]], zone_enabled: true })
  );
  els.btnTestSound.addEventListener("click", playAlertSound);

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
      els.pwaBadge.textContent = subCount && subCount > 0 ? `PWA: AKTIF (${subCount})` : "PWA: AKTIF";
      els.pwaBadge.className = "status-text ok";
      els.btnEnablePwa.textContent = "Tes Notif PWA";
      els.btnEnablePwa.className = "btn btn-ghost btn-sm";
      if (els.pwaControlDesc) {
        els.pwaControlDesc.textContent =
          subCount && subCount > 0
            ? "Aktif (Push background + popup browser)."
            : "Aktif (popup saat aplikasi/tab terbuka).";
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
    saveConfig({ zone_enabled: els.chkZoneEnabled.checked })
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
    const camId = els.quickCameraSelect.value;
    if (!camId) return;
    await apiFetch(`/api/admin/cameras/${camId}/activate`, { method: "POST" });
    currentBoxes = [];
    reloadVideo(250);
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
    requestAnimationFrame(drawOverlay);
    setInterval(refreshStatus, 3000);
    loadBrowserModel().then(detectLoop);
  }

  init().catch(() => {});
})();

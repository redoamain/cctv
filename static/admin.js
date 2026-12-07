(() => {
  const els = {
    userTag: document.getElementById("userTag"),
    btnLogout: document.getElementById("btnLogout"),
    adminSubtitle: document.getElementById("adminSubtitle"),
    activeRtspLabel: document.getElementById("activeRtspLabel"),
    dbPathLabel: document.getElementById("dbPathLabel"),
    nvrForm: document.getElementById("nvrForm"),
    nvrIp: document.getElementById("nvrIp"),
    nvrPort: document.getElementById("nvrPort"),
    nvrChannel: document.getElementById("nvrChannel"),
    nvrSubtype: document.getElementById("nvrSubtype"),
    nvrUser: document.getElementById("nvrUser"),
    nvrPass: document.getElementById("nvrPass"),
    nvrPassHint: document.getElementById("nvrPassHint"),
    demoMode: document.getElementById("demoMode"),
    btnTestNvrRtsp: document.getElementById("btnTestNvrRtsp"),
    nvrFeedback: document.getElementById("nvrFeedback"),
    notifyForm: document.getElementById("notifyForm"),
    aiMode: document.getElementById("aiMode"),
    tgToken: document.getElementById("tgToken"),
    tgTokenHint: document.getElementById("tgTokenHint"),
    tgChatId: document.getElementById("tgChatId"),
    tgScheduleEnabled: document.getElementById("tgScheduleEnabled"),
    pwaScheduleEnabled: document.getElementById("pwaScheduleEnabled"),
    tgStartTime: document.getElementById("tgStartTime"),
    tgEndTime: document.getElementById("tgEndTime"),
    tgScheduleHint: document.getElementById("tgScheduleHint"),
    adminAppClockLabel: document.getElementById("adminAppClockLabel"),
    clockServerCompare: document.getElementById("clockServerCompare"),
    clockForm: document.getElementById("clockForm"),
    appTimezone: document.getElementById("appTimezone"),
    clockOffsetSeconds: document.getElementById("clockOffsetSeconds"),
    cctvManualTime: document.getElementById("cctvManualTime"),
    nvrHttpPort: document.getElementById("nvrHttpPort"),
    btnSyncManualCctv: document.getElementById("btnSyncManualCctv"),
    btnSyncNvrClock: document.getElementById("btnSyncNvrClock"),
    btnSyncBrowserClock: document.getElementById("btnSyncBrowserClock"),
    btnResetClockOffset: document.getElementById("btnResetClockOffset"),
    clockFeedback: document.getElementById("clockFeedback"),
    btnTestTelegram: document.getElementById("btnTestTelegram"),
    notifyFeedback: document.getElementById("notifyFeedback"),
    pwaAdminStatusLabel: document.getElementById("pwaAdminStatusLabel"),
    pwaAdminHint: document.getElementById("pwaAdminHint"),
    btnAdminEnablePwa: document.getElementById("btnAdminEnablePwa"),
    btnAdminTestPwa: document.getElementById("btnAdminTestPwa"),
    btnAdminDisablePwa: document.getElementById("btnAdminDisablePwa"),
    pwaFeedback: document.getElementById("pwaFeedback"),
    cameraTableBody: document.getElementById("cameraTableBody"),
    presetForm: document.getElementById("presetForm"),
    presetId: document.getElementById("presetId"),
    presetName: document.getElementById("presetName"),
    presetIp: document.getElementById("presetIp"),
    presetChannel: document.getElementById("presetChannel"),
    presetPort: document.getElementById("presetPort"),
    presetSubtype: document.getElementById("presetSubtype"),
    presetUser: document.getElementById("presetUser"),
    presetPass: document.getElementById("presetPass"),
    presetShowInGrid: document.getElementById("presetShowInGrid"),
    btnSavePreset: document.getElementById("btnSavePreset"),
    btnTestPresetRtsp: document.getElementById("btnTestPresetRtsp"),
    btnCancelPreset: document.getElementById("btnCancelPreset"),
    presetFeedback: document.getElementById("presetFeedback"),
    passwordForm: document.getElementById("passwordForm"),
    currentPassword: document.getElementById("currentPassword"),
    newPassword: document.getElementById("newPassword"),
    confirmPassword: document.getElementById("confirmPassword"),
    passwordFeedback: document.getElementById("passwordFeedback"),
  };

  let cachedCameras = [];
  let adminClockDeltaMs = null;
  let adminTzLabel = "";

  function updateAdminClockTick() {
    if (!els.adminAppClockLabel || adminClockDeltaMs === null) return;
    const d = new Date(Date.now() + adminClockDeltaMs);
    const yyyy = d.getUTCFullYear();
    const mon = String(d.getUTCMonth() + 1).padStart(2, "0");
    const day = String(d.getUTCDate()).padStart(2, "0");
    const hh = String(d.getUTCHours()).padStart(2, "0");
    const mm = String(d.getUTCMinutes()).padStart(2, "0");
    const ss = String(d.getUTCSeconds()).padStart(2, "0");
    els.adminAppClockLabel.textContent = `${yyyy}-${mon}-${day} ${hh}:${mm}:${ss}${adminTzLabel ? " " + adminTzLabel : ""}`;
  }

  function ensureTimezoneOption(tzValue) {
    if (!tzValue) return;
    const exists = Array.from(els.appTimezone.options).some((opt) => opt.value === tzValue);
    if (!exists) {
      const opt = document.createElement("option");
      opt.value = tzValue;
      opt.textContent = tzValue;
      els.appTimezone.appendChild(opt);
    }
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    if (resp.status === 401) {
      window.location.href = "/login";
      throw new Error("Unauthorized");
    }
    return resp;
  }

  function showFeedback(el, ok, msg) {
    el.textContent = msg;
    el.className = `feedback ${ok ? "ok" : "err"}`;
    el.classList.remove("hidden");
  }

  function applySettingsToForm(s) {
    els.nvrIp.value = s.nvr_ip || "";
    els.nvrPort.value = String(s.nvr_rtsp_port || 554);
    els.nvrChannel.value = String(s.nvr_channel || 1);
    els.nvrSubtype.value = String(s.nvr_subtype ?? 1);
    els.nvrUser.value = s.nvr_user || "";
    els.nvrPass.value = "";
    els.nvrPassHint.textContent = s.has_nvr_pass
      ? "Status: password tersimpan (kosongkan jika tidak ingin mengubah)"
      : "Status: belum ada password";
    els.demoMode.checked = Boolean(s.demo_mode);

    els.aiMode.value = s.ai_mode || "browser";
    els.tgToken.value = "";
    els.tgTokenHint.textContent = s.has_telegram_token
      ? `Token tersimpan: ${s.telegram_token_masked}`
      : "Token: belum diisi";
    els.tgChatId.value = s.telegram_chat_id || "";
    const schedOn = s.telegram_schedule_enabled !== false;
    const pwaSchedOn = s.pwa_schedule_enabled !== false;
    els.tgScheduleEnabled.checked = schedOn;
    els.pwaScheduleEnabled.checked = pwaSchedOn;
    els.pwaScheduleEnabled.disabled = !schedOn;
    els.tgStartTime.value = s.telegram_start_time || "16:05";
    els.tgEndTime.value = s.telegram_end_time || "06:00";
    els.tgStartTime.disabled = !schedOn;
    els.tgEndTime.disabled = !schedOn;
    if (!schedOn) {
      els.tgScheduleHint.textContent = "Jadwal nonaktif (notifikasi Telegram & PWA aktif 24 jam).";
    } else {
      const stateText = s.telegram_in_schedule ? "Sedang dalam jam aktif" : "Saat ini di luar jam aktif";
      const clockRef = s.app_clock_hhmmss ? ` · Jam aplikasi ${s.app_clock_hhmmss} ${s.app_tz_label || ""}` : "";
      const pwaNote = pwaSchedOn ? "Telegram + PWA" : "Telegram saja";
      els.tgScheduleHint.textContent = `Aktif ${els.tgStartTime.value} – ${els.tgEndTime.value} (${pwaNote}, ${stateText}${clockRef}).`;
    }

    const tzVal = s.app_timezone || "Asia/Jakarta";
    ensureTimezoneOption(tzVal);
    els.appTimezone.value = tzVal;
    const offsetSec = Number(s.clock_offset_seconds || 0);
    els.clockOffsetSeconds.value = String(offsetSec);
    if (typeof s.app_wall_epoch_ms === "number") {
      adminClockDeltaMs = s.app_wall_epoch_ms - Date.now();
      adminTzLabel = s.app_tz_label || "";
      updateAdminClockTick();
      if (document.activeElement !== els.cctvManualTime) {
        const d = new Date(s.app_wall_epoch_ms);
        const yyyy = d.getUTCFullYear();
        const mon = String(d.getUTCMonth() + 1).padStart(2, "0");
        const day = String(d.getUTCDate()).padStart(2, "0");
        const hh = String(d.getUTCHours()).padStart(2, "0");
        const mm = String(d.getUTCMinutes()).padStart(2, "0");
        const ss = String(d.getUTCSeconds()).padStart(2, "0");
        els.cctvManualTime.value = `${yyyy}-${mon}-${day}T${hh}:${mm}:${ss}`;
      }
    }
    if (els.clockServerCompare) {
      const signOffset = offsetSec >= 0 ? `+${offsetSec}` : `${offsetSec}`;
      els.clockServerCompare.textContent =
        `Jam Server OS: ${s.server_os_time_display || "-"} · Zona Aplikasi: ${tzVal} · Selisih: ${signOffset} detik.`;
    }

    els.activeRtspLabel.textContent = s.demo_mode
      ? `SIMULASI · CH ${s.nvr_channel}`
      : `${s.nvr_ip}:${s.nvr_rtsp_port} · CH ${s.nvr_channel}`;
    els.adminSubtitle.textContent = `Aktif: ${s.nvr_ip} (CH ${s.nvr_channel})`;
    els.dbPathLabel.textContent = "SQLite · cctv.db";
  }

  async function loadSettings() {
    const resp = await apiFetch("/api/admin/settings");
    if (resp.ok) {
      applySettingsToForm(await resp.json());
    }
  }

  function resetPresetForm() {
    els.presetId.value = "";
    els.presetName.value = "";
    els.presetIp.value = els.nvrIp.value || "192.168.9.26";
    els.presetChannel.value = "1";
    els.presetPort.value = els.nvrPort.value || "554";
    els.presetSubtype.value = "1";
    els.presetUser.value = els.nvrUser.value || "admin";
    els.presetPass.value = "";
    if (els.presetShowInGrid) els.presetShowInGrid.checked = true;
    els.btnSavePreset.textContent = "Tambah Preset";
    els.btnCancelPreset.classList.add("hidden");
  }

  function renderCameras(cameras) {
    cachedCameras = cameras;
    if (!cameras.length) {
      els.cameraTableBody.innerHTML =
        '<tr><td colspan="4" class="empty-state">Belum ada preset kamera.</td></tr>';
      return;
    }

    els.cameraTableBody.innerHTML = "";
    cameras.forEach((cam) => {
      const tr = document.createElement("tr");
      const statusHtml = cam.is_active
        ? '<span class="tag active">AKTIF</span>'
        : '<span class="tag">SIAP</span>';

      const gridBtnLabel = cam.show_in_grid ? "Sembunyikan" : "Tampilkan";
      const gridTag = cam.show_in_grid ? '<span class="tag active">LAYAR</span>' : '<span class="tag">SEMBUNYI</span>';

      tr.innerHTML = `
        <td><strong>${cam.name}</strong></td>
        <td class="mono">${cam.nvr_ip}:${cam.nvr_rtsp_port} / CH ${cam.nvr_channel}</td>
        <td>${statusHtml} ${gridTag}</td>
        <td>
          <div class="row-actions">
            <button class="btn btn-ghost btn-sm js-grid-toggle" type="button">${gridBtnLabel}</button>
            ${cam.is_active ? "" : '<button class="btn btn-primary btn-sm js-activate" type="button">Aktifkan</button>'}
            <button class="btn btn-ghost btn-sm js-edit" type="button">Edit</button>
            ${cam.is_active ? "" : '<button class="btn btn-danger btn-sm js-delete" type="button">Hapus</button>'}
          </div>
        </td>
      `;

      tr.querySelector(".js-grid-toggle").addEventListener("click", async () => {
        const resp = await apiFetch(`/api/cameras/${cam.id}/grid`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ show_in_grid: !cam.show_in_grid }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok) {
          await loadCameras();
          showFeedback(
            els.presetFeedback,
            true,
            `${cam.name} ${!cam.show_in_grid ? "ditampilkan di layar" : "disembunyikan dari layar"}.`
          );
        } else {
          showFeedback(els.presetFeedback, false, data.error || "Gagal mengubah tampilan layar kamera.");
        }
      });

      const activateBtn = tr.querySelector(".js-activate");
      if (activateBtn) {
        activateBtn.addEventListener("click", async () => {
          const resp = await apiFetch(`/api/admin/cameras/${cam.id}/activate`, {
            method: "POST",
          });
          const data = await resp.json().catch(() => ({}));
          if (resp.ok && data.settings) {
            applySettingsToForm(data.settings);
            await loadCameras();
            showFeedback(
              els.presetFeedback,
              true,
              `Berhasil beralih ke ${cam.name} (${cam.nvr_ip} CH ${cam.nvr_channel}).`
            );
          } else {
            showFeedback(els.presetFeedback, false, data.error || "Gagal mengaktifkan kamera.");
          }
        });
      }

      tr.querySelector(".js-edit").addEventListener("click", () => {
        els.presetId.value = String(cam.id);
        els.presetName.value = cam.name;
        els.presetIp.value = cam.nvr_ip;
        els.presetChannel.value = String(cam.nvr_channel);
        els.presetPort.value = String(cam.nvr_rtsp_port);
        els.presetSubtype.value = String(cam.nvr_subtype);
        els.presetUser.value = cam.nvr_user;
        els.presetPass.value = "";
        if (els.presetShowInGrid) els.presetShowInGrid.checked = cam.show_in_grid !== false;
        els.btnSavePreset.textContent = "Simpan Perubahan";
        els.btnCancelPreset.classList.remove("hidden");
      });

      const delBtn = tr.querySelector(".js-delete");
      if (delBtn) {
        delBtn.addEventListener("click", async () => {
          const resp = await apiFetch(`/api/admin/cameras/${cam.id}`, {
            method: "DELETE",
          });
          if (resp.ok) {
            await loadCameras();
            showFeedback(els.presetFeedback, true, `Preset "${cam.name}" dihapus.`);
          } else {
            const data = await resp.json().catch(() => ({}));
            showFeedback(els.presetFeedback, false, data.error || "Gagal menghapus preset.");
          }
        });
      }

      els.cameraTableBody.appendChild(tr);
    });
  }

  async function loadCameras() {
    const resp = await apiFetch("/api/admin/cameras");
    if (resp.ok) {
      const data = await resp.json();
      renderCameras(data.cameras || []);
    }
  }

  els.nvrForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const body = {
      nvr_ip: els.nvrIp.value.trim(),
      nvr_rtsp_port: Number(els.nvrPort.value),
      nvr_channel: Number(els.nvrChannel.value),
      nvr_subtype: Number(els.nvrSubtype.value),
      nvr_user: els.nvrUser.value.trim(),
      demo_mode: els.demoMode.checked,
    };
    if (els.nvrPass.value !== "") {
      body.nvr_pass = els.nvrPass.value;
    }

    const resp = await apiFetch("/api/admin/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.settings) {
      applySettingsToForm(data.settings);
      showFeedback(
        els.nvrFeedback,
        true,
        `Koneksi diperbarui ke ${data.settings.nvr_ip} Channel ${data.settings.nvr_channel}. Stream dihubungkan ulang.`
      );
    } else {
      showFeedback(els.nvrFeedback, false, data.error || "Gagal menyimpan koneksi NVR.");
    }
  });

  async function runRtspTest(btnEl, feedbackEl, payload) {
    btnEl.disabled = true;
    try {
      const resp = await apiFetch("/api/admin/nvr/test-rtsp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      showFeedback(feedbackEl, resp.ok && data.ok, data.detail || "Gagal menguji koneksi RTSP.");
    } finally {
      btnEl.disabled = false;
    }
  }

  els.btnTestNvrRtsp.addEventListener("click", () => {
    const payload = {
      nvr_ip: els.nvrIp.value.trim(),
      nvr_rtsp_port: Number(els.nvrPort.value),
      nvr_channel: Number(els.nvrChannel.value),
      nvr_subtype: Number(els.nvrSubtype.value),
      nvr_user: els.nvrUser.value.trim(),
    };
    if (els.nvrPass.value !== "") payload.nvr_pass = els.nvrPass.value;
    runRtspTest(els.btnTestNvrRtsp, els.nvrFeedback, payload);
  });

  els.btnTestPresetRtsp.addEventListener("click", () => {
    const payload = {
      nvr_ip: els.presetIp.value.trim(),
      nvr_rtsp_port: Number(els.presetPort.value),
      nvr_channel: Number(els.presetChannel.value),
      nvr_subtype: Number(els.presetSubtype.value),
      nvr_user: els.presetUser.value.trim(),
    };
    if (els.presetId.value) payload.camera_id = Number(els.presetId.value);
    if (els.presetPass.value !== "") payload.nvr_pass = els.presetPass.value;
    runRtspTest(els.btnTestPresetRtsp, els.presetFeedback, payload);
  });

  els.tgScheduleEnabled.addEventListener("change", () => {
    const on = els.tgScheduleEnabled.checked;
    els.pwaScheduleEnabled.disabled = !on;
    els.tgStartTime.disabled = !on;
    els.tgEndTime.disabled = !on;
  });

  els.clockForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const resp = await apiFetch("/api/admin/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        app_timezone: els.appTimezone.value,
        clock_offset_seconds: Number(els.clockOffsetSeconds.value || 0),
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.settings) {
      applySettingsToForm(data.settings);
      showFeedback(
        els.clockFeedback,
        true,
        `Jam aplikasi diperbarui (${data.settings.app_clock_display} ${data.settings.app_tz_label || ""}).`
      );
    } else {
      showFeedback(els.clockFeedback, false, data.error || "Gagal menyimpan pengaturan jam.");
    }
  });

  els.btnSyncManualCctv.addEventListener("click", async () => {
    const raw = (els.cctvManualTime.value || "").trim();
    if (!raw) {
      showFeedback(els.clockFeedback, false, "Isi jam CCTV terlebih dahulu.");
      return;
    }
    els.btnSyncManualCctv.disabled = true;
    try {
      const resp = await apiFetch("/api/admin/clock/sync-manual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          cctv_time: raw,
          app_timezone: els.appTimezone.value,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.settings) {
        applySettingsToForm(data.settings);
      }
      showFeedback(els.clockFeedback, resp.ok && data.ok, data.detail || "Gagal menyamakan jam CCTV.");
    } finally {
      els.btnSyncManualCctv.disabled = false;
    }
  });

  els.btnSyncNvrClock.addEventListener("click", async () => {
    els.btnSyncNvrClock.disabled = true;
    try {
      const resp = await apiFetch("/api/admin/clock/sync-nvr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          http_port: Number(els.nvrHttpPort.value || 80),
          app_timezone: els.appTimezone.value,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.settings) {
        applySettingsToForm(data.settings);
      }
      showFeedback(els.clockFeedback, resp.ok && data.ok, data.detail || "Gagal membaca jam dari NVR.");
    } finally {
      els.btnSyncNvrClock.disabled = false;
    }
  });

  els.btnSyncBrowserClock.addEventListener("click", async () => {
    els.btnSyncBrowserClock.disabled = true;
    try {
      let browserTz = "";
      try {
        browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
      } catch (_) {}
      const resp = await apiFetch("/api/admin/clock/sync-browser", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          browser_epoch_ms: Date.now(),
          browser_timezone: browserTz,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.settings) {
        applySettingsToForm(data.settings);
      }
      showFeedback(els.clockFeedback, resp.ok && data.ok, data.detail || "Gagal menyamakan dengan browser.");
    } finally {
      els.btnSyncBrowserClock.disabled = false;
    }
  });

  els.btnResetClockOffset.addEventListener("click", async () => {
    const resp = await apiFetch("/api/admin/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        app_timezone: els.appTimezone.value,
        clock_offset_seconds: 0,
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.settings) {
      applySettingsToForm(data.settings);
      showFeedback(els.clockFeedback, true, "Selisih jam direset ke 0 detik.");
    } else {
      showFeedback(els.clockFeedback, false, data.error || "Gagal mereset selisih jam.");
    }
  });

  els.notifyForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const body = {
      ai_mode: els.aiMode.value,
      telegram_chat_id: els.tgChatId.value.trim(),
      telegram_schedule_enabled: els.tgScheduleEnabled.checked,
      pwa_schedule_enabled: els.pwaScheduleEnabled.checked,
      telegram_start_time: els.tgStartTime.value || "16:05",
      telegram_end_time: els.tgEndTime.value || "06:00",
    };
    if (els.tgToken.value.trim() !== "") {
      body.telegram_bot_token = els.tgToken.value.trim();
    }

    const resp = await apiFetch("/api/admin/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.settings) {
      applySettingsToForm(data.settings);
      showFeedback(els.notifyFeedback, true, "Pengaturan AI & Telegram tersimpan.");
    } else {
      showFeedback(els.notifyFeedback, false, data.error || "Gagal menyimpan pengaturan.");
    }
  });

  els.btnTestTelegram.addEventListener("click", async () => {
    els.btnTestTelegram.disabled = true;
    try {
      const payload = {
        telegram_chat_id: els.tgChatId.value.trim(),
      };
      if (els.tgToken.value.trim() !== "") {
        payload.telegram_bot_token = els.tgToken.value.trim();
      }
      const resp = await apiFetch("/api/admin/telegram/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      showFeedback(els.notifyFeedback, resp.ok && data.ok, data.detail || "Gagal menguji Telegram.");
    } finally {
      els.btnTestTelegram.disabled = false;
    }
  });

  els.presetForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const body = {
      name: els.presetName.value.trim(),
      nvr_ip: els.presetIp.value.trim(),
      nvr_channel: Number(els.presetChannel.value),
      nvr_rtsp_port: Number(els.presetPort.value),
      nvr_subtype: Number(els.presetSubtype.value),
      nvr_user: els.presetUser.value.trim(),
      show_in_grid: els.presetShowInGrid ? els.presetShowInGrid.checked : true,
    };
    if (els.presetId.value) {
      body.id = Number(els.presetId.value);
    }
    if (els.presetPass.value !== "") {
      body.nvr_pass = els.presetPass.value;
    }

    const resp = await apiFetch("/api/admin/cameras", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok) {
      resetPresetForm();
      await loadCameras();
      showFeedback(els.presetFeedback, true, "Preset kamera tersimpan ke SQLite.");
    } else {
      showFeedback(els.presetFeedback, false, data.error || "Gagal menyimpan preset kamera.");
    }
  });

  els.btnCancelPreset.addEventListener("click", resetPresetForm);

  els.passwordForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (els.newPassword.value !== els.confirmPassword.value) {
      showFeedback(els.passwordFeedback, false, "Konfirmasi password baru tidak cocok.");
      return;
    }
    const resp = await apiFetch("/api/admin/password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        current_password: els.currentPassword.value,
        new_password: els.newPassword.value,
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok) {
      els.passwordForm.reset();
      showFeedback(els.passwordFeedback, true, "Password admin berhasil diperbarui.");
    } else {
      showFeedback(els.passwordFeedback, false, data.error || "Gagal mengubah password.");
    }
  });

  els.btnLogout.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  async function refreshPwaAdminStatus() {
    if (!window.cctvPwa) return;
    const perm = window.cctvPwa.getPermissionState();
    const st = await window.cctvPwa.getPushStatus().catch(() => null);
    const sub = await window.cctvPwa.getCurrentSubscription().catch(() => null);
    const count = st ? st.subscription_count : 0;
    const webpushReady = st ? st.webpush_available : false;

    if (perm === "granted") {
      els.pwaAdminStatusLabel.textContent = sub
        ? `Aktif · ${count} perangkat terdaftar`
        : "Aktif (tab terbuka)";
    } else if (perm === "denied") {
      els.pwaAdminStatusLabel.textContent = "Diblokir browser";
    } else {
      els.pwaAdminStatusLabel.textContent = "Belum diaktifkan";
    }

    if (!webpushReady) {
      els.pwaAdminHint.textContent =
        "Notifikasi PWA saat tab/app terbuka siap digunakan. Untuk background push saat app tertutup, install paket Python 'cryptography'.";
    } else {
      els.pwaAdminHint.textContent =
        "Web Push VAPID siap. Install aplikasi lewat menu browser ('Install app' / 'Add to Home Screen') lalu aktifkan notifikasi di perangkat Anda.";
    }
  }

  els.btnAdminEnablePwa.addEventListener("click", async () => {
    if (!window.cctvPwa) return;
    els.btnAdminEnablePwa.disabled = true;
    try {
      const res = await window.cctvPwa.enablePushNotifications();
      showFeedback(els.pwaFeedback, res.ok, res.detail);
      await refreshPwaAdminStatus();
    } finally {
      els.btnAdminEnablePwa.disabled = false;
    }
  });

  els.btnAdminTestPwa.addEventListener("click", async () => {
    if (!window.cctvPwa) return;
    els.btnAdminTestPwa.disabled = true;
    try {
      const res = await window.cctvPwa.testNotification();
      showFeedback(els.pwaFeedback, res.ok, res.detail);
      await refreshPwaAdminStatus();
    } finally {
      els.btnAdminTestPwa.disabled = false;
    }
  });

  els.btnAdminDisablePwa.addEventListener("click", async () => {
    if (!window.cctvPwa) return;
    await window.cctvPwa.disablePushNotifications();
    showFeedback(els.pwaFeedback, true, "Langganan Web Push untuk perangkat ini dinonaktifkan.");
    await refreshPwaAdminStatus();
  });

  async function init() {
    if (window.cctvPwa) {
      await window.cctvPwa.registerServiceWorker();
      await window.cctvPwa.syncExistingSubscription().catch(() => {});
    }
    const meResp = await apiFetch("/api/auth/me");
    if (meResp.ok) {
      const me = await meResp.json();
      els.userTag.textContent = me.user?.username || "admin";
    }
    await loadSettings();
    await loadCameras();
    await refreshPwaAdminStatus();
    resetPresetForm();
    setInterval(updateAdminClockTick, 1000);
  }

  init().catch(() => {});
})();

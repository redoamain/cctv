(() => {
  let swRegPromise = null;

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const rawData = window.atob(base64);
    const outputArray = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; ++i) {
      outputArray[i] = rawData.charCodeAt(i);
    }
    return outputArray;
  }

  async function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return null;
    if (!swRegPromise) {
      swRegPromise = navigator.serviceWorker
        .register("/sw.js", { scope: "/" })
        .catch(() => null);
    }
    return swRegPromise;
  }

  function getPermissionState() {
    if (!("Notification" in window)) return "unsupported";
    return Notification.permission;
  }

  async function getPushStatus() {
    const resp = await fetch("/api/push/status");
    if (!resp.ok) return null;
    return resp.json();
  }

  async function getCurrentSubscription() {
    const reg = await registerServiceWorker();
    if (!reg || !("pushManager" in reg)) return null;
    return reg.pushManager.getSubscription();
  }

  async function syncExistingSubscription() {
    if (getPermissionState() !== "granted") return false;
    const status = await getPushStatus().catch(() => null);
    if (!status || !status.webpush_available || !status.vapid_public_key) return false;
    const reg = await registerServiceWorker();
    if (!reg || !("pushManager" in reg)) return false;

    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(status.vapid_public_key),
      });
    }
    const resp = await fetch("/api/push/subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub.toJSON()),
    });
    return resp.ok;
  }

  async function enablePushNotifications() {
    if (!("Notification" in window)) {
      return { ok: false, detail: "Browser ini tidak mendukung Notifikasi Web/PWA." };
    }
    if (!window.isSecureContext) {
      return {
        ok: false,
        detail: "Notifikasi PWA membutuhkan HTTPS (atau localhost). Akses via domain HTTPS Anda.",
      };
    }

    const perm = await Notification.requestPermission();
    if (perm !== "granted") {
      return {
        ok: false,
        permission: perm,
        detail:
          perm === "denied"
            ? "Izin notifikasi diblokir di browser. Aktifkan lewat ikon gembok di address bar."
            : "Izin notifikasi belum disetujui.",
      };
    }

    const reg = await registerServiceWorker();
    const status = await getPushStatus().catch(() => null);
    if (reg && "pushManager" in reg && status && status.webpush_available && status.vapid_public_key) {
      try {
        let sub = await reg.pushManager.getSubscription();
        if (!sub) {
          sub = await reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: urlBase64ToUint8Array(status.vapid_public_key),
          });
        }
        const subResp = await fetch("/api/push/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(sub.toJSON()),
        });
        if (subResp.ok) {
          const data = await subResp.json();
          return {
            ok: true,
            mode: "push",
            subscriptionCount: data.subscription_count,
            detail: "Notifikasi Push PWA aktif (tetap masuk meski tab/app ditutup).",
          };
        }
      } catch (err) {
        return {
          ok: true,
          mode: "local",
          detail: `Notif lokal aktif, namun Web Push gagal: ${err.message || err}`,
        };
      }
    }

    return {
      ok: true,
      mode: "local",
      detail: "Notifikasi PWA aktif saat aplikasi/tab terbuka.",
    };
  }

  async function disablePushNotifications() {
    const sub = await getCurrentSubscription().catch(() => null);
    if (sub) {
      const endpoint = sub.endpoint;
      await sub.unsubscribe().catch(() => {});
      await fetch("/api/push/unsubscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ endpoint }),
      }).catch(() => {});
    }
    return { ok: true };
  }

  async function showNotification({ title, body, tag, image, url, requireInteraction }) {
    if (getPermissionState() !== "granted") return false;
    const options = {
      body: body || "",
      icon: "/static/icons/icon-192.png",
      badge: "/static/icons/icon-192.png",
      tag: tag || "cctv-intrusion",
      renotify: true,
      requireInteraction: Boolean(requireInteraction),
      vibrate: [200, 100, 200],
      data: { url: url || "/" },
    };
    if (image) {
      options.image = image;
    }

    const reg = await registerServiceWorker();
    if (reg && typeof reg.showNotification === "function") {
      await reg.showNotification(title || "PERINGATAN CCTV", options);
      return true;
    }
    new Notification(title || "PERINGATAN CCTV", options);
    return true;
  }

  async function testNotification() {
    const enabled = await enablePushNotifications();
    if (!enabled.ok) return enabled;

    if (enabled.mode === "push") {
      const resp = await fetch("/api/push/test", { method: "POST" });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.ok) {
        return { ok: true, detail: data.detail || "Notifikasi uji Web Push terkirim." };
      }
      await showNotification({
        title: "Uji Notifikasi PWA (Lokal)",
        body: `Push server gagal (${data.detail || resp.status}); fallback notifikasi lokal berhasil.`,
        tag: "cctv-pwa-test",
      });
      return {
        ok: true,
        detail: `Notifikasi lokal tampil. Push background: ${data.detail || "gagal"}`,
      };
    }

    await showNotification({
      title: "Uji Notifikasi PWA",
      body: "Notifikasi PWA aktif dan siap memberi peringatan deteksi CCTV.",
      tag: "cctv-pwa-test",
    });
    return { ok: true, detail: "Notifikasi uji PWA berhasil ditampilkan." };
  }

  window.cctvPwa = {
    registerServiceWorker,
    getPermissionState,
    getPushStatus,
    getCurrentSubscription,
    syncExistingSubscription,
    enablePushNotifications,
    disablePushNotifications,
    showNotification,
    testNotification,
  };
})();

(() => {
  const form = document.getElementById("loginForm");
  const usernameEl = document.getElementById("username");
  const passwordEl = document.getElementById("password");
  const errorEl = document.getElementById("loginError");
  const btnEl = document.getElementById("btnLogin");

  form.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    errorEl.classList.add("hidden");
    btnEl.disabled = true;
    btnEl.textContent = "Memeriksa...";

    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: usernameEl.value.trim(),
          password: passwordEl.value,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        errorEl.textContent = data.error || "Login gagal.";
        errorEl.classList.remove("hidden");
        return;
      }
      window.location.href = "/";
    } catch (_) {
      errorEl.textContent = "Tidak dapat terhubung ke server.";
      errorEl.classList.remove("hidden");
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = "Masuk";
    }
  });
})();

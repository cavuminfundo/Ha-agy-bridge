// ponytail: vanilla HTML/JS/CSS with relative ./ paths for HA Ingress; upgrade-trigger: multi-page dashboard
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  let standaloneMode = false;
  let shownPairingValue = null;
  let toastTimer = null;

  function showToast(message, isError = false) {
    const el = $("toast");
    el.textContent = message;
    el.className = isError ? "toast toast-error" : "toast";
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 4500);
  }

  function showLoginScreen() {
    $("dashboard").classList.add("hidden");
    $("login-screen").classList.remove("hidden");
    $("standalone-api-key").focus();
  }

  function showDashboard() {
    $("login-screen").classList.add("hidden");
    $("dashboard").classList.remove("hidden");
  }

  function setBadge(el, text, variant) {
    el.textContent = text;
    el.className = variant ? `badge badge-${variant}` : "badge";
  }

  async function apiFetch(path, options = {}) {
    const resp = await fetch(`./api/${path}`, {
      credentials: "same-origin",
      headers: {
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers || {}),
      },
      ...options,
    });
    if (resp.status === 401 && path !== "session") {
      showLoginScreen();
      throw new Error("Autenticazione richiesta");
    }
    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const detail = typeof data === "object" && data && data.detail ? data.detail : `HTTP ${resp.status}`;
      throw new Error(detail);
    }
    return data;
  }

  function renderStatus(data) {
    standaloneMode = Boolean(data.standalone_mode);
    $("btn-session-logout").classList.toggle("hidden", !standaloneMode);

    const serverState = data.server_state || "UNKNOWN";
    setBadge(
      $("server-badge"),
      serverState,
      serverState === "RUNNING" ? "ok" : serverState === "DEGRADED" ? "err" : "warn"
    );
    $("m-server-state").textContent = serverState;

    const pool = data.pool || {};
    $("m-pool-state").textContent = pool.state || "-";
    $("m-ready-slots").textContent = String(pool.ready_slots ?? 0);
    $("m-busy-slots").textContent = String(pool.busy_slots ?? 0);
    $("m-warm-hits").textContent = String(pool.warm_hits ?? 0);
    $("m-on-demand").textContent = String(pool.on_demand_spawns ?? 0);

    const auth = data.auth || {};
    const authenticated = Boolean(auth.authenticated);
    setBadge($("auth-badge"), authenticated ? "Autenticato" : "Non autenticato", authenticated ? "ok" : "warn");
    $("auth-detail").textContent = auth.detail || "";

    $("pair-api-port").textContent = String(data.api_port ?? "-");
    if (!shownPairingValue) {
      $("pair-api-key").textContent = data.api_key_preview || "-";
    }

    if (data.update_state) {
      renderUpdateState(data.update_state);
    }
  }

  function renderUpdateState(state) {
    const label = state.state || "unknown";
    if (state.current_version !== undefined) {
      $("upd-current").textContent = state.current_version || "n/d";
    }
    if (state.latest_version !== undefined) {
      $("upd-latest").textContent = state.latest_version || "n/d";
    }
    const variant =
      label === "up_to_date" || label === "updated"
        ? "ok"
        : label === "update_available"
          ? "warn"
          : label === "error" || label === "rolled_back"
            ? "err"
            : "";
    setBadge($("upd-badge"), label, variant);
    $("upd-detail").textContent = state.error || "";
  }

  function renderModels(data) {
    const select = $("model-select");
    const previous = select.value;
    select.innerHTML = "";
    const models = Array.isArray(data.models) ? data.models : [];
    const fallback = data.default_model || "";

    if (models.length === 0 && fallback) {
      const opt = document.createElement("option");
      opt.value = fallback;
      opt.textContent = fallback;
      select.appendChild(opt);
      return;
    }

    for (const model of models) {
      const opt = document.createElement("option");
      opt.value = model.id;
      opt.textContent = model.display_name && model.display_name !== model.id
        ? `${model.display_name} (${model.id})`
        : model.id;
      select.appendChild(opt);
    }
    if (previous && models.some((m) => m.id === previous)) {
      select.value = previous;
    } else if (fallback && models.some((m) => m.id === fallback)) {
      select.value = fallback;
    }
  }

  async function refreshStatus() {
    const data = await apiFetch("status");
    renderStatus(data);
    showDashboard();
  }

  async function refreshModels(force = false) {
    const data = await apiFetch(force ? "models/refresh" : "models", {
      method: force ? "POST" : "GET",
    });
    renderModels(data);
  }

  async function refreshUsage() {
    const out = $("usage-output");
    out.textContent = "Caricamento...";
    try {
      const data = await apiFetch("usage");
      out.textContent = data.raw || (data.ok ? "Nessun dato disponibile." : "Errore lettura quota.");
    } catch (err) {
      out.textContent = err.message;
    }
  }

  async function loadAll() {
    try {
      await refreshStatus();
      await refreshModels(false);
    } catch (err) {
      if (err.message !== "Autenticazione richiesta") {
        showToast(err.message, true);
      }
    }
  }

  $("standalone-login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errEl = $("standalone-login-error");
    errEl.classList.add("hidden");
    const submitted = $("standalone-api-key").value;
    try {
      await apiFetch("session", {
        method: "POST",
        body: JSON.stringify({ api_key: submitted }),
      });
      $("standalone-api-key").value = "";
      await loadAll();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  $("btn-session-logout").addEventListener("click", async () => {
    try {
      await apiFetch("session/logout", { method: "POST" });
      shownPairingValue = null;
      showLoginScreen();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-refresh-all").addEventListener("click", loadAll);
  $("btn-refresh-models").addEventListener("click", async () => {
    try {
      await refreshModels(true);
      showToast("Modelli aggiornati.");
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("btn-refresh-usage").addEventListener("click", refreshUsage);

  $("btn-login-start").addEventListener("click", async () => {
    const btn = $("btn-login-start");
    btn.disabled = true;
    try {
      const session = await apiFetch("auth/login/start", { method: "POST" });
      if (session.active && session.auth_url && session.auth_url.startsWith("https://")) {
        const link = $("oauth-link");
        link.href = session.auth_url;
        link.textContent = session.auth_url;
        $("oauth-flow").classList.remove("hidden");
        $("btn-login-cancel").classList.remove("hidden");
        $("oauth-code-input").focus();
      } else {
        showToast(session.error || "Impossibile avviare il login OAuth.", true);
      }
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-login-cancel").addEventListener("click", async () => {
    try {
      await apiFetch("auth/login/cancel", { method: "POST" });
      $("oauth-flow").classList.add("hidden");
      $("btn-login-cancel").classList.add("hidden");
      $("oauth-code-input").value = "";
      showToast("Login annullato.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("oauth-code-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const code = $("oauth-code-input").value.trim();
    if (!code) return;
    try {
      const status = await apiFetch("auth/login/submit", {
        method: "POST",
        body: JSON.stringify({ code }),
      });
      $("oauth-flow").classList.add("hidden");
      $("btn-login-cancel").classList.add("hidden");
      $("oauth-code-input").value = "";
      if (status.authenticated) {
        showToast("Login completato e pool avviato.");
      } else {
        showToast(status.detail || "Login non riuscito.", true);
      }
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-auth-logout").addEventListener("click", async () => {
    try {
      await apiFetch("auth/logout", { method: "POST" });
      showToast("Logout eseguito.");
      await refreshStatus();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-show-key").addEventListener("click", async () => {
    if (shownPairingValue) {
      shownPairingValue = null;
      $("btn-show-key").textContent = "Mostra API Key";
      await refreshStatus();
      return;
    }
    try {
      const data = await apiFetch("api-key");
      shownPairingValue = data.api_key;
      $("pair-api-key").textContent = shownPairingValue;
      $("btn-show-key").textContent = "Nascondi API Key";
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-copy-key").addEventListener("click", async () => {
    try {
      const value = shownPairingValue || (await apiFetch("api-key")).api_key;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(value);
        showToast("API Key copiata negli appunti.");
      } else {
        shownPairingValue = value;
        $("pair-api-key").textContent = value;
        showToast("Clipboard non disponibile: chiave visualizzata.");
      }
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("test-chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const btn = $("btn-send-chat");
    const responseBox = $("chat-response");
    const latencyBadge = $("chat-latency");
    const warmBadge = $("chat-warm-badge");
    btn.disabled = true;
    responseBox.classList.remove("hidden");
    responseBox.textContent = "Invio in corso...";
    latencyBadge.classList.add("hidden");
    warmBadge.classList.add("hidden");
    try {
      const data = await apiFetch("test-chat", {
        method: "POST",
        body: JSON.stringify({
          model: $("model-select").value || null,
          message: $("chat-input").value,
        }),
      });
      responseBox.textContent = data.response || "(risposta vuota)";
      setBadge(latencyBadge, `${data.latency_ms} ms`, "");
      setBadge(warmBadge, data.warm_hit ? "Warm Hit" : "On-Demand", data.warm_hit ? "ok" : "warn");
      latencyBadge.classList.remove("hidden");
      warmBadge.classList.remove("hidden");
      await refreshStatus();
    } catch (err) {
      responseBox.textContent = err.message;
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-check-update").addEventListener("click", async () => {
    const btn = $("btn-check-update");
    btn.disabled = true;
    try {
      const status = await apiFetch("update/check");
      renderUpdateState(status);
      showToast(status.update_available ? `Aggiornamento disponibile: ${status.latest_version}` : "Versione aggiornata.");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-apply-update").addEventListener("click", async () => {
    const btn = $("btn-apply-update");
    btn.disabled = true;
    $("upd-detail").textContent = "Aggiornamento in corso (drain + backup + rollback automatico)...";
    try {
      const result = await apiFetch("update/apply", { method: "POST" });
      if (result.success) {
        showToast(`Aggiornato a ${result.new_version}.`);
      } else {
        showToast(
          result.rolled_back
            ? `Update fallito, rollback eseguito: ${result.error}`
            : `Update fallito: ${result.error}`,
          true
        );
      }
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  loadAll();
})();

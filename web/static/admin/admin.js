function getAdminBasePrefix() {
  if (typeof window === "undefined" || !window.location) return "";
  const path = window.location.pathname || "/";
  const idx = path.lastIndexOf("/admin");
  if (idx <= 0) return "";
  return path.slice(0, idx);
}

const ADMIN_BASE_PREFIX = getAdminBasePrefix();
let _isOffline = false;
let _overviewData = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showAdminToast(message, type = "ok") {
  const container = document.getElementById("admin-toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `admin-toast ${type === "err" ? "admin-toast-err" : "admin-toast-ok"}`;
  el.textContent = String(message || "");
  container.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

function setOfflineState(offline) {
  _isOffline = Boolean(offline);
  const banner = document.getElementById("admin-offline-banner");
  const badge = document.getElementById("admin-conn-badge");
  if (banner) banner.style.display = _isOffline ? "flex" : "none";
  if (badge) {
    badge.textContent = _isOffline ? "Нет связи" : "Связь OK";
    badge.className = `admin-pill ${_isOffline ? "admin-pill-err" : "admin-pill-ok"}`;
  }
  document.querySelectorAll("#admin-app-view button, #admin-app-view input").forEach((el) => {
    if (el.id === "btn-admin-refresh" || el.id === "btn-admin-logout" || el.classList.contains("admin-tab")) return;
    el.disabled = _isOffline;
  });
}

async function adminFetch(endpoint, opts = {}) {
  const url = `${ADMIN_BASE_PREFIX}/api/v1/admin${endpoint}`;
  const headers = { ...(opts.headers || {}) };
  if (opts.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(url, {
      ...opts,
      headers,
      credentials: "same-origin",
    });
  } catch (err) {
    setOfflineState(true);
    throw new Error("Нет связи с сервером");
  }
  setOfflineState(false);

  if (res.status === 401 || res.status === 403) {
    if (!endpoint.startsWith("/auth/")) {
      showLoginView();
    }
  }

  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `HTTP ${res.status}`;
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

function showLoginView() {
  const loginView = document.getElementById("admin-login-view");
  const appView = document.getElementById("admin-app-view");
  if (loginView) loginView.style.display = "flex";
  if (appView) appView.style.display = "none";
}

function showAppView() {
  const loginView = document.getElementById("admin-login-view");
  const appView = document.getElementById("admin-app-view");
  if (loginView) loginView.style.display = "none";
  if (appView) appView.style.display = "block";
}

function askConfirm(title, text) {
  return new Promise((resolve) => {
    const modal = document.getElementById("admin-confirm-modal");
    const tEl = document.getElementById("admin-confirm-title");
    const pEl = document.getElementById("admin-confirm-text");
    const btnOk = document.getElementById("btn-confirm-ok");
    const btnCancel = document.getElementById("btn-confirm-cancel");
    if (!modal || !btnOk || !btnCancel) {
      resolve(true);
      return;
    }
    if (tEl) tEl.textContent = title;
    if (pEl) pEl.textContent = text;
    modal.style.display = "flex";

    const cleanup = (val) => {
      modal.style.display = "none";
      btnOk.removeEventListener("click", onOk);
      btnCancel.removeEventListener("click", onCancel);
      resolve(val);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);
    btnOk.addEventListener("click", onOk);
    btnCancel.addEventListener("click", onCancel);
  });
}

function fmtMsk(iso) {
  if (!iso) return "-";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString("ru-RU", {
      timeZone: "Europe/Moscow",
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch (e) {
    return String(iso);
  }
}

function renderModules(modules) {
  const grid = document.getElementById("admin-modules-grid");
  const cnt = document.getElementById("tab-cnt-modules");
  if (cnt) cnt.textContent = String((modules || []).length);
  if (!grid) return;

  grid.innerHTML = (modules || []).map((m) => {
    const ivCtrl = m.interval_configurable
      ? `<div class="module-iv-wrap">
           <input type="number" min="1" max="1440" value="${Number(m.interval_minutes || 5)}" class="admin-input module-iv-input" data-mod-iv="${esc(m.key)}">
           <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm btn-mod-iv" data-mod="${esc(m.key)}">Ок</button>
         </div>`
      : `<span style="font-size:11px;color:var(--muted);">Авто-интервал</span>`;

    return `
      <div class="admin-card">
        <div class="admin-card-head">
          <div>
            <h3 class="admin-card-title">${esc(m.name)}</h3>
            <p class="admin-card-sub">${esc(m.description)}</p>
          </div>
          <label class="admin-switch" title="Админ-рубильник модуля">
            <input type="checkbox" class="cb-mod-toggle" data-mod="${esc(m.key)}" ${m.admin_enabled ? "checked" : ""}>
            <span class="admin-switch-slider"></span>
          </label>
        </div>
        <div><span class="state-badge state-${esc(m.state)}">${esc(m.state)}</span></div>
        <div class="module-meta">
          <div>Последний: <b>${esc(fmtMsk(m.last_run_at))}</b></div>
          <div>Следующий: <b>${esc(fmtMsk(m.next_run_at))}</b></div>
          <div>Длит.: <b>${m.last_duration_ms != null ? `${m.last_duration_ms} мс` : "-"}</b></div>
          <div>24ч: <b>${m.runs_24h || 0} / ${m.errors_24h || 0}</b></div>
        </div>
        ${m.last_error ? `<div class="admin-alert-error">${esc(m.last_error)}</div>` : ""}
        <div class="module-controls">
          ${ivCtrl}
          <button type="button" class="admin-btn admin-btn-primary admin-btn-sm btn-mod-run" data-mod="${esc(m.key)}">Запустить</button>
        </div>
      </div>
    `;
  }).join("");

  grid.querySelectorAll(".cb-mod-toggle").forEach((cb) => {
    cb.addEventListener("change", async () => {
      const key = cb.getAttribute("data-mod");
      try {
        await adminFetch(`/modules/${encodeURIComponent(key)}/toggle`, {
          method: "POST",
          body: JSON.stringify({ enabled: cb.checked }),
        });
        showAdminToast(`Модуль ${key}: ${cb.checked ? "включен" : "отключен"}`);
        await loadOverview();
      } catch (err) {
        cb.checked = !cb.checked;
        showAdminToast(err.message, "err");
      }
    });
  });

  grid.querySelectorAll(".btn-mod-run").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-mod");
      try {
        await adminFetch(`/modules/${encodeURIComponent(key)}/run`, { method: "POST" });
        showAdminToast(`Запуск модуля ${key} поставлен в очередь`);
        await loadOverview();
      } catch (err) {
        showAdminToast(err.message, "err");
      }
    });
  });

  grid.querySelectorAll(".btn-mod-iv").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-mod");
      const inp = grid.querySelector(`.module-iv-input[data-mod-iv="${key}"]`);
      const iv = parseInt(inp?.value || "5", 10);
      try {
        await adminFetch(`/modules/${encodeURIComponent(key)}/interval`, {
          method: "PATCH",
          body: JSON.stringify({ intervalMinutes: iv }),
        });
        showAdminToast(`Интервал ${key} обновлен: ${iv} мин.`);
        await loadOverview();
      } catch (err) {
        showAdminToast(err.message, "err");
      }
    });
  });
}

function renderGuards(guards) {
  const grid = document.getElementById("admin-guards-grid");
  const cnt = document.getElementById("tab-cnt-guards");
  const tripped = (guards || []).filter((g) => g.status !== "ok").length;
  if (cnt) cnt.textContent = String(tripped);
  if (!grid) return;

  grid.innerHTML = (guards || []).map((g) => `
    <div class="admin-card">
      <div class="admin-card-head">
        <div>
          <h3 class="admin-card-title">${esc(g.title)}</h3>
          <p class="admin-card-sub">${esc(g.reason)}</p>
        </div>
        <span class="state-badge state-${esc(g.status)}">${esc(g.status)}</span>
      </div>
      <div class="module-controls">
        <span style="font-size:11px;color:var(--muted);">${esc(g.key)}</span>
        <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm btn-guard-reset" data-guard="${esc(g.key)}" ${g.can_reset ? "" : "disabled"}>Сбросить</button>
      </div>
    </div>
  `).join("");

  grid.querySelectorAll(".btn-guard-reset").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-guard");
      const ok = await askConfirm("Сброс предохранителя", `Сбросить предохранитель "${key}"?`);
      if (!ok) return;
      try {
        const res = await adminFetch(`/guards/${encodeURIComponent(key)}/reset`, { method: "POST" });
        renderGuards(res.guards || []);
        showAdminToast(`Предохранитель ${key} сброшен`);
      } catch (err) {
        showAdminToast(err.message, "err");
      }
    });
  });
}

function renderStatusGuard(data) {
  if (!data) return;
  const enEl = document.getElementById("cfg-status_guard_enabled");
  const txtEl = document.getElementById("cfg-status_guard_text");
  const ivEl = document.getElementById("cfg-status_guard_interval_minutes");
  const obsEl = document.getElementById("status-guard-last-observed");
  const enfEl = document.getElementById("status-guard-last-enforced");
  const cntEl = document.getElementById("status-guard-char-count");

  if (enEl) enEl.checked = Boolean(data.enabled);
  if (txtEl && document.activeElement !== txtEl) txtEl.value = String(data.text || "");
  if (ivEl && document.activeElement !== ivEl) ivEl.value = String(data.intervalMinutes || 10);
  if (obsEl) obsEl.textContent = data.lastObserved ? String(data.lastObserved) : "-";
  if (enfEl) enfEl.textContent = fmtMsk(data.lastEnforcedAt);
  if (cntEl && txtEl) cntEl.textContent = `${txtEl.value.length} / ${data.maxLength || 55}`;
}

async function loadAuditLogs() {
  try {
    const res = await adminFetch("/audit?limit=50");
    const tbody = document.getElementById("admin-audit-tbody");
    if (!tbody) return;
    tbody.innerHTML = (res.logs || []).map((row) => {
      const details = row.after ? JSON.stringify(row.after) : (row.before ? JSON.stringify(row.before) : "-");
      return `
        <tr>
          <td>${esc(fmtMsk(row.created_at))}</td>
          <td>${esc(row.actor)}</td>
          <td><b>${esc(row.action)}</b></td>
          <td>${esc(row.target || "-")}</td>
          <td style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(details)}">${esc(details)}</td>
        </tr>
      `;
    }).join("");
  } catch (err) {
    showAdminToast(err.message, "err");
  }
}

async function loadOverview() {
  const data = await adminFetch("/overview");
  _overviewData = data;
  const verEl = document.getElementById("admin-version-badge");
  if (verEl && data.app_version) {
    verEl.textContent = `v${data.app_version.version || "3.0.0"}`;
  }
  const msBtn = document.getElementById("btn-master-switch");
  const msLbl = document.getElementById("master-switch-label");
  if (msBtn && msLbl) {
    msLbl.textContent = data.is_paused ? "Возобновить все" : "Остановить все";
    msBtn.className = `admin-btn ${data.is_paused ? "admin-btn-primary" : "admin-btn-danger"}`;
  }
  renderModules(data.modules || []);
  renderGuards(data.guards || []);
  renderStatusGuard(data.status_guard || {});
}

function initAdminUi() {
  document.querySelectorAll(".admin-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.getAttribute("data-tab");
      document.querySelectorAll(".admin-tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".admin-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${target}`));
      if (target === "audit") loadAuditLogs();
    });
  });

  const loginForm = document.getElementById("admin-login-form");
  loginForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const tokenInput = document.getElementById("admin-login-token");
    const errBox = document.getElementById("admin-login-error");
    if (errBox) errBox.style.display = "none";
    try {
      await adminFetch("/auth/login", {
        method: "POST",
        body: JSON.stringify({ token: tokenInput?.value || "" }),
      });
      if (tokenInput) tokenInput.value = "";
      showAppView();
      await loadOverview();
    } catch (err) {
      if (errBox) {
        errBox.textContent = err.message || "Ошибка входа";
        errBox.style.display = "block";
      }
    }
  });

  document.getElementById("btn-admin-logout")?.addEventListener("click", async () => {
    try {
      await adminFetch("/auth/logout", { method: "POST" });
    } catch (e) {}
    showLoginView();
  });

  document.getElementById("btn-admin-refresh")?.addEventListener("click", async () => {
    try {
      await loadOverview();
      showAdminToast("Данные обновлены");
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  document.getElementById("btn-master-switch")?.addEventListener("click", async () => {
    const currentlyPaused = Boolean(_overviewData && _overviewData.is_paused);
    const nextPaused = !currentlyPaused;
    const ok = await askConfirm(
      nextPaused ? "Остановить все модули?" : "Возобновить работу бота?",
      nextPaused
        ? "Глобальная пауза остановит все фоновые воркеры."
        : "Система снимет глобальную паузу и пробудит активные воркеры.",
    );
    if (!ok) return;
    try {
      await adminFetch("/master-switch", {
        method: "POST",
        body: JSON.stringify({ paused: nextPaused }),
      });
      await loadOverview();
      showAdminToast(nextPaused ? "Бот поставлен на паузу" : "Работа возобновлена");
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  const sgInput = document.getElementById("cfg-status_guard_text");
  sgInput?.addEventListener("input", () => {
    const cnt = document.getElementById("status-guard-char-count");
    if (cnt) cnt.textContent = `${sgInput.value.length} / 55`;
  });

  const saveSg = async () => {
    const enabled = Boolean(document.getElementById("cfg-status_guard_enabled")?.checked);
    const text = (document.getElementById("cfg-status_guard_text")?.value || "").trim();
    const intervalMinutes = parseInt(document.getElementById("cfg-status_guard_interval_minutes")?.value || "10", 10) || 10;
    const res = await adminFetch("/status-guard", {
      method: "PATCH",
      body: JSON.stringify({ enabled, text, intervalMinutes }),
    });
    renderStatusGuard(res);
    return res;
  };

  document.getElementById("btn-save-status-guard")?.addEventListener("click", async () => {
    try {
      await saveSg();
      showAdminToast("Настройки мысли сохранены");
      await loadOverview();
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  document.getElementById("cfg-status_guard_enabled")?.addEventListener("change", async () => {
    try {
      await saveSg();
      showAdminToast("Статус контроля мысли обновлен");
      await loadOverview();
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  document.getElementById("btn-sync-status-guard")?.addEventListener("click", async () => {
    try {
      const res = await adminFetch("/status-guard/sync", { method: "POST" });
      renderStatusGuard(res);
      showAdminToast("Мысль считана из игры");
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  document.getElementById("btn-apply-status-guard")?.addEventListener("click", async () => {
    try {
      const text = (document.getElementById("cfg-status_guard_text")?.value || "").trim();
      const res = await adminFetch("/status-guard/apply", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      renderStatusGuard(res);
      showAdminToast("Мысль применена в игре");
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  (async () => {
    try {
      await adminFetch("/auth/me");
      showAppView();
      await loadOverview();
    } catch (e) {
      showLoginView();
    }
  })();
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAdminUi);
  } else {
    initAdminUi();
  }
}

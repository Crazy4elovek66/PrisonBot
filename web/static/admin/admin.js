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
let _statsRange = "24h";
let _lastStatsData = null;
const _adminRenderSigs = {};

function _hasRenderChanged(key, payload) {
  try {
    const sig = JSON.stringify(payload);
    if (_adminRenderSigs[key] === sig) return false;
    _adminRenderSigs[key] = sig;
    return true;
  } catch (e) {
    return true;
  }
}

let _logEventSource = null;
let _logEntries = [];
let _pendingLogAppend = [];
let _logAppendRafId = null;
let _logRenderToken = 0;
let _logSearchTimer = null;
let _activeAdminTab = "modules";
let _autoRefreshTimerId = null;
let _autoRefreshInFlight = false;
const ADMIN_AUTOREFRESH_MS = 12000;
const ADMIN_AUTOREFRESH_STORAGE_KEY = "prisonbot_admin_autorefresh_enabled";
let _autoRefreshEnabled = (() => {
  try {
    const saved = window.localStorage?.getItem(ADMIN_AUTOREFRESH_STORAGE_KEY);
    return saved === null ? true : saved === "1";
  } catch (e) {
    return true;
  }
})();

function isAdminUserEditing() {
  if (typeof document === "undefined") return false;
  const active = document.activeElement;
  if (active && ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName)) {
    return true;
  }
  const modals = document.querySelectorAll(".admin-modal-backdrop");
  for (const m of modals) {
    if (m && m.style && m.style.display && m.style.display !== "none") {
      return true;
    }
  }
  return false;
}

function updateAdminAutoRefreshUi(updatedDate = null) {
  const toggleBtn = document.getElementById("btn-admin-autorefresh-toggle");
  if (toggleBtn) {
    toggleBtn.textContent = _autoRefreshEnabled ? "Автообновление: ВКЛ" : "Автообновление: ВЫКЛ";
    toggleBtn.classList.toggle("admin-btn-primary", _autoRefreshEnabled);
    toggleBtn.classList.toggle("admin-btn-secondary", !_autoRefreshEnabled);
  }
  const timeEl = document.getElementById("admin-autorefresh-time");
  if (timeEl && updatedDate instanceof Date) {
    const hh = String(updatedDate.getHours()).padStart(2, "0");
    const mm = String(updatedDate.getMinutes()).padStart(2, "0");
    const ss = String(updatedDate.getSeconds()).padStart(2, "0");
    timeEl.textContent = `Обновлено: ${hh}:${mm}:${ss}`;
  }
}

async function refreshActiveAdminTab({ silent = true } = {}) {
  if (_autoRefreshInFlight) return;
  const appView = document.getElementById("admin-app-view");
  if (appView && appView.style.display === "none") return;
  if (silent) {
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
    if (isAdminUserEditing()) return;
  }
  _autoRefreshInFlight = true;
  try {
    await loadOverview();
    const tasks = [];
    if (_activeAdminTab === "modules") {
      tasks.push(loadAdminEvents(), loadAdminCatalogStatus());
    } else if (_activeAdminTab === "stats") {
      tasks.push(loadAdminStats());
    } else if (_activeAdminTab === "users") {
      tasks.push(loadAdminAccounts({ silent: true }));
    } else if (_activeAdminTab === "status-guard") {
      tasks.push(loadStatusGuardSummary());
    } else if (_activeAdminTab === "system") {
      tasks.push(loadAdminTelemetry());
    } else if (_activeAdminTab === "audit") {
      tasks.push(_activeAuditSubtab === "users" ? loadUserActionsAudit() : loadAuditLogs());
    } else if (_activeAdminTab === "billing" && typeof window.refreshAdminBillingTab === "function") {
      tasks.push(window.refreshAdminBillingTab());
    }
    if (tasks.length) {
      await Promise.allSettled(tasks);
    }
    updateAdminAutoRefreshUi(new Date());
  } finally {
    _autoRefreshInFlight = false;
  }
}

function stopAdminAutoRefresh() {
  if (_autoRefreshTimerId) {
    clearInterval(_autoRefreshTimerId);
    _autoRefreshTimerId = null;
  }
}

function startAdminAutoRefresh() {
  stopAdminAutoRefresh();
  updateAdminAutoRefreshUi();
  if (!_autoRefreshEnabled) return;
  _autoRefreshTimerId = setInterval(() => {
    refreshActiveAdminTab({ silent: true }).catch(() => {});
  }, ADMIN_AUTOREFRESH_MS);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function esc(str) {
  return escapeHtml(str);
}

function showAdminToast(message, type = "ok") {
  const container = document.getElementById("admin-toast-container");
  if (!container) return;
  const el = document.createElement("div");
  const isErr = type === "err" || type === "error";
  const isWarn = type === "warning" || type === "warn";
  el.className = `admin-toast ${isErr ? "admin-toast-err" : "admin-toast-ok"}`;
  if (isWarn) {
    el.style.borderColor = "#d97706";
    el.style.color = "#fef3c7";
  }
  el.textContent = String(message || "");
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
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
  stopAdminAutoRefresh();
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
  loadAdminAppearance().catch(() => {});
  loadAdminFeatureFlags().catch(() => {});
  startAdminAutoRefresh();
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
  if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("modules", modules || [])) return;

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
          <div title="За 24ч: успешно ${Number(m.ok_24h ?? Math.max(0, (m.runs_24h || 0) - (m.errors_24h || 0)))}, ошибок ${Number(m.errors_24h || 0)}">24ч: <b class="mod-ok-cnt">${Number(m.ok_24h ?? Math.max(0, (m.runs_24h || 0) - (m.errors_24h || 0)))}</b> / <b class="${Number(m.errors_24h || 0) > 0 ? "mod-err-cnt" : "mod-muted-cnt"}">${Number(m.errors_24h || 0)}</b></div>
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
  if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("guards", guards || [])) return;

  grid.innerHTML = (guards || []).map((g) => {
    const blItems = Array.isArray(g.details?.blocked_items) ? g.details.blocked_items : [];
    const blHtml = blItems.length > 0
      ? `<div class="admin-bl-list" style="margin-top:6px;font-size:12px;color:var(--muted);">${blItems.map((it) => {
          const modeLabel = it.mode_label || it.mode || "";
          const modeTxt = modeLabel ? ` (${esc(modeLabel)})` : "";
          return `<div>Акк #${it.account_id}: <b>${esc(it.boss_name)}</b>${modeTxt} - ${esc(it.reason)}</div>`;
        }).join("")}</div>`
      : "";
    return `
      <div class="admin-card">
        <div class="admin-card-head">
          <div>
            <h3 class="admin-card-title">${esc(g.title)}</h3>
            <p class="admin-card-sub">${esc(g.reason)}</p>
          </div>
          <span class="state-badge state-${esc(g.status)}">${esc(g.status)}</span>
        </div>
        ${blHtml}
        <div class="module-controls">
          <span style="font-size:11px;color:var(--muted);">${esc(g.key)}</span>
          <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm btn-guard-reset" data-guard="${esc(g.key)}" ${g.can_reset ? "" : "disabled"}>Сбросить</button>
        </div>
      </div>
    `;
  }).join("");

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
  if (ivEl && document.activeElement !== ivEl) ivEl.value = String(data.intervalMinutes || 3);
  const observedVal = data.lastObserved !== undefined && data.lastObserved !== null
    ? data.lastObserved
    : (data.last_observed || "");
  if (obsEl) obsEl.textContent = observedVal ? String(observedVal) : "-";
  if (enfEl) enfEl.textContent = fmtMsk(data.lastEnforcedAt);
  if (cntEl && txtEl) cntEl.textContent = `${txtEl.value.length} / ${data.maxLength || 55}`;

  const sumPill = document.getElementById("status-guard-summary-pill");
  if (sumPill && data.total_accounts !== undefined) {
    const cust = Number(data.customized_accounts || 0);
    const tot = Number(data.total_accounts || 0);
    const en = Number(data.enabled_accounts || 0);
    const app = Number(data.applied_accounts || 0);
    sumPill.textContent = `Пользователей с измененными мыслями: ${cust} из ${tot} (вкл: ${en}, применено: ${app})`;
  }

  if (Array.isArray(data.users)) {
    renderStatusGuardUsersTable(data.users, data.authorized_accounts);
  }
}

function renderStatusGuardUsersTable(users, authCount) {
  const countEl = document.getElementById("sg-users-auth-count");
  const tbody = document.getElementById("sg-users-tbody");
  const list = Array.isArray(users) ? users : [];
  if (countEl) {
    const n = authCount !== undefined && authCount !== null ? Number(authCount) : list.length;
    countEl.textContent = `Авторизовано: ${n}`;
  }
  if (!tbody) return;
  if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("sg_users", { users: list, authCount })) return;
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="admin-sg-empty">Нет авторизованных пользователей</td></tr>';
    return;
  }

  const modeLabels = {
    admin: "Админ",
    signature: "Подпись",
    full: "Полная фраза",
    disabled: "Отключено",
  };

  tbody.innerHTML = list.map((u) => {
    const nameHtml = escapeHtml(String(u.display_name || `#${u.account_id || "?"}`));
    const subParts = [];
    if (u.game_user_id) subParts.push(`ID: ${escapeHtml(String(u.game_user_id))}`);
    if (u.owner_tg_id) subParts.push(`TG: ${escapeHtml(String(u.owner_tg_id))}`);
    const subLine = subParts.length ? `<div class="admin-sg-user-sub">${subParts.join(" | ")}</div>` : "";
    const admBadge = u.is_admin ? ' <span class="admin-sg-mode-badge is-admin">Админ</span>' : "";

    const guardOff = u.guard_enabled === false || u.mode === "disabled";
    const isExempt = Boolean(u.exempt || u.is_admin);
    const modeKey = guardOff ? "disabled" : String(u.mode || "full");
    const modeLabel = escapeHtml(modeLabels[modeKey] || modeKey);
    const pausedTag = u.is_paused ? ' <span class="admin-sg-paused-tag">Пауза</span>' : "";

    const hasCur = u.current_thought !== null && u.current_thought !== undefined && String(u.current_thought) !== "";
    const curHtml = hasCur
      ? `<span class="admin-sg-thought-text">${escapeHtml(String(u.current_thought))}</span>`
      : '<span class="admin-sg-muted">Ожидает проверки</span>';

    const targetText = u.target_thought ? escapeHtml(String(u.target_thought)) : "-";
    let syncBadge = '<span class="admin-sg-sync-badge is-pending">Ожидает</span>';
    if (isExempt) {
      syncBadge = '<span class="admin-sg-sync-badge is-exempt">Исключен (Админ)</span>';
    } else if (guardOff) {
      syncBadge = '<span class="admin-sg-sync-badge is-disabled">Отключено</span>';
    } else if (hasCur) {
      syncBadge = u.is_synced
        ? '<span class="admin-sg-sync-badge is-synced">Совпадает</span>'
        : '<span class="admin-sg-sync-badge is-diff">Отличается</span>';
    }

    const checkedStr = u.last_checked_at ? escapeHtml(fmtMsk(u.last_checked_at)) : "-";
    const appliedStr = u.last_applied_at
      ? `<div class="admin-sg-user-sub" title="Последнее применение">Прим.: ${escapeHtml(fmtMsk(u.last_applied_at))}</div>`
      : "";

    return `
      <tr>
        <td><div class="admin-sg-user-name">${nameHtml}${admBadge}</div>${subLine}</td>
        <td><span class="admin-sg-mode-badge is-${escapeHtml(modeKey)}">${modeLabel}</span>${pausedTag}</td>
        <td>${curHtml}</td>
        <td><div class="admin-sg-thought-text">${targetText}</div><div style="margin-top:4px;">${syncBadge}</div></td>
        <td><div>${checkedStr}</div>${appliedStr}</td>
      </tr>
    `;
  }).join("");
}

async function loadStatusGuardSummary() {
  try {
    const data = await adminFetch("/status-guard");
    renderStatusGuard(data);
  } catch (err) {
    console.warn("loadStatusGuardSummary error:", err);
  }
}

let _activeAuditSubtab = "admin";

async function loadUserActionsAudit() {
  const listEl = document.getElementById("admin-user-actions-list");
  const userSel = document.getElementById("audit-user-filter");
  const catSel = document.getElementById("audit-cat-filter");
  if (!listEl) return;

  const accId = userSel ? String(userSel.value || "").trim() : "";
  const cat = catSel ? String(catSel.value || "all").trim() : "all";
  const qs = new URLSearchParams();
  qs.set("limit", "100");
  if (accId) qs.set("account_id", accId);
  if (cat && cat !== "all") qs.set("category", cat);

  try {
    const res = await adminFetch(`/audit/user-actions?${qs.toString()}`);
    if (userSel && Array.isArray(res.accounts)) {
      const prev = userSel.value;
      userSel.innerHTML = `<option value="">Все пользователи</option>` + res.accounts
        .map((a) => `<option value="${a.id}">${esc(a.label)}</option>`)
        .join("");
      userSel.value = prev;
    }
    const items = Array.isArray(res.items) ? res.items : [];
    if (items.length === 0) {
      listEl.innerHTML = `<div class="admin-feed-empty">Событий по выбранному фильтру нет</div>`;
      return;
    }
    listEl.innerHTML = items.map((it) => `
      <div class="admin-feed-line">
        <span class="admin-feed-cat">[${esc(it.category)}]</span>
        <span class="admin-feed-text">${esc(it.formatted_line)}</span>
      </div>
    `).join("");
  } catch (err) {
    showAdminToast(err.message, "err");
  }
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
  const usersCntEl = document.getElementById("tab-cnt-users");
  if (usersCntEl && data.accounts_total !== undefined && data.accounts_total !== null) {
    usersCntEl.textContent = String(data.accounts_total);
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
  if (_activeAdminTab === "modules") {
    loadAdminEvents().catch(() => {});
    loadAdminCatalogStatus().catch(() => {});
  }
  updateAdminAutoRefreshUi(new Date());

  const ovKpis = document.getElementById("admin-overview-kpis");
  if (ovKpis) {
    const gc = data.global_candidates || {};
    const totCand = Number(gc.total_candidates || 0);
    const enrCand = Number(gc.enriched_candidates || 0);
    const add24 = Number(gc.added_24h || 0);
    const withAuth = Number(gc.with_authority || 0);
    const accTot = Number(data.accounts_total || 0);
    const accAct = Number(data.active_accounts || 0);
    const accPaused = Number(data.paused_accounts || 0);
    const accPend = Number(data.pending_auth_accounts || 0);
    const slots = data.slots || {};
    const slotsUsed = Number(slots.active_user_slots || 0);
    const slotsMax = Number(slots.max_active_slots || 0);
    const accWait = Number(data.waitlisted_accounts ?? slots.waitlist_count ?? 0);
    ovKpis.innerHTML = `
      <div class="admin-kpi-card">
        <div class="admin-kpi-label">База игроков (общая)</div>
        <div class="admin-kpi-val">${totCand.toLocaleString("ru-RU")}</div>
        <div class="admin-kpi-sub">Обогащено: ${enrCand.toLocaleString("ru-RU")} | С авторитетом: ${withAuth.toLocaleString("ru-RU")} | +${add24.toLocaleString("ru-RU")} за 24ч</div>
      </div>
      <div class="admin-kpi-card">
        <div class="admin-kpi-label">Аккаунты платформы</div>
        <div class="admin-kpi-val">${accAct} / ${accTot}</div>
        <div class="admin-kpi-sub">Слоты: ${slotsUsed}/${slotsMax} | На паузе: ${accPaused} | Ждут входа: ${accPend} | Очередь: ${accWait}</div>
      </div>
    `;
  }
}

function renderAdminAppearanceState(appCfg) {
  const isWinter = Boolean(appCfg && appCfg.season === "winter");
  const cb = document.getElementById("cfg-winter-season");
  const badge = document.getElementById("admin-appearance-badge");
  if (cb) cb.checked = isWinter;
  if (badge) {
    badge.textContent = isWinter ? "Включена (Морозная зима)" : "Выключена (Бетон и Медь)";
    badge.classList.toggle("is-winter", isWinter);
  }
}

async function loadAdminAppearance() {
  const appCfg = await adminFetch("/appearance");
  renderAdminAppearanceState(appCfg);
  return appCfg;
}

const _FF_STAGE_LABELS = {
  off: "Выкл",
  beta: "Бета",
  public: "Всем",
};

function renderAdminFeatureFlags(data) {
  const testersEl = document.getElementById("admin-beta-testers-list");
  const flagsEl = document.getElementById("admin-feature-flags-list");
  const testers = Array.isArray(data?.beta_testers) ? data.beta_testers : [];
  const flags = Array.isArray(data?.flags) ? data.flags : [];

  if (testersEl) {
    testersEl.innerHTML = testers.length
      ? testers
          .map(
            (t) =>
              `<span class="admin-beta-chip"><span>${escapeHtml(t)}</span><button type="button" class="admin-beta-chip-remove" data-remove-tester="${escapeHtml(t)}" title="Удалить тестера">x</button></span>`
          )
          .join("")
      : '<span class="admin-muted">Список бета-тестеров пуст</span>';

    testersEl.querySelectorAll("[data-remove-tester]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const target = btn.getAttribute("data-remove-tester");
        if (!target) return;
        try {
          const updated = await adminFetch("/beta-testers", {
            method: "POST",
            body: JSON.stringify({ remove: target }),
          });
          renderAdminFeatureFlags(updated);
          showAdminToast(`Тестер ${target} удален`);
        } catch (err) {
          showAdminToast(err.message || "Ошибка обновления тестеров", "err");
        }
      });
    });
  }

  if (flagsEl) {
    flagsEl.innerHTML = flags.length
      ? flags
          .map((f) => {
            const eff = String(f.effective_stage || "off");
            const isOverridden = Boolean(f.override_stage);
            const resetBtn = isOverridden
              ? `<button type="button" class="admin-btn admin-btn-ghost admin-btn-sm" data-ff-reset="${escapeHtml(f.key)}">Сбросить</button>`
              : "";
            return `
              <div class="admin-ff-row">
                <div class="admin-ff-info">
                  <div class="admin-ff-title-row">
                    <span class="admin-ff-label">${escapeHtml(f.label || f.key)}</span>
                    <span class="admin-ff-key">${escapeHtml(f.key)}</span>
                    <span class="admin-pill">${escapeHtml(_FF_STAGE_LABELS[eff] || eff)}</span>
                  </div>
                  <div class="admin-ff-desc">${escapeHtml(f.description || "")}</div>
                </div>
                <div class="admin-ff-controls">
                  <div class="admin-ff-seg" role="group" aria-label="Стадия ${escapeHtml(f.key)}">
                    <button type="button" class="admin-ff-seg-btn ${eff === "off" ? "active" : ""}" data-ff-key="${escapeHtml(f.key)}" data-stage="off">Выкл</button>
                    <button type="button" class="admin-ff-seg-btn ${eff === "beta" ? "active" : ""}" data-ff-key="${escapeHtml(f.key)}" data-stage="beta">Бета</button>
                    <button type="button" class="admin-ff-seg-btn ${eff === "public" ? "active" : ""}" data-ff-key="${escapeHtml(f.key)}" data-stage="public">Всем</button>
                  </div>
                  ${resetBtn}
                </div>
              </div>
            `;
          })
          .join("")
      : '<div class="admin-muted">Нет зарегистрированных флагов</div>';

    flagsEl.querySelectorAll("[data-ff-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.getAttribute("data-ff-key");
        const stage = btn.getAttribute("data-stage");
        if (!key || !stage) return;
        try {
          const updated = await adminFetch(`/feature-flags/${encodeURIComponent(key)}`, {
            method: "POST",
            body: JSON.stringify({ stage }),
          });
          renderAdminFeatureFlags(updated);
          showAdminToast(`Флаг ${key}: ${_FF_STAGE_LABELS[stage] || stage}`);
        } catch (err) {
          showAdminToast(err.message || "Ошибка обновления флага", "err");
        }
      });
    });

    flagsEl.querySelectorAll("[data-ff-reset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.getAttribute("data-ff-reset");
        if (!key) return;
        try {
          const updated = await adminFetch(`/feature-flags/${encodeURIComponent(key)}`, {
            method: "POST",
            body: JSON.stringify({ stage: "reset" }),
          });
          renderAdminFeatureFlags(updated);
          showAdminToast(`Флаг ${key} сброшен к значению по умолчанию`);
        } catch (err) {
          showAdminToast(err.message || "Ошибка сброса флага", "err");
        }
      });
    });
  }
}

async function loadAdminFeatureFlags() {
  const data = await adminFetch("/feature-flags");
  renderAdminFeatureFlags(data);
  return data;
}

function initAdminUi() {
  document.querySelectorAll(".admin-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.getAttribute("data-tab");
      _activeAdminTab = target || "modules";
      document.querySelectorAll(".admin-tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".admin-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${target}`));

      if (target === "modules") {
        loadAdminEvents();
        loadAdminCatalogStatus();
        loadAdminAppearance().catch(() => {});
        loadAdminFeatureFlags().catch(() => {});
      }
      if (target === "audit") {
        if (_activeAuditSubtab === "users") loadUserActionsAudit();
        else loadAuditLogs();
      }
      if (target === "status-guard") loadStatusGuardSummary();
      if (target === "stats") loadAdminStats();
      if (target === "users") loadAdminAccounts();
      if (target === "billing" && typeof window.refreshAdminBillingTab === "function") {
        window.refreshAdminBillingTab();
      }
      if (target === "system") {
        loadAdminTelemetry();
      }
      if (target === "logs") {
        connectAdminLogStream();
      } else {
        disconnectAdminLogStream();
      }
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
    disconnectAdminLogStream();
    stopTelemetryTimer();
    try {
      await adminFetch("/auth/logout", { method: "POST" });
    } catch (e) {}
    showLoginView();
  });

  document.getElementById("cfg-winter-season")?.addEventListener("change", async (e) => {
    const cb = e.target;
    const nextSeason = cb.checked ? "winter" : "none";
    try {
      const updated = await adminFetch("/appearance", {
        method: "POST",
        body: JSON.stringify({ season: nextSeason }),
      });
      renderAdminAppearanceState(updated);
      showAdminToast(
        updated.season === "winter"
          ? "Морозная тема (Зима) включена для всех пользователей"
          : "Возвращена классическая тема (Бетон и Медь)"
      );
    } catch (err) {
      cb.checked = !cb.checked;
      renderAdminAppearanceState({ season: cb.checked ? "winter" : "none" });
      showAdminToast(err.message || "Ошибка переключения темы", "err");
    }
  });

  document.getElementById("btn-add-beta-tester")?.addEventListener("click", async () => {
    const inp = document.getElementById("admin-beta-tester-input");
    const val = String(inp?.value || "").trim();
    if (!val) return;
    try {
      const updated = await adminFetch("/beta-testers", {
        method: "POST",
        body: JSON.stringify({ add: val }),
      });
      if (inp) inp.value = "";
      renderAdminFeatureFlags(updated);
      showAdminToast(`Бета-тестер ${val} добавлен`);
    } catch (err) {
      showAdminToast(err.message || "Ошибка добавления тестера", "err");
    }
  });

  document.getElementById("btn-admin-refresh")?.addEventListener("click", async () => {
    try {
      await refreshActiveAdminTab({ silent: false });
      showAdminToast("Данные обновлены");
    } catch (err) {
      showAdminToast(err.message, "err");
    }
  });

  document.getElementById("btn-admin-autorefresh-toggle")?.addEventListener("click", () => {
    _autoRefreshEnabled = !_autoRefreshEnabled;
    try {
      window.localStorage?.setItem(ADMIN_AUTOREFRESH_STORAGE_KEY, _autoRefreshEnabled ? "1" : "0");
    } catch (e) {}
    startAdminAutoRefresh();
    showAdminToast(_autoRefreshEnabled ? "Автообновление включено" : "Автообновление выключено");
  });

  if (typeof document !== "undefined" && !document._adminVisibilityBound) {
    document._adminVisibilityBound = true;
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && _autoRefreshEnabled) {
        refreshActiveAdminTab({ silent: true }).catch(() => {});
      }
    });
  }

  document.getElementById("btn-admin-export-snapshot")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-admin-export-snapshot");
    const lbl = document.getElementById("export-snapshot-label");
    if (btn) btn.disabled = true;
    if (lbl) lbl.textContent = "Сбор слепка...";
    try {
      const resp = await fetch(`${ADMIN_BASE_PREFIX}/api/v1/admin/export/snapshot?log_limit=1000`, {
        method: "GET",
        credentials: "include",
      });
      if (!resp.ok) {
        let errTxt = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j && j.detail) errTxt = String(j.detail);
        } catch (e) {}
        throw new Error(errTxt);
      }
      const mdBlob = await resp.blob();
      const cd = resp.headers.get("Content-Disposition") || "";
      const fnMatch = cd.match(/filename="?([^";\n]+)"?/i);
      const filename = fnMatch ? fnMatch[1] : `obwakbot-snapshot-${new Date().toISOString().slice(0, 16).replace("T", "_").replace(":", "-")}.md`;
      const url = URL.createObjectURL(mdBlob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      showAdminToast(`Слепок сохранен: ${filename}`);
    } catch (err) {
      showAdminToast(`Ошибка экспорта слепка: ${err.message}`, "err");
    } finally {
      if (btn) btn.disabled = false;
      if (lbl) lbl.textContent = "Слепок (.md)";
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
    const intervalMinutes = parseInt(document.getElementById("cfg-status_guard_interval_minutes")?.value || "3", 10) || 3;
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
      await loadStatusGuardSummary();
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
      await loadStatusGuardSummary();
      if (res && res.verified === false) {
        showAdminToast(res.detail || `Мысль не подтверждена в игре: ${res.observed || "-"}`, "err");
      } else {
        showAdminToast("Мысль применена и подтверждена в игре");
      }
    } catch (err) {
      showAdminToast(err.message || "Не удалось применить мысль", "err");
      await loadStatusGuardSummary();
    }
  });

  document.querySelectorAll("[data-stats-range]").forEach((btn) => {
    btn.addEventListener("click", () => {
      _statsRange = btn.getAttribute("data-stats-range") || "24h";
      document.querySelectorAll("[data-stats-range]").forEach((b) => b.classList.toggle("active", b === btn));
      loadAdminStats();
    });
  });
  document.getElementById("btn-stats-refresh")?.addEventListener("click", loadAdminStats);
  document.getElementById("admin-resource-metric")?.addEventListener("change", () => {
    if (_lastStatsData) renderAdminStats(_lastStatsData);
  });
  document.getElementById("btn-telemetry-refresh")?.addEventListener("click", loadAdminTelemetry);

  const _applyProxyPoolCfg = async (chk, red) => {
    const st = await adminFetch("/proxy-pool/config", {
      method: "POST",
      body: JSON.stringify({ checker_enabled: Boolean(chk), redirect_enabled: Boolean(chk && red) }),
    });
    renderProxyPoolStatus(st);
  };

  document.getElementById("pp-checker-toggle")?.addEventListener("change", async (e) => {
    const chk = Boolean(e.target.checked);
    const redEl = document.getElementById("pp-redirect-toggle");
    const red = chk ? Boolean(redEl?.checked) : false;
    try {
      await _applyProxyPoolCfg(chk, red);
      showAdminToast(chk ? "Проверка ProxyPool включена" : "ProxyPool полностью остановлен");
    } catch (err) {
      showAdminToast(err.message || "Ошибка настройки ProxyPool", "err");
      loadProxyPoolStatus().catch(() => {});
    }
  });

  document.getElementById("pp-redirect-toggle")?.addEventListener("change", async (e) => {
    const chkEl = document.getElementById("pp-checker-toggle");
    const chk = Boolean(chkEl?.checked);
    const red = Boolean(e.target.checked);
    if (!chk && red) {
      e.target.checked = false;
      showAdminToast("Сначала включите сбор и проверку прокси", "err");
      return;
    }
    try {
      await _applyProxyPoolCfg(chk, red);
      showAdminToast(red ? "Редирект фонового трафика включен" : "Редирект фонового трафика выключен");
    } catch (err) {
      showAdminToast(err.message || "Ошибка переключения редиректа", "err");
      loadProxyPoolStatus().catch(() => {});
    }
  });

  document.getElementById("btn-pp-refresh")?.addEventListener("click", async () => {
    try {
      const st = await adminFetch("/proxy-pool/refresh", { method: "POST" });
      renderProxyPoolStatus(st);
      showAdminToast("Проверка ProxyPool завершена");
    } catch (err) {
      showAdminToast(err.message || "Ошибка проверки ProxyPool", "err");
    }
  });

  document.querySelectorAll(".btn-maint-act").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.getAttribute("data-maint");
      const title = btn.getAttribute("data-title") || "Подтверждение";
      const desc = btn.getAttribute("data-desc") || "Выполнить операцию?";
      const ok = await askConfirm(title, desc);
      if (!ok) return;
      btn.disabled = true;
      try {
        const res = await adminFetch(`/maintenance/${encodeURIComponent(act)}`, { method: "POST" });
        if (act === "prune-db" && res && res.compaction) {
          const c = res.compaction;
          const p = res.pruned || res.records_removed || {};
          const beforeMb = Number(c.size_before_mb ?? 0).toFixed(2);
          const afterMb = Number(c.size_after_mb ?? 0).toFixed(2);
          const freedMb = Number(c.freed_mb ?? 0).toFixed(2);
          const snapDel = Number(p.snapshots ?? 0);
          const rawClr = Number(p.snapshots_raw_cleared ?? 0);
          const logDel = Number(p.action_logs ?? 0);
          showAdminToast(
            `Очистка БД выполнена: ${beforeMb} -> ${afterMb} МБ (освобождено ${freedMb} МБ; снимки: -${snapDel}, json: ${rawClr}, логи: -${logDel})`
          );
        } else {
          showAdminToast(`Готово: ${act} (${JSON.stringify(res).slice(0, 80)})`);
        }
        await loadAdminTelemetry();
      } catch (err) {
        showAdminToast(err.message, "err");
      } finally {
        btn.disabled = false;
      }
    });
  });

  document.getElementById("admin-log-level")?.addEventListener("change", () => {
    const logsPane = document.getElementById("tab-logs");
    if (logsPane && logsPane.classList.contains("active")) {
      connectAdminLogStream();
    }
  });
  document.getElementById("admin-log-limit")?.addEventListener("change", () => {
    const logsPane = document.getElementById("tab-logs");
    if (logsPane && logsPane.classList.contains("active")) {
      connectAdminLogStream();
    }
  });
  document.querySelectorAll("[data-audit-subtab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sub = btn.getAttribute("data-audit-subtab") || "admin";
      _activeAuditSubtab = sub;
      document.querySelectorAll("[data-audit-subtab]").forEach((b) => b.classList.toggle("active", b === btn));
      const pAdmin = document.getElementById("audit-subpane-admin");
      const pUsers = document.getElementById("audit-subpane-users");
      if (pAdmin) pAdmin.style.display = sub === "admin" ? "block" : "none";
      if (pUsers) pUsers.style.display = sub === "users" ? "block" : "none";
      if (sub === "users") loadUserActionsAudit();
      else loadAuditLogs();
    });
  });
  document.getElementById("audit-user-filter")?.addEventListener("change", loadUserActionsAudit);
  document.getElementById("audit-cat-filter")?.addEventListener("change", loadUserActionsAudit);
  document.getElementById("btn-audit-user-refresh")?.addEventListener("click", loadUserActionsAudit);
  document.getElementById("admin-log-search")?.addEventListener("input", () => {
    if (_logSearchTimer) clearTimeout(_logSearchTimer);
    _logSearchTimer = setTimeout(renderLogConsole, 120);
  });
  document.getElementById("btn-log-clear")?.addEventListener("click", () => {
    _logEntries = [];
    renderLogConsole();
  });
  document.getElementById("btn-log-download")?.addEventListener("click", () => {
    const lines = getFilteredLogEntries().map((e) => `[${e.ts}] [${e.level}] ${e.logger}: ${e.message}`);
    const blob = new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `prisonbot-logs-${new Date().toISOString().slice(0, 19).replace(/:/g, "-")}.txt`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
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

function renderActionsBarChartSvg(series) {
  const rows = Array.isArray(series) ? series : [];
  if (rows.length < 2) {
    return `<div class="admin-chart-empty">Недостаточно данных за выбранный период</div>`;
  }
  const W = 560;
  const H = 170;
  const padL = 32;
  const padR = 10;
  const padT = 14;
  const padB = 26;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxVal = Math.max(1, ...rows.map((r) => (r.ok || 0) + (r.errors || 0)));
  const step = plotW / rows.length;
  const barW = Math.max(4, Math.min(22, step * 0.65));

  const bars = rows.map((r, i) => {
    const okV = Number(r.ok || 0);
    const errV = Number(r.errors || 0);
    const okH = (okV / maxVal) * plotH;
    const errH = (errV / maxVal) * plotH;
    const x = padL + i * step + (step - barW) / 2;
    const yOk = padT + plotH - okH - errH;
    const yErr = padT + plotH - errH;
    const showLbl = rows.length <= 8 || i % Math.ceil(rows.length / 6) === 0;
    const lbl = showLbl
      ? `<text x="${(x + barW / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#9c948b" font-size="9">${esc(r.label)}</text>`
      : "";
    return `
      <g>
        <title>${esc(r.label)}: успешно ${okV}, ошибок ${errV}</title>
        ${okV > 0 ? `<rect x="${x.toFixed(1)}" y="${yOk.toFixed(1)}" width="${barW.toFixed(1)}" height="${okH.toFixed(1)}" rx="2" fill="#d28854"/>` : ""}
        ${errV > 0 ? `<rect x="${x.toFixed(1)}" y="${yErr.toFixed(1)}" width="${barW.toFixed(1)}" height="${errH.toFixed(1)}" rx="2" fill="#f87171"/>` : ""}
        ${lbl}
      </g>
    `;
  }).join("");

  return `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="График активности">
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#2f2b27" stroke-width="1"/>
      <text x="${padL - 4}" y="${padT + 8}" text-anchor="end" fill="#9c948b" font-size="9">${maxVal}</text>
      <text x="${padL - 4}" y="${padT + plotH}" text-anchor="end" fill="#9c948b" font-size="9">0</text>
      ${bars}
    </svg>
  `;
}

function renderResourceAreaChartSvg(series, metricKey) {
  const rows = Array.isArray(series) ? series : [];
  if (rows.length < 2) {
    return `<div class="admin-chart-empty">Недостаточно данных за выбранный период</div>`;
  }
  const vals = rows.map((r) => Number(r[metricKey] || 0));
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(1, maxV - minV);
  const W = 560;
  const H = 170;
  const padL = 46;
  const padR = 12;
  const padT = 14;
  const padB = 24;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const pts = vals.map((v, i) => {
    const x = padL + (i / (vals.length - 1)) * plotW;
    const y = padT + plotH - ((v - minV) / span) * plotH;
    return { x, y, v, ts: rows[i].ts };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const areaPath = `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} Z`;
  const dots = pts.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3" fill="#d28854"><title>${esc(fmtMsk(p.ts))}: ${p.v.toLocaleString("ru-RU")}</title></circle>`).join("");

  return `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="График ресурса">
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#2f2b27" stroke-width="1"/>
      <text x="${padL - 4}" y="${padT + 8}" text-anchor="end" fill="#9c948b" font-size="9">${maxV.toLocaleString("ru-RU")}</text>
      <text x="${padL - 4}" y="${padT + plotH}" text-anchor="end" fill="#9c948b" font-size="9">${minV.toLocaleString("ru-RU")}</text>
      <path d="${areaPath}" fill="rgba(210, 136, 84, 0.16)"/>
      <path d="${linePath}" fill="none" stroke="#d28854" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      ${dots}
    </svg>
  `;
}

function renderAdminStats(data) {
  _lastStatsData = data;
  const act = data.actions || {};
  const hc = act.http_classes || {};
  const kpiEl = document.getElementById("admin-stats-kpis");
  if (kpiEl) {
    kpiEl.innerHTML = `
      <div class="admin-kpi-card"><div class="admin-kpi-label">Всего действий</div><div class="admin-kpi-val">${Number(act.total || 0).toLocaleString("ru-RU")}</div><div class="admin-kpi-sub">Успешно: ${act.success || 0}</div></div>
      <div class="admin-kpi-card"><div class="admin-kpi-label">Успешность</div><div class="admin-kpi-val" style="color:var(--ok);">${act.success_rate_pct ?? 100}%</div><div class="admin-kpi-sub">Ошибок: ${act.failed || 0}</div></div>
      <div class="admin-kpi-card"><div class="admin-kpi-label">Ошибки 429</div><div class="admin-kpi-val" style="color:var(--warn);">${hc["429"] || 0}</div><div class="admin-kpi-sub">4xx прочие: ${hc["4xx"] || 0}</div></div>
      <div class="admin-kpi-card"><div class="admin-kpi-label">Ошибки 5xx</div><div class="admin-kpi-val" style="color:var(--danger);">${hc["5xx"] || 0}</div><div class="admin-kpi-sub">2xx: ${hc["2xx"] || 0}</div></div>
    `;
  }

  const barBox = document.getElementById("admin-actions-chart-box");
  if (barBox) barBox.innerHTML = renderActionsBarChartSvg(act.series || []);

  const metric = document.getElementById("admin-resource-metric")?.value || "authority";
  const resBox = document.getElementById("admin-resources-chart-box");
  if (resBox) resBox.innerHTML = renderResourceAreaChartSvg((data.resources || {}).series || [], metric);

  const deltas = (data.resources || {}).deltas || {};
  const labels = {
    authority: "Авторитет",
    cigarettes: "Папиросы",
    rubles: "Рубли",
    sugar: "Сахар",
    paper: "Бумага",
    soap: "Мыло",
  };
  const deltasEl = document.getElementById("admin-resource-deltas");
  if (deltasEl) {
    deltasEl.innerHTML = Object.keys(labels).map((k) => {
      const d = deltas[k] || { current: 0, delta: 0 };
      const sign = d.delta > 0 ? "+" : "";
      const clr = d.delta > 0 ? "var(--ok)" : (d.delta < 0 ? "var(--danger)" : "var(--muted)");
      return `
        <div class="admin-kpi-card">
          <div class="admin-kpi-label">${labels[k]}</div>
          <div class="admin-kpi-val">${Number(d.current || 0).toLocaleString("ru-RU")}</div>
          <div class="admin-kpi-sub" style="color:${clr};">Дельта: ${sign}${Number(d.delta || 0).toLocaleString("ru-RU")}</div>
        </div>
      `;
    }).join("");
  }

  const modTbody = document.getElementById("admin-stats-modules-tbody");
  if (modTbody) {
    modTbody.innerHTML = (act.by_module || []).map((row) => `
      <tr>
        <td><b>${esc(row.module)}</b></td>
        <td>${row.total}</td>
        <td style="color:var(--ok);">${row.success}</td>
        <td style="color:${row.failed > 0 ? "var(--danger)" : "var(--muted)"};">${row.failed}</td>
        <td>${row.success_rate_pct}%</td>
      </tr>
    `).join("") || `<tr><td colspan="5" style="color:var(--muted);">Нет записей за период</td></tr>`;
  }

  const tbody = document.getElementById("admin-stats-actions-tbody");
  if (tbody) {
    tbody.innerHTML = (act.by_action || []).map((row) => `
      <tr>
        <td><b>${esc(row.action_type)}</b></td>
        <td>${row.total}</td>
        <td style="color:var(--ok);">${row.success}</td>
        <td style="color:${row.failed > 0 ? "var(--danger)" : "var(--muted)"};">${row.failed}</td>
        <td>${row.success_rate_pct}%</td>
        <td>${esc(fmtMsk(row.last_at))}</td>
      </tr>
    `).join("") || `<tr><td colspan="6" style="color:var(--muted);">Нет записей за период</td></tr>`;
  }
}

async function loadAdminStats() {
  try {
    const data = await adminFetch(`/stats?range=${encodeURIComponent(_statsRange)}`);
    renderAdminStats(data);
  } catch (err) {
    showAdminToast(err.message, "err");
  }
}

function fmtUptime(sec) {
  const s = Math.max(0, Number(sec || 0));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${d > 0 ? `${d}д ` : ""}${h}ч ${m}м`;
}

function renderAdminTelemetry(data) {
  const grid = document.getElementById("admin-telemetry-grid");
  if (!grid || !data) return;
  if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("telemetry", data)) return;
  const host = data.host || data.system || {};
  const obw = data.obwakbot || data.process || {};
  const db = data.database || {};
  const tbl = db.tables || {};
  const ac = data.asset_cache || {};
  const conn = data.connections || {};
  const other = data.other_services || {};
  const srvList = Array.isArray(other.services) ? other.services.slice() : [];
  if (other.other_summary) srvList.push(other.other_summary);

  const loadStr = Array.isArray(host.load_avg) ? host.load_avg.join(" / ") : (host.cpu_percent != null ? `${host.cpu_percent}%` : "-");
  const srvRowsHtml = srvList.map((s) => `
    <tr>
      <td><b>${esc(s.service_name)}</b></td>
      <td>${s.process_count ?? 1}</td>
      <td>${esc(s.status || "running")}</td>
      <td>${s.cpu_percent != null ? `${s.cpu_percent}%` : "-"}</td>
      <td>${s.ram_mb != null ? `${s.ram_mb} МБ (${s.ram_percent ?? 0}%)` : "-"}</td>
    </tr>
  `).join("") || `<tr><td colspan="5" style="color:var(--muted);">Сторонние процессы не обнаружены</td></tr>`;

  grid.innerHTML = `
    <div class="admin-card">
      <h3 class="admin-card-title">Блок 1. Сервер (VPS)</h3>
      <div class="module-meta">
        <div>Хост: <b>${esc(host.hostname || "-")}</b> (${esc(host.os || host.platform || "-")}, ${esc(host.arch || "-")})</div>
        <div>Аптайм хоста: <b>${esc(host.uptime_seconds != null ? fmtUptime(host.uptime_seconds) : "-")}</b></div>
        <div>CPU: <b>${host.cpu_cores ?? "-"} ядер</b> | Загрузка: <b>${host.cpu_percent != null ? `${host.cpu_percent}%` : "-"}</b> | LA: <b>${esc(loadStr)}</b></div>
        <div>RAM: <b>${host.mem_used_mb != null ? `${host.mem_used_mb}/${host.mem_total_mb} МБ (${host.mem_percent ?? 0}%)` : "-"}</b></div>
        <div>Swap: <b>${host.swap_used_mb != null ? `${host.swap_used_mb}/${host.swap_total_mb} МБ (${host.swap_percent ?? 0}%)` : "-"}</b></div>
        <div>Диск: <b>${host.disk_used_gb != null ? `${host.disk_used_gb}/${host.disk_total_gb} ГБ` : "-"}</b> (свободно ${host.disk_free_gb ?? "-"} ГБ, ${host.disk_used_pct ?? "-"}%)</div>
        <div>Сеть: <b>${host.net_connections != null ? `${host.net_connections} соед.` : "-"}</b></div>
      </div>
    </div>
    <div class="admin-card">
      <h3 class="admin-card-title">Блок 2. Проект Общак Бот</h3>
      <div class="module-meta">
        <div>Версия: <b>v${esc(obw.version || "3.x")}</b> | PID: <b>${obw.pid ?? "-"}</b> | Аптайм: <b>${esc(fmtUptime(obw.uptime_seconds))}</b></div>
        <div>CPU процесса: <b>${obw.cpu_percent != null ? `${obw.cpu_percent}%` : "-"}</b> | Потоки: <b>${obw.threads ?? "-"}</b> | FD: <b>${obw.open_fds ?? "-"}</b></div>
        <div>RAM процесса (RSS / VMS): <b>${obw.ram_rss_mb ?? obw.rss_mb ?? "-"} / ${obw.ram_vms_mb ?? obw.vms_mb ?? "-"} МБ</b> (${obw.ram_percent ?? 0}%)</div>
        <div>База PostgreSQL: <b>${obw.db_size_mb ?? db.size_mb ?? 0} МБ</b> (кандидаты: ${tbl.tracked_candidates ?? 0})</div>
        <div>Кэш ассетов: <b>${obw.asset_cache_mb ?? Number(ac.total_mb ?? 0).toFixed(2)} / ${Number(ac.max_mb ?? ac.limit_mb ?? 0).toFixed(0)} МБ</b> (${obw.asset_cache_files ?? ac.files_count ?? 0} ф.) | Сессии: <b>${obw.sessions_dir_mb ?? 0} МБ</b></div>
        <div>Аккаунты: <b>${obw.active_accounts ?? 0}/${obw.total_accounts ?? 0}</b> | Задачи: <b>${obw.scheduler_jobs ?? 0}</b> | SSE: <b>${obw.hub_sse_clients ?? conn.hub_sse_clients ?? 0}</b> / <b>${obw.admin_log_sse_clients ?? conn.admin_log_sse_clients ?? 0}</b></div>
      </div>
    </div>
    <div class="admin-card" style="grid-column: 1 / -1;">
      <h3 class="admin-card-title">Блок 3. Другие проекты и сервисы на сервере</h3>
      <div class="admin-table-wrap">
        <table class="admin-table">
          <thead>
            <tr>
              <th>Сервис / Проект</th>
              <th>Процессов</th>
              <th>Статус</th>
              <th>CPU %</th>
              <th>RAM</th>
            </tr>
          </thead>
          <tbody>${srvRowsHtml}</tbody>
        </table>
      </div>
    </div>
  `;
}

async function loadAdminTelemetry() {
  try {
    const data = await adminFetch("/system");
    renderAdminTelemetry(data);
    loadProxyPoolStatus().catch(() => {});
  } catch (err) {
    showAdminToast(err.message, "err");
  }
}

const _PP_STATE_LABELS = {
  off: "ВЫКЛЮЧЕН",
  warming: "ПРОГРЕВ",
  ready: "ГОТОВ",
  active: "АКТИВЕН",
};

function formatProxyPoolLastCheck(isoValue) {
  if (!isoValue) {
    return "-";
  }

  const parsedDate = new Date(isoValue);
  if (Number.isNaN(parsedDate.getTime())) {
    return "-";
  }

  const formatter = new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });

  const parts = Object.fromEntries(
    formatter
      .formatToParts(parsedDate)
      .filter((part) => part.type !== "literal")
      .map((part) => [part.type, part.value])
  );

  if (!parts.day || !parts.month || !parts.hour || !parts.minute) {
    return "-";
  }

  const hour = parts.hour === "24" ? "00" : parts.hour;
  return `${parts.day}.${parts.month} ${hour}:${parts.minute}`;
}

function renderProxyPoolStatus(st) {
  if (!st) return;
  if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("proxy_pool", st)) return;
  const chkEl = document.getElementById("pp-checker-toggle");
  const redEl = document.getElementById("pp-redirect-toggle");
  const redCard = document.getElementById("pp-redirect-card");
  const btnRef = document.getElementById("btn-pp-refresh");
  const badge = document.getElementById("proxy-pool-state-badge");
  const metricsEl = document.getElementById("pp-metrics");
  const wrap = document.getElementById("pp-proxies-wrap");
  const tbody = document.getElementById("pp-proxies-tbody");

  const chk = Boolean(st.checker_enabled);
  const red = chk && Boolean(st.redirect_enabled);
  if (chkEl) chkEl.checked = chk;
  if (redEl) {
    redEl.checked = red;
    redEl.disabled = !chk;
  }
  if (redCard) {
    redCard.classList.toggle("is-disabled", !chk);
  }
  if (btnRef) btnRef.disabled = !chk;

  const stateKey = String(st.state || "off").toLowerCase();
  if (badge) {
    badge.textContent = _PP_STATE_LABELS[stateKey] || "ВЫКЛЮЧЕН";
    badge.className = `proxy-pool-badge is-${stateKey}`;
  }

  if (metricsEl) {
    const rawLastCheck = st.last_check_at || st.last_checked_at || "";
    const formattedLastCheck = formatProxyPoolLastCheck(rawLastCheck);
    const metricRows = [
      ["Живые прокси", `${st.active_count ?? 0} / ${st.target_size ?? 8}`, ""],
      ["Средний пинг", `${st.avg_latency_ms ?? 0} мс`, ""],
      ["Карантин", `${st.quarantined_count ?? 0}`, ""],
      ["Редиректы / Direct fallback", `${st.routed_requests_total ?? 0} / ${st.fallback_to_direct_total ?? 0}`, ""],
      ["Последняя проверка", formattedLastCheck, rawLastCheck ? String(rawLastCheck) : ""],
    ];
    metricsEl.innerHTML = metricRows
      .map(([lbl, val, titleAttr]) => {
        const titleHtml = titleAttr ? ` title="${esc(titleAttr)}"` : "";
        return `<div class="proxy-pool-metric-item"><span class="proxy-pool-metric-label">${esc(lbl)}</span><span class="proxy-pool-metric-value"${titleHtml}>${esc(val)}</span></div>`;
      })
      .join("");
  }

  const diagEl = document.getElementById("pp-cycle-diag");
  if (diagEl) {
    const cs = st.last_cycle_stats || {};
    const sampled = Number(cs.sampled || 0);
    const recTot = Number(cs.rechecked_total || 0);
    if (sampled > 0 || recTot > 0) {
      const srcTot = Number(cs.sources_total || 0).toLocaleString("ru-RU");
      const tcpOk = Number(cs.tcp_ok || 0);
      const httpsOk = Number(cs.https_ok || 0);
      const recOk = Number(cs.rechecked_ok || 0);
      const durSec = (Number(cs.duration_ms || 0) / 1000).toFixed(1);
      diagEl.textContent = `Последний цикл: база ${srcTot} | выборка ${sampled} | TCP ок: ${tcpOk} | HTTPS ок: ${httpsOk} | активных: ${recOk}/${recTot} | ${durSec} с`;
      diagEl.style.display = "block";
    } else if (chk) {
      diagEl.textContent = "Последний цикл: ожидание первой проверки";
      diagEl.style.display = "block";
    } else {
      diagEl.textContent = "";
      diagEl.style.display = "none";
    }
  }

  const list = Array.isArray(st.proxies) ? st.proxies : [];
  if (wrap && tbody) {
    if (list.length === 0) {
      wrap.style.display = "none";
      tbody.innerHTML = "";
    } else {
      wrap.style.display = "block";
      tbody.innerHTML = list.map((p) => `
        <tr>
          <td><code>${esc(p.proxy)}</code></td>
          <td>${esc(p.country || "-")}</td>
          <td>${p.latency_ms ?? 0} мс</td>
          <td>${p.ok_count ?? 0} / ${p.fail_count ?? 0}</td>
        </tr>
      `).join("");
    }
  }
}

async function loadProxyPoolStatus() {
  const st = await adminFetch("/proxy-pool/status");
  renderProxyPoolStatus(st);
}

function _matchesLogFilter(e, lvl, q) {
  if (lvl !== "ALL" && e.level !== lvl) return false;
  if (q) {
    const hay = `${e.logger || ""} ${e.message || ""}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function _buildLogLineEl(e) {
  const div = document.createElement("div");
  div.className = `admin-log-line admin-log-${e.level || "INFO"}`;
  div.textContent = `[${fmtMsk(e.ts)}] [${e.level}] ${e.logger}: ${e.message}`;
  return div;
}

function getFilteredLogEntries() {
  const lvl = (document.getElementById("admin-log-level")?.value || "ALL").toUpperCase();
  const q = (document.getElementById("admin-log-search")?.value || "").trim().toLowerCase();
  return _logEntries.filter((e) => _matchesLogFilter(e, lvl, q));
}

function renderLogConsole() {
  const box = document.getElementById("admin-log-console");
  const cnt = document.getElementById("admin-log-count");
  const items = getFilteredLogEntries();
  if (cnt) cnt.textContent = `${items.length} строк`;
  if (!box) return;
  _logRenderToken += 1;
  const myToken = _logRenderToken;
  _pendingLogAppend = [];
  if (_logAppendRafId) {
    cancelAnimationFrame(_logAppendRafId);
    _logAppendRafId = null;
  }
  box.textContent = "";
  const total = items.length;
  if (!total) return;
  const CHUNK = 200;
  let offset = 0;
  const _step = () => {
    if (myToken !== _logRenderToken) return;
    const end = Math.min(total, offset + CHUNK);
    const frag = document.createDocumentFragment();
    for (let i = offset; i < end; i++) {
      frag.appendChild(_buildLogLineEl(items[i]));
    }
    box.appendChild(frag);
    offset = end;
    if (offset < total) {
      requestAnimationFrame(_step);
    } else if (document.getElementById("admin-log-autoscroll")?.checked) {
      box.scrollTop = box.scrollHeight;
    }
  };
  if (total <= CHUNK) {
    _step();
  } else {
    requestAnimationFrame(_step);
  }
}

function _flushPendingLogAppend() {
  _logAppendRafId = null;
  if (!_pendingLogAppend.length) return;
  const box = document.getElementById("admin-log-console");
  const cnt = document.getElementById("admin-log-count");
  const batch = _pendingLogAppend.splice(0, _pendingLogAppend.length);
  if (!box) return;
  const lvl = (document.getElementById("admin-log-level")?.value || "ALL").toUpperCase();
  const q = (document.getElementById("admin-log-search")?.value || "").trim().toLowerCase();
  const frag = document.createDocumentFragment();
  let added = 0;
  for (let i = 0; i < batch.length; i++) {
    if (_matchesLogFilter(batch[i], lvl, q)) {
      frag.appendChild(_buildLogLineEl(batch[i]));
      added++;
    }
  }
  if (added > 0) {
    box.appendChild(frag);
    const maxDom = 1000;
    while (box.childElementCount > maxDom && box.firstElementChild) {
      box.removeChild(box.firstElementChild);
    }
    if (cnt) cnt.textContent = `${box.childElementCount} строк`;
    if (document.getElementById("admin-log-autoscroll")?.checked) {
      box.scrollTop = box.scrollHeight;
    }
  }
}

function connectAdminLogStream() {
  disconnectAdminLogStream();
  const lvl = document.getElementById("admin-log-level")?.value || "ALL";
  const lim = Math.max(1, Math.min(1000, Number(document.getElementById("admin-log-limit")?.value || 200)));
  const statusEl = document.getElementById("admin-log-sse-status");
  if (statusEl) {
    statusEl.textContent = "Подключение...";
    statusEl.className = "admin-pill";
  }
  const url = `${ADMIN_BASE_PREFIX}/api/v1/admin/logs/stream?level=${encodeURIComponent(lvl)}&limit=${lim}`;
  const es = new EventSource(url, { withCredentials: true });
  _logEventSource = es;

  es.addEventListener("open", () => {
    if (statusEl) {
      statusEl.textContent = "Подключено";
      statusEl.className = "admin-pill admin-pill-ok";
    }
  });
  es.addEventListener("init", (ev) => {
    try {
      const data = JSON.parse(ev.data || "{}");
      _logEntries = Array.isArray(data.logs) ? data.logs.slice(-1000) : [];
      renderLogConsole();
    } catch (e) {}
  });
  es.addEventListener("log", (ev) => {
    try {
      const entry = JSON.parse(ev.data || "{}");
      _logEntries.push(entry);
      if (_logEntries.length > 1000) _logEntries.shift();
      _pendingLogAppend.push(entry);
      if (!_logAppendRafId) {
        _logAppendRafId = requestAnimationFrame(_flushPendingLogAppend);
      }
    } catch (e) {}
  });
  es.onerror = () => {
    if (statusEl) {
      statusEl.textContent = "Переподключение...";
      statusEl.className = "admin-pill admin-pill-err";
    }
  };
}

function disconnectAdminLogStream() {
  if (_logEventSource) {
    _logEventSource.close();
    _logEventSource = null;
  }
  const statusEl = document.getElementById("admin-log-sse-status");
  if (statusEl) {
    statusEl.textContent = "Отключено";
    statusEl.className = "admin-pill";
  }
}

function _escAdmin(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function loadAdminEvents() {
  const tbody = document.getElementById("admin-events-tbody");
  if (!tbody) return;
  try {
    const data = await adminFetch("/events");
    const eventsObj = (data && data.events) || {};
    const keys = Object.keys(eventsObj);
    if (!keys.length) {
      tbody.innerHTML = '<tr><td colspan="5">Нет зарегистрированных событий</td></tr>';
      return;
    }
    tbody.innerHTML = keys
      .map((key) => {
        const ev = eventsObj[key] || {};
        const isActive = Boolean(ev.is_active);
        const statusText = isActive ? "Активно" : "Завершено / отключено";
        const reasonText = ev.status_reason ? ` (${_escAdmin(ev.status_reason)})` : "";
        const endsText = ev.ends_at_utc ? String(ev.ends_at_utc).slice(0, 19).replace("T", " ") : "Нет данных";
        const ov = ev.manual_override === true ? "Вкл (вручную)" : ev.manual_override === false ? "Выкл (вручную)" : "Авто";
        return `
          <tr>
            <td><strong>${_escAdmin(ev.title || key)}</strong><br><small>${_escAdmin(key)}</small></td>
            <td><strong>${statusText}</strong><br><small>${reasonText}</small></td>
            <td>${_escAdmin(endsText)}</td>
            <td>${_escAdmin(ov)}</td>
            <td>
              <div class="admin-toolbar-row">
                <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm" onclick="adminEventAction('${_escAdmin(key)}', 'enable')">Вкл</button>
                <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm" onclick="adminEventAction('${_escAdmin(key)}', 'disable')">Выкл</button>
                <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm" onclick="adminEventAction('${_escAdmin(key)}', 'reset')">Авто</button>
                <button type="button" class="admin-btn admin-btn-primary admin-btn-sm" onclick="adminEventAction('${_escAdmin(key)}', 'check')">Проверить</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="5">Ошибка загрузки: ${_escAdmin(e.message || "unknown")}</td></tr>`;
  }
}

async function adminEventAction(eventKey, action) {
  try {
    await adminFetch(`/events/${encodeURIComponent(eventKey)}/state`, {
      method: "POST",
      body: JSON.stringify({ action }),
    });
    if (typeof showAdminToast === "function") {
      showAdminToast(`Событие ${eventKey}: действие ${action} выполнено`, "success");
    }
    await loadAdminEvents();
  } catch (e) {
    if (typeof showAdminToast === "function") {
      showAdminToast(e.message || "Ошибка управления событием", "error");
    }
  }
}

async function loadAdminChannelSub() {
  const sumEl = document.getElementById("admin-sub-summary");
  try {
    const data = await adminFetch("/channel-subscription");
    const chk = document.getElementById("admin-sub-enabled");
    if (chk) chk.checked = Boolean(data.enabled);
    const uname = document.getElementById("admin-sub-username");
    if (uname && data.channel_username) uname.value = String(data.channel_username);
    const testIdsEl = document.getElementById("admin-sub-test-ids");
    if (testIdsEl) testIdsEl.value = String(data.test_tg_ids_raw || "");
    const exemptIdsEl = document.getElementById("admin-sub-exempt-ids");
    if (exemptIdsEl) exemptIdsEl.value = String(data.exempt_tg_ids_raw || "");
    if (sumEl) {
      const stateTxt = data.enabled ? "Включена" : "Отключена";
      const testList = Array.isArray(data.test_tg_ids) ? data.test_tg_ids : [];
      const exemptList = Array.isArray(data.exempt_tg_ids) ? data.exempt_tg_ids : [];
      const scopeTxt = data.scope_mode === "test_only" || testList.length > 0
        ? `Охват: только тестовые TG ID (${testList.length})`
        : "Охват: все пользователи";
      const exemptTxt = exemptList.length > 0 ? ` | Исключений: ${exemptList.length}` : "";
      const pausedN = Number(data.paused_count || 0);
      const lastAudit = data.last_audit_at ? String(data.last_audit_at).slice(0, 19).replace("T", " ") : "Нет";
      const nextAudit = data.next_audit_at
        ? `Следующая проверка: ${String(data.next_audit_at).slice(0, 19).replace("T", " ")}`
        : "Таймер: не запущен";
      sumEl.textContent = `Статус: ${stateTxt} | ${scopeTxt}${exemptTxt} | На паузе без подписки: ${pausedN} | Авто-удаление: ${data.grace_hours || 72} ч | Последняя проверка: ${lastAudit} | ${nextAudit}`;
    }
    const errEl = document.getElementById("admin-sub-error");
    if (errEl) {
      if (data.last_error) {
        errEl.textContent = `Последняя ошибка проверки: ${String(data.last_error)}`;
        errEl.style.display = "";
      } else {
        errEl.textContent = "";
        errEl.style.display = "none";
      }
    }
  } catch (e) {
    if (sumEl) sumEl.textContent = `Ошибка загрузки: ${e.message || "unknown"}`;
  }
}

async function saveAdminChannelSub() {
  const enabled = Boolean(document.getElementById("admin-sub-enabled")?.checked);
  const channel_username = String(document.getElementById("admin-sub-username")?.value || "@obwak_channel").trim();
  const test_tg_ids = String(document.getElementById("admin-sub-test-ids")?.value || "").trim();
  const exempt_tg_ids = String(document.getElementById("admin-sub-exempt-ids")?.value || "").trim();
  try {
    await adminFetch("/channel-subscription", {
      method: "POST",
      body: JSON.stringify({ enabled, channel_username, test_tg_ids, exempt_tg_ids }),
    });
    if (typeof showAdminToast === "function") {
      showAdminToast(enabled ? "Обязательная подписка включена" : "Обязательная подписка отключена", "success");
    }
    await loadAdminChannelSub();
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка сохранения подписки", "error");
  }
}

async function checkNowAdminChannelSub() {
  const btn = document.getElementById("btn-sub-check-now");
  if (btn) btn.disabled = true;
  try {
    const res = await adminFetch("/channel-subscription/check-now", { method: "POST" });
    if (typeof showAdminToast === "function") {
      const errCount = Number(res.errors || 0);
      const errDetail = res.last_error ? ` (${res.last_error})` : "";
      showAdminToast(
        `Проверка завершена: проверено ${res.checked || 0}, пауза ${res.paused || 0}, возобновлено ${res.resumed || 0}, удалено ${res.deleted || 0}, ошибок ${errCount}${errDetail}`,
        errCount > 0 ? "error" : "success"
      );
    }
    await loadAdminChannelSub();
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка проверки подписки", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadAdminCatalogStatus() {
  const statusEl = document.getElementById("admin-catalog-sync-status");
  if (!statusEl) return;
  try {
    const st = await adminFetch("/catalog/status");
    const count = Number(st.bosses_count || 0);
    const updatedRaw = st.last_sync_at || st.catalog_updated_at || "";
    const updatedStr = updatedRaw ? String(updatedRaw).slice(0, 19).replace("T", " ") : "нет данных";
    const statusLabel = st.in_progress ? "выполняется..." : (st.last_status || "idle");
    statusEl.textContent = `Боссов в каталоге: ${count} | Последнее обновление: ${updatedStr} | Статус: ${statusLabel}`;
  } catch (e) {
    statusEl.textContent = `Не удалось получить статус каталога: ${e.message || "ошибка"}`;
  }
}

async function runAdminCatalogSync() {
  const btn = document.getElementById("btn-catalog-sync");
  const statusEl = document.getElementById("admin-catalog-sync-status");
  if (btn) btn.disabled = true;
  if (statusEl) statusEl.textContent = "Синхронизация с game_api и @itheprison...";
  try {
    const res = await adminFetch("/catalog/sync", { method: "POST" });
    const warnings = Array.isArray(res.warnings) ? res.warnings : [];
    const summary = `добавлено боссов ${res.bosses_added || 0}, обновлено ${res.bosses_updated || 0}, режимов ${res.modes_updated || 0}, постов @itheprison ${res.news_posts_parsed || 0}`;
    if (res.status === "no_client" || res.client_found === false || res.ok === false || res.success === false) {
      const reason = warnings[0] || res.error || res.status || "no_client";
      if (typeof showAdminToast === "function") {
        showAdminToast(`Синхронизация не выполнена: нет активного игрового клиента (${reason})`, "err");
      }
    } else if (warnings.length > 0 || res.status === "partial") {
      if (typeof showAdminToast === "function") {
        showAdminToast(`Синхронизация завершена с предупреждениями: ${summary}. (${warnings[0] || "partial"})`, "warning");
      }
    } else if (res.status === "ok" && res.client_found === true) {
      if (typeof showAdminToast === "function") {
        showAdminToast(`Каталог обновлен: ${summary}`, "ok");
      }
    } else {
      if (typeof showAdminToast === "function") {
        showAdminToast(`Статус синхронизации: ${res.status || "unknown"} (${summary})`, "warning");
      }
    }
    await loadAdminCatalogStatus();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка синхронизации каталога", "err");
    await loadAdminCatalogStatus();
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadAdminAccounts(options = {}) {
  const silent = Boolean(options && options.silent);
  if (!silent) {
    loadAdminChannelSub();
  }
  try {
    const data = await adminFetch("/accounts");
    const slots = data.slots || {};
    const accounts = Array.isArray(data.accounts) ? data.accounts : [];

    const cntEl = document.getElementById("tab-cnt-users");
    const accSum = data.summary || {};
    const totalAccCount = accSum.registered_accounts != null ? Number(accSum.registered_accounts) : accounts.length;
    if (cntEl) cntEl.textContent = String(totalAccCount);

    const sumEl = document.getElementById("admin-slots-summary");
    if (sumEl) {
      const regN = totalAccCount;
      const authN = accSum.authorized_accounts ?? accounts.filter((a) => a.has_game_session).length;
      const pendN = accSum.pending_auth_accounts ?? accounts.filter((a) => a.status === "pending_auth").length;
      sumEl.textContent = `Активные слоты: ${slots.active_user_slots || 0}/${slots.max_active_slots || 0} | Свободно: ${slots.free_slots_left || 0} | Очередь: ${slots.waitlist_count || 0} | Рег: ${regN} (авториз: ${authN}, ожид. входа: ${pendN})`;
    }
    const maxInput = document.getElementById("admin-slots-max");
    if (maxInput && slots.max_active_slots != null) maxInput.value = String(slots.max_active_slots);
    const modeSel = document.getElementById("admin-slots-mode");
    if (modeSel && slots.registration_mode) modeSel.value = slots.registration_mode;

    const tbody = document.getElementById("admin-users-tbody");
    if (!tbody) return;
    if (typeof _hasRenderChanged === "function" && !_hasRenderChanged("accounts_table", accounts)) return;
    tbody.innerHTML = accounts
      .map((acc) => {
        const nameParts = [acc.nickname, acc.owner_username ? `@${acc.owner_username}` : "", acc.owner_tg_id ? `TG:${acc.owner_tg_id}` : ""].filter(Boolean);
        const sessLabel = [
          acc.has_tg_session ? "TG" : null,
          acc.has_game_session ? "Game" : null,
          acc.has_proxy ? "Proxy" : null,
        ].filter(Boolean).join(" + ") || "Нет";
        const termsLabel = acc.terms_accepted_at ? `Оферта: ${acc.terms_version || "v1"}` : "Оферта: Нет";
        let rtLabel = acc.is_paused ? "На паузе" : (acc.is_running ? `Работает (${acc.jobs_count || 0})` : "Остановлен");
        if (acc.subscription_paused) {
          const hrsLeft = acc.subscription_delete_in_sec != null ? Math.max(0, Math.ceil(Number(acc.subscription_delete_in_sec) / 3600)) : 72;
          rtLabel = `Пауза - нет подписки (удаление через ${hrsLeft} ч.)`;
        } else if (!acc.is_paused && !acc.is_running && acc.status === "pending_auth" && acc.onboarding_step_label) {
          rtLabel = `Остановлен - ${acc.onboarding_step_label}`;
        }
        if (acc.status === "pending_auth" && acc.pending_auth_expires_in_sec != null) {
          const minsLeft = Math.max(0, Math.ceil(Number(acc.pending_auth_expires_in_sec) / 60));
          rtLabel = `${rtLabel} (осталось ${minsLeft} мин.)`;
        }
        const firstLoginLabel = acc.first_login_msk
          ? String(acc.first_login_msk).replace(/\s*МСК$/i, "")
          : (acc.first_login_at || acc.created_at ? String(acc.first_login_at || acc.created_at).slice(0, 16).replace("T", " ") : "-");
        const lastOpenLabel = acc.last_webapp_open_msk
          ? String(acc.last_webapp_open_msk).replace(/\s*МСК$/i, "")
          : (acc.last_webapp_open_at ? String(acc.last_webapp_open_at).slice(0, 16).replace("T", " ") : "-");
        let rtTone = "idle";
        if (acc.subscription_paused || ["suspended", "blocked", "error", "reauth_required", "banned"].includes(String(acc.status || "").toLowerCase())) {
          rtTone = "err";
        } else if (acc.is_paused || ["waitlisted", "pending_auth"].includes(String(acc.status || "").toLowerCase())) {
          rtTone = "warn";
        } else if (acc.status === "recovering") {
          rtTone = "beta";
        } else if (acc.status === "active" && acc.is_running) {
          rtTone = "ok";
        }
        return `
          <tr>
            <td>#${acc.id}</td>
            <td>${_escAdmin(nameParts.join(" · ") || "Без имени")}<br><small>Первый вход: ${_escAdmin(firstLoginLabel)} · Последнее открытие: ${_escAdmin(lastOpenLabel)}</small></td>
            <td><div class="admin-rt-badge is-${rtTone}"><strong>${_escAdmin(acc.status)}</strong><small>${_escAdmin(rtLabel)}</small></div></td>
            <td>
              <select class="admin-input admin-input-sm" data-tier-acc="${acc.id}">
                <option value="free" ${acc.tier === "free" ? "selected" : ""}>free</option>
                <option value="paid" ${acc.tier === "paid" ? "selected" : ""}>paid</option>
                <option value="vip" ${acc.tier === "vip" ? "selected" : ""}>vip</option>
                <option value="admin" ${acc.tier === "admin" ? "selected" : ""}>admin</option>
              </select>
              <small>prio: ${acc.priority_score || 0}</small>
            </td>
            <td>${_escAdmin(sessLabel)}<br><small>${_escAdmin(termsLabel)}</small></td>
            <td>
              <div class="admin-user-actions">
                <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm" data-acc-act="pause" data-acc-id="${acc.id}">Пауза</button>
                <button type="button" class="admin-btn admin-btn-primary admin-btn-sm" data-acc-act="resume" data-acc-id="${acc.id}">Старт</button>
                <button type="button" class="admin-btn admin-btn-secondary admin-btn-sm" data-acc-act="reload" data-acc-id="${acc.id}">Рестарт</button>
                <button type="button" class="admin-btn admin-btn-danger admin-btn-sm" data-acc-act="suspend" data-acc-id="${acc.id}">Блок</button>
                ${acc.id !== 1 && acc.role !== "superadmin" ? `<button type="button" class="admin-btn admin-btn-delete admin-btn-sm" data-acc-del="${acc.id}" data-acc-label="${_escAdmin(nameParts.join(" · ") || "Без имени")}">Удалить</button>` : ""}
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-acc-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const aid = Number(btn.getAttribute("data-acc-id"));
        const act = btn.getAttribute("data-acc-act");
        adminAccountAction(aid, act);
      });
    });
    tbody.querySelectorAll("[data-tier-acc]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const aid = Number(sel.getAttribute("data-tier-acc"));
        adminChangeAccountTier(aid, sel.value);
      });
    });
    tbody.querySelectorAll("[data-acc-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const aid = Number(btn.getAttribute("data-acc-del"));
        const label = btn.getAttribute("data-acc-label") || "Без имени";
        adminDeleteAccount(aid, label);
      });
    });
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка загрузки аккаунтов", "error");
  }
}

async function adminAccountAction(accountId, action) {
  try {
    await adminFetch(`/accounts/${accountId}/action`, {
      method: "POST",
      body: JSON.stringify({ action }),
    });
    if (typeof showAdminToast === "function") showAdminToast(`Аккаунт #${accountId}: ${action}`, "success");
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка действия", "error");
  }
}

async function adminDeleteAccount(accountId, label) {
  const msg = `Полностью удалить пользователя #${accountId} (${label})? Будут безвозвратно удалены профиль, статистика, настройки и сессия. Слот освободится.`;
  let confirmed = false;
  const modal = document.getElementById("admin-confirm-modal");
  const titleEl = document.getElementById("admin-confirm-title");
  const textEl = document.getElementById("admin-confirm-text");
  const okBtn = document.getElementById("btn-confirm-ok");
  const cancelBtn = document.getElementById("btn-confirm-cancel");
  if (modal && titleEl && textEl && okBtn && cancelBtn) {
    confirmed = await new Promise((resolve) => {
      titleEl.textContent = "Удаление пользователя";
      textEl.textContent = msg;
      modal.style.display = "flex";
      const cleanup = (res) => {
        modal.style.display = "none";
        okBtn.onclick = null;
        cancelBtn.onclick = null;
        resolve(res);
      };
      okBtn.onclick = () => cleanup(true);
      cancelBtn.onclick = () => cleanup(false);
    });
  } else if (typeof confirm === "function") {
    confirmed = confirm(msg);
  }
  if (!confirmed) return;

  try {
    const res = await adminFetch(`/accounts/${accountId}`, { method: "DELETE" });
    if (typeof showAdminToast === "function") {
      showAdminToast(`Пользователь #${accountId} удален (записей: ${res.deleted_rows || 0})`, "success");
    }
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка удаления", "error");
  }
}

async function adminChangeAccountTier(accountId, tier) {
  try {
    await adminFetch(`/accounts/${accountId}/tier`, {
      method: "POST",
      body: JSON.stringify({ tier }),
    });
    if (typeof showAdminToast === "function") showAdminToast(`Тариф #${accountId}: ${tier}`, "success");
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка смены тарифа", "error");
  }
}

async function adminPromoteNext() {
  try {
    const res = await adminFetch("/accounts/promote-next", { method: "POST" });
    if (typeof showAdminToast === "function") {
      showAdminToast(res.promoted ? `Продвинут #${res.promoted.id}` : (res.message || "Очередь пуста"), "info");
    }
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка продвижения", "error");
  }
}

async function adminSaveSlotsConfig() {
  try {
    const maxVal = Number(document.getElementById("admin-slots-max")?.value || 10);
    const modeVal = document.getElementById("admin-slots-mode")?.value || "open";
    await adminFetch("/slots/config", {
      method: "POST",
      body: JSON.stringify({ max_active_user_slots: maxVal, registration_mode: modeVal }),
    });
    if (typeof showAdminToast === "function") showAdminToast("Настройки слотов обновлены", "success");
    await loadAdminAccounts();
  } catch (e) {
    if (typeof showAdminToast === "function") showAdminToast(e.message || "Ошибка сохранения слотов", "error");
  }
}

function _bindAdminUsersControls() {
  const btnProm = document.getElementById("btn-promote-next");
  if (btnProm && !btnProm._bound) {
    btnProm._bound = true;
    btnProm.addEventListener("click", adminPromoteNext);
  }
  const btnUsrRef = document.getElementById("btn-users-refresh");
  if (btnUsrRef && !btnUsrRef._bound) {
    btnUsrRef._bound = true;
    btnUsrRef.addEventListener("click", loadAdminAccounts);
  }
  const btnSlotsSave = document.getElementById("btn-slots-save");
  if (btnSlotsSave && !btnSlotsSave._bound) {
    btnSlotsSave._bound = true;
    btnSlotsSave.addEventListener("click", adminSaveSlotsConfig);
  }
  const btnEventsCheck = document.getElementById("btn-events-check-all");
  if (btnEventsCheck && !btnEventsCheck._bound) {
    btnEventsCheck._bound = true;
    btnEventsCheck.addEventListener("click", () => adminEventAction("sled", "check"));
  }
  const btnSubSave = document.getElementById("btn-sub-save");
  if (btnSubSave && !btnSubSave._bound) {
    btnSubSave._bound = true;
    btnSubSave.addEventListener("click", saveAdminChannelSub);
  }
  const btnSubCheck = document.getElementById("btn-sub-check-now");
  if (btnSubCheck && !btnSubCheck._bound) {
    btnSubCheck._bound = true;
    btnSubCheck.addEventListener("click", checkNowAdminChannelSub);
  }
  const btnCatSync = document.getElementById("btn-catalog-sync");
  if (btnCatSync && !btnCatSync._bound) {
    btnCatSync._bound = true;
    btnCatSync.addEventListener("click", runAdminCatalogSync);
  }
}

if (typeof document !== "undefined") {
  const _bootUsersAndAdmin = () => {
    initAdminUi();
    _bindAdminUsersControls();
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _bootUsersAndAdmin);
  } else {
    _bootUsersAndAdmin();
  }
}

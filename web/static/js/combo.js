/**
 * Вкладка «Комбо»: суточная таблица актуальных комбо (00:00 МСК),
 * калькулятор затрат в рублях, фильтры и безопасное выполнение.
 */

let _comboDailyItems = [];
let _comboDayMsk = "";
let _comboResetSeconds = 0;
let _comboTimerInterval = null;
let _comboModeFilter = "all";
let _comboSearchQuery = "";
let _comboOnlySolved = false;

const COMBO_MODE_NAMES_RU = {
  pacansky: "Пацанский",
  blotnoy: "Блатной",
  avtoritetny: "Авторитетный",
};

function _formatComboCountdown(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const hh = String(Math.floor(s / 3600)).padStart(2, "0");
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function _formatComboDayTitle(dayMsk) {
  if (!dayMsk || typeof dayMsk !== "string") return "Комбо на сегодня (МСК)";
  const m = dayMsk.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return `Комбо на ${dayMsk} МСК`;
  return `Комбо на ${m[3]}.${m[2]}.${m[1]} МСК`;
}

function _startComboResetCountdown() {
  if (_comboTimerInterval) clearInterval(_comboTimerInterval);
  const el = document.getElementById("combo-reset-timer");
  if (el) el.textContent = `Сброс: ${_formatComboCountdown(_comboResetSeconds)}`;
  _comboTimerInterval = setInterval(() => {
    if (_comboResetSeconds > 0) _comboResetSeconds -= 1;
    const tEl = document.getElementById("combo-reset-timer");
    if (tEl) tEl.textContent = `Сброс: ${_formatComboCountdown(_comboResetSeconds)}`;
  }, 1000);
}

function _renderComboRewardsHtml(rewards) {
  if (!rewards || typeof rewards !== "object") return "<span>-</span>";
  const parts = [];
  if (rewards.authority) parts.push(`<span class="combo-reward-chip">+${Number(rewards.authority)} авт.</span>`);
  if (Array.isArray(rewards.currencyChoice)) {
    for (const c of rewards.currencyChoice) {
      const label = c.type === "cigarettes" ? "папирос" : (c.type === "rubles" ? "руб." : (c.type || ""));
      if (c.amount) parts.push(`<span class="combo-reward-chip">+${Number(c.amount)} ${escapeHtml(label)}</span>`);
    }
  }
  if (rewards.stash && rewards.stash.count) {
    parts.push(`<span class="combo-reward-chip">Шмот x${Number(rewards.stash.count)}</span>`);
  }
  if (rewards.length) {
    parts.push(`<span class="combo-reward-muted">(${Number(rewards.length)} уд.)</span>`);
  }
  return parts.length ? parts.join(" ") : "<span>-</span>";
}

function _renderComboCostHtml(item) {
  if (!item.is_solved) {
    return '<span class="combo-cost-pending">-</span>';
  }
  const total = Number(item.cost_rubles || 0);
  const bd = item.cost_breakdown || {};
  const details = Array.isArray(bd.items)
    ? bd.items.map((x) => `${x.label} x${x.count} = ${x.rubles}р`).join(", ")
    : "";
  return `
    <div class="combo-cost-val" title="${escapeHtml(details)}">${total} руб.</div>
    ${details ? `<div class="combo-cost-sub">${escapeHtml(details)}</div>` : ""}
  `;
}

function _renderComboTrustBadge(item) {
  if (!item || !item.is_solved) return "";
  const st = String(item.verification_status || "unverified");
  const cnt = Number(item.confirmations_count || 0);
  if (st === "solved_live" || item.source === "solved_live") {
    return '<span class="combo-trust-badge combo-trust-verified">Проверено в бою</span>';
  }
  if (st === "verified") {
    return `<span class="combo-trust-badge combo-trust-verified">Подтверждено (${cnt || 2})</span>`;
  }
  if (st === "conflict") {
    return '<span class="combo-trust-badge combo-trust-conflict">Есть расхождение</span>';
  }
  return '<span class="combo-trust-badge combo-trust-unverified">Из чата (1 источник)</span>';
}

function renderComboDailyList() {
  const container = document.getElementById("combo-daily-list");
  if (!container) return;

  const q = String(_comboSearchQuery || "").trim().toLowerCase();
  const filtered = (_comboDailyItems || []).filter((it) => {
    if (_comboModeFilter !== "all" && it.combo_mode !== _comboModeFilter) return false;
    if (_comboOnlySolved && !it.is_solved) return false;
    if (q && !String(it.boss_name || "").toLowerCase().includes(q)) return false;
    return true;
  });

  if (!filtered.length) {
    container.innerHTML = '<div class="card" style="text-align:center;color:var(--muted-foreground);">Комбо по выбранным фильтрам не найдены.</div>';
    return;
  }

  container.innerHTML = filtered
    .map((it) => {
      const modeTitle = COMBO_MODE_NAMES_RU[it.combo_mode] || it.combo_mode;
      const stepsHtml = it.is_solved && Array.isArray(it.steps_labeled) && it.steps_labeled.length
        ? `<div class="combo-steps-wrap">${it.steps_labeled
            .map((st, idx) => `<span class="combo-step-pill">${idx + 1}. ${escapeHtml(st.label)}</span>`)
            .join("")}</div>`
        : '<span class="combo-pending-badge">Ожидает разгадки</span>';

      const execBtn = it.is_solved
        ? `<button type="button" class="btn btn-primary btn-sm btn-combo-execute" data-boss-id="${it.boss_id}" data-cmode="${escapeHtml(it.combo_mode)}" data-cost="${Number(it.cost_rubles || 0)}">Выполнить комбо</button>`
        : '<button type="button" class="btn btn-secondary btn-sm" disabled>Неизвестно</button>';

      return `
        <div class="card combo-item-card">
          <div class="combo-item-head">
            <div class="combo-boss-info">
              <strong>${escapeHtml(it.boss_name)}</strong>
              <span class="combo-mode-badge combo-mode-${escapeHtml(it.combo_mode)}">${escapeHtml(modeTitle)}</span>
              ${_renderComboTrustBadge(it)}
            </div>
            <div class="combo-item-action">${execBtn}</div>
          </div>
          <div class="combo-item-body">
            <div class="combo-col">
              <div class="combo-col-label">Комбинация ударов</div>
              ${stepsHtml}
            </div>
            <div class="combo-col">
              <div class="combo-col-label">Награда за комбо</div>
              <div class="combo-rewards-wrap">${_renderComboRewardsHtml(it.rewards)}</div>
            </div>
            <div class="combo-col">
              <div class="combo-col-label">Затраты (руб.)</div>
              ${_renderComboCostHtml(it)}
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".btn-combo-execute").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const bossId = Number(btn.getAttribute("data-boss-id"));
      const cmode = btn.getAttribute("data-cmode");
      const cost = Number(btn.getAttribute("data-cost") || 0);
      const item = (_comboDailyItems || []).find((x) => Number(x.boss_id) === bossId && x.combo_mode === cmode);
      const resets = Number(item?.cost_breakdown?.melee_resets_count || 0);
      const isConflict = String(item?.verification_status || "") === "conflict";
      let allowPaidResets = false;
      if (isConflict || resets > 0 || cost > 0) {
        const parts = [];
        if (isConflict) {
          parts.push("Внимание: в чате есть расхождение по этой серии ударов.");
        }
        if (resets > 0) {
          parts.push(`Расчетная стоимость: ${cost} руб. (включая ${resets} сбросов КД рукопашки по 3 руб.).`);
        } else {
          parts.push(`Расчетная стоимость оружия: ${cost} руб.`);
        }
        parts.push("Выполнить комбо?");
        if (!window.confirm(parts.join(" "))) return;
        allowPaidResets = resets > 0;
      }
      btn.disabled = true;
      try {
        const res = await apiFetch("/combo/execute", {
          method: "POST",
          body: JSON.stringify({
            boss_id: bossId,
            combo_mode: cmode,
            allow_paid_resets: allowPaidResets,
          }),
        });
        if (res && res.success) {
          showToast(`Комбо выполнено (${res.executed_steps || 0} шагов)`, "success");
          if (typeof loadBoss === "function") loadBoss(true);
        } else {
          showToast((res && (res.error || res.detail)) || "Не удалось выполнить комбо", "error");
        }
      } catch (e) {
        showToast(e.message || "Ошибка выполнения комбо", "error");
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function _renderComboError(message) {
  const container = document.getElementById("combo-daily-list");
  if (!container) return;
  const msg = escapeHtml(message || "Не удалось загрузить комбо");
  container.innerHTML = `
    <div class="card" style="text-align:center;">
      <div style="color:var(--danger, #f87171);margin-bottom:8px;">Ошибка загрузки комбо: ${msg}</div>
      <button type="button" id="btn-combo-retry" class="btn btn-secondary btn-sm">Повторить</button>
    </div>
  `;
  const retryBtn = document.getElementById("btn-combo-retry");
  if (retryBtn) {
    retryBtn.addEventListener("click", () => loadComboDaily());
  }
}

async function loadComboDaily() {
  const container = document.getElementById("combo-daily-list");
  if (container && !_comboDailyItems.length) {
    container.innerHTML = '<div class="card" style="text-align:center;color:var(--muted-foreground);">Загрузка комбо...</div>';
  }
  try {
    const res = await apiFetch("/combo/daily");
    if (!res || res.success === false || !Array.isArray(res.items)) {
      throw new Error((res && (res.error || res.detail)) || "Некорректный ответ сервера");
    }
    _comboDailyItems = res.items;
    _comboDayMsk = res.day_msk || "";
    _comboResetSeconds = Number(res.seconds_until_reset || 0);
    const titleEl = document.getElementById("combo-day-title");
    if (titleEl) titleEl.textContent = _formatComboDayTitle(_comboDayMsk);
    _startComboResetCountdown();
    renderComboDailyList();
  } catch (e) {
    _renderComboError(e && e.message ? e.message : "unknown");
  }
}

function _formatComboScanNote(chatScan) {
  if (!chatScan || typeof chatScan !== "object") return "";
  const st = String(chatScan.chat_status || chatScan.reason || "");
  if (st === "ok") {
    return ` (чат: прочитано ${Number(chatScan.scanned_messages || 0)}, отчетов ${Number(chatScan.parsed_reports || 0)})`;
  }
  if (st === "cooldown_60s" || chatScan.reason === "cooldown_60s") {
    return " (чат: пауза 60с)";
  }
  if (st) {
    return ` (чат: ${st})`;
  }
  return "";
}

async function refreshComboDaily() {
  const btn = document.getElementById("btn-combo-refresh");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Обновление...";
  }
  try {
    const res = await apiFetch("/combo/refresh", { method: "POST" });
    if (!res || res.success === false || !Array.isArray(res.items)) {
      throw new Error((res && (res.error || res.detail)) || "Некорректный ответ сервера");
    }
    _comboDailyItems = res.items;
    _comboDayMsk = res.day_msk || "";
    _comboResetSeconds = Number(res.seconds_until_reset || 0);
    const titleEl = document.getElementById("combo-day-title");
    if (titleEl) titleEl.textContent = _formatComboDayTitle(_comboDayMsk);
    _startComboResetCountdown();
    renderComboDailyList();
    const scanNote = _formatComboScanNote(res.chat_scan);
    showToast(`Комбо обновлены: известно ${res.solved_count || 0} из ${res.total_count || 0}${scanNote}`, "success");
  } catch (e) {
    showToast((e && e.message) || "Ошибка обновления комбо", "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Обновить";
    }
  }
}

function _bindComboControls() {
  document.getElementById("btn-combo-refresh")?.addEventListener("click", refreshComboDaily);
  document.getElementById("combo-search-input")?.addEventListener("input", (e) => {
    _comboSearchQuery = e.target.value || "";
    renderComboDailyList();
  });
  document.getElementById("combo-only-solved")?.addEventListener("change", (e) => {
    _comboOnlySolved = Boolean(e.target.checked);
    renderComboDailyList();
  });
  document.querySelectorAll("#combo-mode-filters .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#combo-mode-filters .filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      _comboModeFilter = pill.getAttribute("data-cmode") || "all";
      renderComboDailyList();
    });
  });
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _bindComboControls);
  } else {
    _bindComboControls();
  }
}

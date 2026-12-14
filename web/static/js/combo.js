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
let _comboUserContext = { account_id: 1, skip_combo_confirm: false, context_ready: true };
let _comboLoadRequestId = 0;
let _comboAutoRetryTimer = null;
let _comboAutoRetryCount = 0;
let _comboExecuting = false;
let _comboExecutingKey = "";
const _COMBO_AUTO_RETRY_MAX = 2;
const _COMBO_AUTO_RETRY_DELAY_MS = 3000;

function _clearComboAutoRetry() {
  if (_comboAutoRetryTimer) {
    if (typeof clearTimeout === "function") clearTimeout(_comboAutoRetryTimer);
    _comboAutoRetryTimer = null;
  }
}

function _isComboTabActive() {
  if (typeof document === "undefined") return true;
  const sec = document.getElementById("sec-combo");
  if (!sec) return true;
  return sec.classList.contains("active");
}

function _scheduleComboContextAutoRetry() {
  _clearComboAutoRetry();
  if (typeof setTimeout !== "function") return;
  if (_comboAutoRetryCount >= _COMBO_AUTO_RETRY_MAX) return;
  if (!_isComboTabActive()) return;
  _comboAutoRetryCount += 1;
  _comboAutoRetryTimer = setTimeout(() => {
    _comboAutoRetryTimer = null;
    if (!_isComboTabActive()) return;
    loadComboDaily({ isAutoRetry: true });
  }, _COMBO_AUTO_RETRY_DELAY_MS);
}

function _getComboConfirmStorageKey() {
  const aid = Number((_comboUserContext && _comboUserContext.account_id) || 1);
  return `prison_skip_combo_confirm_${aid}`;
}

function _isComboConfirmSkipped() {
  if (_comboUserContext && _comboUserContext.skip_combo_confirm === true) return true;
  try {
    if (typeof localStorage !== "undefined") {
      return localStorage.getItem(_getComboConfirmStorageKey()) === "1";
    }
  } catch (e) { }
  return false;
}

function _saveLocalComboConfirmSkip(val) {
  try {
    if (typeof localStorage !== "undefined") {
      if (val) localStorage.setItem(_getComboConfirmStorageKey(), "1");
      else localStorage.removeItem(_getComboConfirmStorageKey());
    }
  } catch (e) { }
}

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

const COMBO_ICON_FILES = {
  authority: "authority.webp",
  cigarettes: "cigarettes.webp",
  rubles: "rubles.webp",
  stash: "stashed_gear.webp",
  tattoo: "complect.webp",
  keys: "keys.webp",
  sugar: "sugar.webp",
  sprats: "sprats.webp",
  soap: "soap.webp",
  poison: "poison.webp",
  gunshot: "gunshot.webp",
  knife: "knife.webp",
  punchChest: "punchChest.webp",
  kickBalls: "kickBalls.webp",
  pokeEyes: "pokeEyes.webp",
  kneeEar: "kneeEar.webp",
  melee_reset: "combo.webp",
};

function _comboIconHtml(key, alt = "") {
  const file = COMBO_ICON_FILES[key];
  if (!file) return "";
  const raw = `/static/assets/icons/${file}`;
  const src = typeof resolveAppAssetUrl === "function" ? resolveAppAssetUrl(raw) : raw;
  const safeAlt = escapeHtml(alt || key);
  return `<img src="${escapeHtml(src)}" class="combo-icon-inline" alt="${safeAlt}" title="${safeAlt}" loading="lazy" decoding="async">`;
}

function _pluralRu(n, one, few, many) {
  const abs = Math.abs(Number(n) || 0) % 100;
  const n1 = abs % 10;
  if (abs > 10 && abs < 20) return many;
  if (n1 > 1 && n1 < 5) return few;
  if (n1 === 1) return one;
  return many;
}

function _renderComboRewardsHtml(rewards) {
  if (!rewards || typeof rewards !== "object") return "<span>-</span>";
  const parts = [];
  if (rewards.authority) {
    parts.push(`<span class="combo-reward-chip" title="Авторитет">${_comboIconHtml("authority", "Авторитет")}<span>+${Number(rewards.authority)}</span></span>`);
  }
  if (Array.isArray(rewards.currencyChoice)) {
    for (const c of rewards.currencyChoice) {
      const cType = String(c.type || "");
      const label = cType === "cigarettes" ? "Папиросы" : (cType === "rubles" ? "Рубли" : cType);
      const iconKey = COMBO_ICON_FILES[cType] ? cType : "rubles";
      if (c.amount) {
        parts.push(`<span class="combo-reward-chip" title="${escapeHtml(label)}">${_comboIconHtml(iconKey, label)}<span>+${Number(c.amount)}</span></span>`);
      }
    }
  }
  if (rewards.stash && rewards.stash.count) {
    parts.push(`<span class="combo-reward-chip" title="Заныканный шмот">${_comboIconHtml("stash", "Заныканный шмот")}<span>x${Number(rewards.stash.count)}</span></span>`);
  }
  if (Array.isArray(rewards.keys)) {
    for (const k of rewards.keys) {
      if (!k || !Number(k.count || 0)) continue;
      const bName = String(k.boss_name || "Босс");
      parts.push(`<span class="combo-reward-chip combo-reward-key" title="Ключ с босса: ${escapeHtml(bName)} (выпадает за собранное комбо)">${_comboIconHtml("keys", "Ключ")}<span>x${Number(k.count)}</span></span>`);
    }
  } else if (rewards.keys) {
    parts.push(`<span class="combo-reward-chip combo-reward-key" title="Ключи">${_comboIconHtml("keys", "Ключи")}<span>+${Number(rewards.keys)}</span></span>`);
  }
  if (Array.isArray(rewards.tattoo_sets)) {
    for (const ts of rewards.tattoo_sets) {
      if (!ts || !ts.name) continue;
      const owned = Number(ts.owned || 0);
      const total = Number(ts.total || 0);
      const bonusTip = ts.bonus ? ` - ${String(ts.bonus)}` : "";
      const progText = total > 0 ? ` (${owned}/${total})` : "";
      parts.push(`<button type="button" class="combo-reward-chip combo-reward-tattoo-btn" data-set-id="${escapeHtml(ts.id || "")}" data-set-name="${escapeHtml(ts.name)}" title="${escapeHtml(ts.name + bonusTip)}">${_comboIconHtml("tattoo", ts.name)}<span>${escapeHtml(ts.name)}${progText}</span></button>`);
    }
  }
  if (Array.isArray(rewards.items)) {
    for (const ri of rewards.items) {
      if (!ri || !ri.name) continue;
      const cnt = Number(ri.count || 1);
      parts.push(`<span class="combo-reward-chip" title="${escapeHtml(ri.name)}">${_comboIconHtml("stash", ri.name)}<span>${escapeHtml(ri.name)}${cnt > 1 ? " x" + cnt : ""}</span></span>`);
    }
  }
  return parts.length ? parts.join(" ") : "<span>-</span>";
}

function _comboMeleeResetSvg() {
  return '<svg class="combo-icon-inline combo-fist-svg" viewBox="0 0 24 24" width="16" height="16" fill="none" aria-label="Сброс перезарядки рукопашки (3 руб. за удар)"><defs><linearGradient id="comboFistGrad" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#fbbf24"/><stop offset="100%" stop-color="#d97706"/></linearGradient></defs><path d="M6 10.5V7.8a1.8 1.8 0 0 1 3.6 0v1.9m0-3.2V5.8a1.8 1.8 0 0 1 3.6 0v3.9m0-2.8V5.5a1.8 1.8 0 0 1 3.6 0v4.4m0-1.6a1.7 1.7 0 0 1 3.2.8v4.2c0 3.7-2.6 6.7-6.8 6.7H11c-3.4 0-6-2.4-6-5.8v-2.7a1.8 1.8 0 0 1 3.3-1" fill="url(#comboFistGrad)" stroke="#78350f" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M8.5 14.5h6.5" stroke="#fef3c7" stroke-width="1.4" stroke-linecap="round"/></svg>';
}

function _renderComboCostHtml(item) {
  if (!item.is_solved) {
    return '<span class="combo-cost-pending">-</span>';
  }
  const total = Number(item.cost_rubles || 0);
  const bd = item.cost_breakdown || {};
  const chips = [];
  if (bd.poison_count) chips.push(`<span class="combo-cost-chip" title="Яд">${_comboIconHtml("poison", "Яд")}<span>x${Number(bd.poison_count)}</span></span>`);
  if (bd.gunshot_count) chips.push(`<span class="combo-cost-chip" title="Самопал">${_comboIconHtml("gunshot", "Самопал")}<span>x${Number(bd.gunshot_count)}</span></span>`);
  if (bd.knife_count) chips.push(`<span class="combo-cost-chip" title="Финка">${_comboIconHtml("knife", "Финка")}<span>x${Number(bd.knife_count)}</span></span>`);
  if (bd.melee_resets_count) chips.push(`<span class="combo-cost-chip" title="Сброс перезарядки рукопашки (3 руб. за удар)" aria-label="Сброс перезарядки рукопашки">${_comboMeleeResetSvg()}<span>x${Number(bd.melee_resets_count)}</span></span>`);

  const baseHtml = `
    <div class="combo-cost-section">
      <div class="combo-col-label">Базовые затраты</div>
      <div class="combo-cost-val" title="Теоретическая базовая стоимость с нуля">${total} ${_comboIconHtml("rubles", "руб.")}</div>
      ${chips.length ? `<div class="combo-cost-sub">${chips.join("")}</div>` : ""}
    </div>
  `;

  const ec = (item.execution_check && typeof item.execution_check === "object") ? item.execution_check : {};
  const pc = (item.personal_cost && typeof item.personal_cost === "object") ? item.personal_cost : ec.personal_cost;
  if (!pc || pc.available !== true) {
    return baseHtml;
  }

  const totalSteps = (Array.isArray(item.steps_labeled) && item.steps_labeled.length)
    ? item.steps_labeled.length
    : Number((item.rewards && item.rewards.length) || 0);
  const isSameActive = ec.is_same_active_battle === true || ec.is_same_battle === true;
  const remSteps = Number(pc.remaining_steps ?? totalSteps);
  const personalTitle = (isSameActive && totalSteps > 0 && remSteps < totalSteps)
    ? "Твои затраты (остаток)"
    : "Твои затраты";
  const pRub = Number(pc.personal_rubles || 0);
  const savedRub = Number(pc.saved_rubles || 0);
  const savedBadge = savedRub > 0
    ? `<span class="combo-saved-badge" title="Экономия за счет оружия в наличии">-${savedRub} руб.</span>`
    : "";

  const pChips = [];
  const toSpend = pc.weapons_to_spend || {};
  const missing = pc.weapons_missing || {};
  if (Number(toSpend.poison || 0) > 0) {
    pChips.push(`<span class="combo-cost-chip" title="Яд из инвентаря">${_comboIconHtml("poison", "Яд")}<span>x${Number(toSpend.poison)}</span></span>`);
  }
  if (Number(toSpend.gunshot || 0) > 0) {
    pChips.push(`<span class="combo-cost-chip" title="Самопал из инвентаря">${_comboIconHtml("gunshot", "Самопал")}<span>x${Number(toSpend.gunshot)}</span></span>`);
  }
  if (Number(toSpend.knife || 0) > 0) {
    pChips.push(`<span class="combo-cost-chip" title="Финка из инвентаря">${_comboIconHtml("knife", "Финка")}<span>x${Number(toSpend.knife)}</span></span>`);
  }
  if (Number(pc.melee_resets || 0) > 0) {
    pChips.push(`<span class="combo-cost-chip" title="Сбросы перезарядки рукопашки">${_comboMeleeResetSvg()}<span>x${Number(pc.melee_resets)}</span></span>`);
  }
  for (const [wk, wLabel] of [["poison", "Яд"], ["gunshot", "Самопал"], ["knife", "Финка"]]) {
    const missN = Number(missing[wk] || 0);
    if (missN > 0) {
      pChips.push(`<span class="combo-cost-chip combo-cost-chip-missing" title="Не хватает в инвентаре">${_comboIconHtml(wk, wLabel)}<span>не хватает x${missN}</span></span>`);
    }
  }

  return `
    ${baseHtml}
    <div class="combo-cost-section combo-personal-cost">
      <div class="combo-col-label">${personalTitle}</div>
      <div class="combo-cost-val ${savedRub > 0 ? "is-saved" : ""}" title="Реальные затраты в рублях для этого аккаунта">
        <span>${pRub} ${_comboIconHtml("rubles", "руб.")}</span>
        ${savedBadge}
      </div>
      ${pChips.length ? `<div class="combo-cost-sub">${pChips.join("")}</div>` : ""}
    </div>
  `;
}

function _renderComboTrustBadge(item) {
  if (!item || !item.is_solved) return "";
  const st = String(item.verification_status || "unverified");
  const cnt = Math.max(1, Number(item.confirmations_count || 0) || 1);
  const srcWord = _pluralRu(cnt, "источник", "источника", "источников");
  if (st === "solved_live" || item.source === "solved_live") {
    return '<span class="combo-trust-badge combo-trust-verified">Проверено в бою</span>';
  }
  if (st === "conflict") {
    return `<span class="combo-trust-badge combo-trust-conflict">Расхождение (${cnt} ${srcWord})</span>`;
  }
  if (st === "verified" || cnt >= 2) {
    return `<span class="combo-trust-badge combo-trust-verified">${cnt} ${srcWord}</span>`;
  }
  return `<span class="combo-trust-badge combo-trust-unverified">${cnt} ${srcWord}</span>`;
}

const _COMBO_MODE_RU = {
  pacansky: "Пацанский",
  blotnoy: "Блатной",
  blatnoy: "Блатной",
  avtoritetny: "Авторитетный",
};

function _renderComboActiveBattleBanner() {
  if (typeof document === "undefined") return;
  const banner = document.getElementById("combo-active-battle-banner");
  if (!banner) return;
  const ab = (_comboUserContext && typeof _comboUserContext.active_battle === "object")
    ? _comboUserContext.active_battle
    : null;
  if (!ab) {
    banner.style.display = "none";
    banner.classList.remove("is-reward");
    banner.innerHTML = "";
    return;
  }
  if (ab.has_pending_reward === true) {
    banner.classList.add("is-reward");
    banner.innerHTML = `
      <div><strong>Есть незабранная награда за прошлый бой</strong></div>
      <div class="combo-active-battle-sub">Заберите ее во вкладке «Боссы», чтобы запускать комбо.</div>
    `;
    banner.style.display = "flex";
    return;
  }
  const activeBid = Number(ab.boss_id || 0);
  if (activeBid > 0) {
    const bName = escapeHtml(ab.boss_name || `Босс #${activeBid}`);
    const cModeRaw = String(ab.combo_mode || "").trim().toLowerCase();
    const cModeLabel = cModeRaw ? (_COMBO_MODE_RU[cModeRaw] || cModeRaw) : "";
    const doneNote = ab.combo_completed === true ? " · комбо пробито" : "";
    const modeNote = cModeLabel ? ` (комбо: ${escapeHtml(cModeLabel)}${doneNote})` : " (без режима комбо)";
    banner.classList.remove("is-reward");
    banner.innerHTML = `
      <div><strong>Сейчас идет бой с боссом «${bName}»${modeNote}</strong></div>
      <div class="combo-active-battle-sub">Запуск других комбо заблокирован до завершения текущего боя.</div>
    `;
    banner.style.display = "flex";
    return;
  }
  banner.style.display = "none";
  banner.classList.remove("is-reward");
  banner.innerHTML = "";
}

function renderComboDailyList() {
  _renderComboActiveBattleBanner();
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
      const hitsCount = (Array.isArray(it.steps_labeled) && it.steps_labeled.length)
        ? it.steps_labeled.length
        : Number((it.rewards && it.rewards.length) || 0);
      const hitsBadge = hitsCount > 0
        ? `<span class="combo-hits-badge">${hitsCount} ${_pluralRu(hitsCount, "удар", "удара", "ударов")}</span>`
        : "";
      const timeTooltip = it.updated_at_msk && it.updated_at_msk !== it.added_at_msk
        ? `Добавлено в ${escapeHtml(it.added_at_msk)} МСК, обновлено в ${escapeHtml(it.updated_at_msk)} МСК`
        : `Добавлено в таблицу в ${escapeHtml(it.added_at_msk)} МСК`;
      const timeMsk = it.is_solved && it.added_at_msk
        ? `<span class="combo-time-badge" title="${timeTooltip}">${escapeHtml(it.added_at_msk)} МСК</span>`
        : "";

      const stepsColHtml = it.is_solved && Array.isArray(it.steps_labeled) && it.steps_labeled.length
        ? `<div class="combo-col-label">Комбинация ударов</div>
           <div class="combo-steps-wrap">${it.steps_labeled
             .map((st, idx) => `<span class="combo-step-pill" title="${escapeHtml(st.label)}">${idx + 1}. ${_comboIconHtml(st.step, st.label)}<span>${escapeHtml(st.label)}</span></span>`)
             .join("")}</div>`
        : '<span class="combo-pending-badge">Пока неизвестно</span>';

      const ec = (it.execution_check && typeof it.execution_check === "object") ? it.execution_check : {};
      let reason = ec.blocking_reason || null;
      if (!reason && (ec.context_ready === false || (!it.execution_check && _comboUserContext && _comboUserContext.context_ready === false))) {
        reason = "context_unavailable";
      }
      let actionHtml = '<button type="button" class="btn btn-secondary btn-sm" disabled>Неизвестно</button>';
      if (it.is_solved) {
        if (reason === "context_unavailable") {
          const ctxMsg = escapeHtml(
            (ec.blocking_message && !String(ec.blocking_message).includes("нажмите"))
              ? ec.blocking_message
              : "Проверка ключей и ресурсов..."
          );
          actionHtml = `
            <button type="button" class="btn btn-secondary btn-sm" disabled title="${ctxMsg}">Нет данных</button>
            <div class="combo-missing-note" style="color: var(--muted-foreground);">${ctxMsg}</div>
          `;
        } else if (reason === "pending_reward") {
          const rewTitle = escapeHtml(ec.blocking_message || "Сначала заберите награду за прошлый бой");
          actionHtml = `<button type="button" class="btn btn-secondary btn-sm" disabled title="${rewTitle}">Заберите награду</button>`;
        } else if (reason === "battle_already_active") {
          const isModeMismatch = ec.mismatch_kind === "no_combo_mode" || ec.mismatch_kind === "other_combo_mode";
          const actLabel = isModeMismatch ? "Другой режим комбо" : "Идет другой бой";
          const actTitle = escapeHtml(ec.blocking_message || actLabel);
          actionHtml = `<button type="button" class="btn btn-secondary btn-sm" disabled title="${actTitle}">${actLabel}</button>`;
        } else if (reason === "combo_already_completed") {
          const doneTitle = escapeHtml(ec.blocking_message || "Комбо в текущем бое уже пробито");
          actionHtml = `<button type="button" class="btn btn-secondary btn-sm" disabled title="${doneTitle}">Уже пробито</button>`;
        } else if (reason === "daily_limit_reached") {
          const dWins = Number(ec.daily_wins || 0);
          const dLim = Number(ec.daily_limit || 0);
          const limNote = dLim > 0 ? `Лимит на сегодня: ${dWins}/${dLim}` : (ec.blocking_message || "Суточный лимит побед");
          actionHtml = `
            <button type="button" class="btn btn-secondary btn-sm" disabled title="${escapeHtml(limNote)}">Лимит побед</button>
            <div class="combo-missing-note">${escapeHtml(limNote)}</div>
          `;
        } else if (reason === "insufficient_keys") {
          const keyHint = `Ключи: нужно ${Number(ec.keys_required || 0)} (есть ${Number(ec.keys_owned || 0)})`;
          const keyNote = escapeHtml(ec.blocking_message || keyHint);
          actionHtml = `
            <button type="button" class="btn btn-secondary btn-sm" disabled title="${keyNote}">Не хватает ключей</button>
            <div class="combo-missing-note">${keyNote}</div>
          `;
        } else if (reason === "insufficient_resources") {
          const missMsg = escapeHtml(ec.blocking_message || "Не хватает ресурсов");
          actionHtml = `
            <button type="button" class="btn btn-secondary btn-sm" disabled title="${missMsg}">Не хватает ресурсов</button>
            <div class="combo-missing-note">${missMsg}</div>
          `;
        } else {
          const isSameActive = ec.is_same_active_battle === true || ec.is_same_battle === true;
          const btnLabel = isSameActive ? "Добить комбо" : "Выполнить комбо";
          actionHtml = `<button type="button" class="btn btn-primary btn-sm btn-combo-execute" data-boss-id="${it.boss_id}" data-cmode="${escapeHtml(it.combo_mode)}" data-cost="${Number(it.cost_rubles || 0)}">${btnLabel}</button>`;
        }
      }

      return `
        <div class="card combo-item-card">
          <div class="combo-item-head">
            <div class="combo-boss-info">
              <strong>${escapeHtml(it.boss_name)}</strong>
              <span class="combo-mode-badge combo-mode-${escapeHtml(it.combo_mode)}">${escapeHtml(modeTitle)}</span>
              ${hitsBadge}
              ${_renderComboTrustBadge(it)}
              ${timeMsk}
            </div>
            <div class="combo-item-action">${actionHtml}</div>
          </div>
          <div class="combo-item-body">
            <div class="combo-col">
              ${stepsColHtml}
            </div>
            <div class="combo-col">
              <div class="combo-col-label">Награда за комбо</div>
              <div class="combo-rewards-wrap">${_renderComboRewardsHtml(it.rewards)}</div>
            </div>
            <div class="combo-col">
              ${_renderComboCostHtml(it)}
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".combo-reward-tattoo-btn").forEach((tBtn) => {
    tBtn.addEventListener("click", () => {
      const sId = tBtn.getAttribute("data-set-id") || null;
      const sName = tBtn.getAttribute("data-set-name") || "";
      if (typeof openItemPreviewModal === "function") {
        openItemPreviewModal({
          mode: "set",
          type: "tattoo",
          setId: sId,
          name: sName,
          setName: sName,
        });
      }
    });
  });

  function _setAllComboButtonsLocked(locked, activeBtn) {
    container.querySelectorAll(".btn-combo-execute").forEach((otherBtn) => {
      if (!otherBtn.dataset) otherBtn.dataset = {};
      otherBtn.disabled = Boolean(locked);
      if (locked) {
        if (otherBtn === activeBtn) {
          otherBtn.textContent = "Выполняется...";
        } else {
          otherBtn.dataset.prevText = otherBtn.textContent;
          otherBtn.textContent = "Идет запуск...";
        }
      } else if (otherBtn !== activeBtn && otherBtn.dataset.prevText) {
        otherBtn.textContent = otherBtn.dataset.prevText;
      }
    });
  }

  function _buildComboConfirmDetailsHtml(item, cmode, cost, isConflict) {
    const bossTitle = escapeHtml(item?.boss_name ? `${item.boss_name} · ${COMBO_MODE_NAMES_RU[cmode] || cmode}` : (COMBO_MODE_NAMES_RU[cmode] || cmode));
    const ecObj = (item && item.execution_check && typeof item.execution_check === "object") ? item.execution_check : {};
    const pc = (item && item.personal_cost && typeof item.personal_cost === "object") ? item.personal_cost : ecObj.personal_cost;
    const usePc = pc && pc.available === true;
    const rub = usePc ? Number(pc.personal_rubles || 0) : Number(cost || 0);
    const saved = usePc ? Number(pc.saved_rubles || 0) : 0;
    const savedHtml = saved > 0 ? ` <span class="combo-saved-badge">-${saved} руб.</span>` : "";

    const chips = [];
    if (usePc) {
      const ts = pc.weapons_to_spend || {};
      if (Number(ts.poison || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("poison", "Яд")}<span>Яд x${Number(ts.poison)}</span></span>`);
      if (Number(ts.gunshot || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("gunshot", "Самопал")}<span>Самопал x${Number(ts.gunshot)}</span></span>`);
      if (Number(ts.knife || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("knife", "Финка")}<span>Финка x${Number(ts.knife)}</span></span>`);
      if (Number(pc.melee_resets || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboMeleeResetSvg()}<span>Сброс КД x${Number(pc.melee_resets)}</span></span>`);
    } else {
      const bd = item?.cost_breakdown || {};
      if (Number(bd.poison_count || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("poison", "Яд")}<span>Яд x${Number(bd.poison_count)}</span></span>`);
      if (Number(bd.gunshot_count || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("gunshot", "Самопал")}<span>Самопал x${Number(bd.gunshot_count)}</span></span>`);
      if (Number(bd.knife_count || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboIconHtml("knife", "Финка")}<span>Финка x${Number(bd.knife_count)}</span></span>`);
      if (Number(bd.melee_resets_count || 0) > 0) chips.push(`<span class="combo-cost-chip">${_comboMeleeResetSvg()}<span>Сброс КД x${Number(bd.melee_resets_count)}</span></span>`);
    }
    const conflictHtml = isConflict ? '<div class="combo-confirm-conflict">В чате есть расхождение по комбинации</div>' : "";
    return `
      <div class="combo-confirm-details">
        <div class="combo-confirm-title-line">${bossTitle}</div>
        <div class="combo-confirm-cost-line">Твои затраты: <strong>${rub}</strong> ${_comboIconHtml("rubles", "руб.")}${savedHtml}</div>
        ${chips.length ? `<div class="combo-confirm-chips">${chips.join("")}</div>` : ""}
        ${conflictHtml}
      </div>
    `;
  }

  container.querySelectorAll(".btn-combo-execute").forEach((btn) => {
    if (_comboExecuting) {
      btn.disabled = true;
      const curKey = `${btn.getAttribute("data-boss-id")}:${btn.getAttribute("data-cmode")}`;
      btn.textContent = curKey === _comboExecutingKey ? "Выполняется..." : "Идет запуск...";
    }
    btn.addEventListener("click", async () => {
      if (_comboExecuting) return;
      const bossId = Number(btn.getAttribute("data-boss-id"));
      const cmode = btn.getAttribute("data-cmode");
      const cost = Number(btn.getAttribute("data-cost") || 0);
      const item = (_comboDailyItems || []).find((x) => Number(x.boss_id) === bossId && x.combo_mode === cmode);
      const ec = (item && item.execution_check && typeof item.execution_check === "object") ? item.execution_check : {};

      if (ec.blocking_reason && ec.blocking_reason !== "conflict_warning") {
        showToast(ec.blocking_message || "Выполнение комбо сейчас недоступно", "warning");
        return;
      }

      const resets = Number(item?.cost_breakdown?.melee_resets_count || 0);
      const isConflict = String(item?.verification_status || "") === "conflict";
      const allowPaidResets = resets > 0;
      let suppressConfirm = false;

      const needConfirm = isConflict || !_isComboConfirmSkipped();
      if (needConfirm && typeof showInAppConfirm === "function") {
        const ans = await showInAppConfirm({
          title: "Подтверждение",
          message: "Начать новый бой?",
          subtitleHtml: _buildComboConfirmDetailsHtml(item, cmode, cost, isConflict),
          confirmText: "Начать бой",
          cancelText: "Отмена",
          showDontAskCheckbox: !isConflict,
          dontAskLabel: "Больше не показывать это уведомление",
        });
        if (!ans || !ans.confirmed) return;
        if (ans.dontAsk) {
          suppressConfirm = true;
          if (!_comboUserContext) _comboUserContext = { account_id: 1, skip_combo_confirm: true };
          else _comboUserContext.skip_combo_confirm = true;
          _saveLocalComboConfirmSkip(true);
        }
      }
      _comboExecuting = true;
      _comboExecutingKey = `${bossId}:${cmode}`;
      _setAllComboButtonsLocked(true, btn);
      try {
        const res = await apiFetch("/combo/execute", {
          method: "POST",
          body: JSON.stringify({
            boss_id: bossId,
            combo_mode: cmode,
            fight_mode: "pacansky",
            allow_paid_resets: allowPaidResets,
            suppress_confirm: suppressConfirm,
          }),
        });
        if (res && res.success) {
          showToast(`Комбо выполнено (${res.executed_steps || 0} шагов)`, "success");
          await loadComboDaily();
          if (typeof loadBoss === "function") loadBoss(true);
        } else if (typeof showActionFeedbackToast === "function") {
          showActionFeedbackToast(res, "Не удалось выполнить комбо");
        } else {
          const msg = (res && (res.message || res.error || res.detail)) || "Не удалось выполнить комбо";
          showToast(msg, "info");
        }
      } catch (e) {
        showToast((e && e.message) || "Ошибка выполнения комбо", "error");
      } finally {
        _comboExecuting = false;
        _comboExecutingKey = "";
        _setAllComboButtonsLocked(false, btn);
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

async function loadComboDaily(opts) {
  const isAutoRetry = Boolean(opts && opts.isAutoRetry);
  if (!isAutoRetry) {
    _clearComboAutoRetry();
    _comboAutoRetryCount = 0;
  }
  const reqId = ++_comboLoadRequestId;
  const container = document.getElementById("combo-daily-list");
  if (container && !_comboDailyItems.length) {
    container.innerHTML = '<div class="card" style="text-align:center;color:var(--muted-foreground);">Загрузка комбо...</div>';
  }
  try {
    const res = await apiFetch("/combo/daily");
    if (reqId !== _comboLoadRequestId) return;
    if (!res || res.success === false || !Array.isArray(res.items)) {
      throw new Error((res && (res.error || res.detail)) || "Некорректный ответ сервера");
    }
    _comboDailyItems = res.items;
    _comboDayMsk = res.day_msk || "";
    _comboResetSeconds = Number(res.seconds_until_reset || 0);
    if (res.user_context && typeof res.user_context === "object") {
      _comboUserContext = { ..._comboUserContext, ...res.user_context };
      if (_comboUserContext.skip_combo_confirm === true) _saveLocalComboConfirmSkip(true);
    }
    const titleEl = document.getElementById("combo-day-title");
    if (titleEl) titleEl.textContent = _formatComboDayTitle(_comboDayMsk);
    _startComboResetCountdown();
    renderComboDailyList();
    _applyAutoComboFeatureVisibility();
    if (_isAutoComboFeatureEnabled() && !_acBosses.length && typeof apiFetch === "function") {
      loadAutoComboSettings();
    }
    if (_comboUserContext && _comboUserContext.context_ready === false) {
      _scheduleComboContextAutoRetry();
    } else {
      _clearComboAutoRetry();
      _comboAutoRetryCount = 0;
    }
  } catch (e) {
    if (reqId !== _comboLoadRequestId) return;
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
  _clearComboAutoRetry();
  _comboAutoRetryCount = 0;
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
    if (res.user_context && typeof res.user_context === "object") {
      _comboUserContext = { ..._comboUserContext, ...res.user_context };
      if (_comboUserContext.skip_combo_confirm === true) _saveLocalComboConfirmSkip(true);
    }
    const titleEl = document.getElementById("combo-day-title");
    if (titleEl) titleEl.textContent = _formatComboDayTitle(_comboDayMsk);
    _startComboResetCountdown();
    renderComboDailyList();
    _applyAutoComboFeatureVisibility();
    if (_isAutoComboFeatureEnabled() && !_acBosses.length && typeof apiFetch === "function") {
      loadAutoComboSettings();
    }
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
  document.querySelectorAll(".nav-item[data-sec]").forEach((nav) => {
    nav.addEventListener("click", () => {
      if (nav.getAttribute("data-sec") !== "combo") {
        _clearComboAutoRetry();
      } else {
        _applyAutoComboFeatureVisibility();
        if (_comboActiveSubtab === "auto" && _isAutoComboFeatureEnabled()) {
          loadAutoComboSettings();
        }
      }
    });
  });
  _applyAutoComboFeatureVisibility();

  document.querySelectorAll(".combo-subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-combotab") || "daily";
      switchComboSubtab(tab);
    });
  });
  document.getElementById("ac-enabled")?.addEventListener("change", (e) => {
    _acDraft.enabled = Boolean(e.target.checked);
    _updateAutoComboTabBadge();
    scheduleAutoComboSave({ delayMs: 0, immediate: true });
  });
  const rubInput = document.getElementById("ac-max-rubles");
  rubInput?.addEventListener("input", (e) => {
    const raw = String(e.target.value || "").trim();
    _acDraft.max_rubles_per_combo = raw === "" ? null : Math.max(0, parseInt(raw, 10) || 0);
    scheduleAutoComboSave({ delayMs: 400 });
  });
  rubInput?.addEventListener("change", (e) => {
    const raw = String(e.target.value || "").trim();
    _acDraft.max_rubles_per_combo = raw === "" ? null : Math.max(0, parseInt(raw, 10) || 0);
    scheduleAutoComboSave({ delayMs: 0, immediate: true });
  });
  rubInput?.addEventListener("blur", () => {
    if (_acSaveTimer) {
      scheduleAutoComboSave({ delayMs: 0, immediate: true });
    }
  });
  document.getElementById("ac-allow-weapons")?.addEventListener("change", (e) => {
    _acDraft.allow_auto_buy_weapons = Boolean(e.target.checked);
    scheduleAutoComboSave({ delayMs: 0, immediate: true });
  });
  document.getElementById("ac-allow-keys")?.addEventListener("change", (e) => {
    _acDraft.allow_auto_buy_keys = Boolean(e.target.checked);
    scheduleAutoComboSave({ delayMs: 0, immediate: true });
  });
  document.getElementById("ac-search-input")?.addEventListener("input", (e) => {
    _acSearchQuery = e.target.value || "";
    renderAutoComboBossList();
  });
  document.querySelectorAll("#ac-filter-pills .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#ac-filter-pills .filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      _acFilter = pill.getAttribute("data-acfilter") || "all";
      renderAutoComboBossList();
    });
  });
}

// ============================================================================
// SUBTAB: АВТО-КОМБО
// ============================================================================
let _comboActiveSubtab = "daily";
let _acBosses = [];
let _acDraft = {
  enabled: false,
  max_rubles_per_combo: null,
  allow_auto_buy_weapons: true,
  allow_auto_buy_keys: false,
  quotasByBoss: {},
};
let _acDirty = false;
let _acSearchQuery = "";
let _acFilter = "all";
let _acSaving = false;
let _acSaveTimer = null;
let _acPendingSave = null;
let _acStatusTimer = null;
let _acConfirmedSnapshot = null;
let _acLastAccountKey = null;

const _AC_MODE_LABELS = {
  pacansky: "Пацанский",
  blotnoy: "Блатной",
  avtoritetny: "Авторитетный",
  vorovskoy: "Воровской",
  odin: "В одного",
};

const _AC_STATUS_META = {
  waiting_solution: { label: "Ждет разгадку", cls: "ac-status--wait" },
  ready: { label: "Готово к запуску", cls: "ac-status--ready" },
  in_progress: { label: "Выполняется", cls: "ac-status--progress" },
  paused_waiting_fix: { label: "Пауза - ждем исправление", cls: "ac-status--paused" },
  done: { label: "Выполнено", cls: "ac-status--done" },
  insufficient_resources: { label: "Не хватает ресурсов", cls: "ac-status--warn" },
};

function _resolveClientBossStatus(b, q, doneMap) {
  const modes = ["pacansky", "blotnoy", "avtoritetny"];
  const activeModes = modes.filter((m) => Number(q[m] || 0) > 0);
  if (activeModes.length === 0) {
    if (b.status === "in_progress" || b.status === "paused_waiting_fix") return b.status;
    return "idle";
  }
  const allClosed = activeModes.every((m) => Number(doneMap[m] || 0) >= Number(q[m] || 0));
  if (allClosed) return "done";
  if (b.status === "paused_waiting_fix" || b.status === "insufficient_resources" || b.status === "waiting_solution" || b.status === "ready") {
    return b.status;
  }
  return "in_progress";
}

function _getAcAccountKey() {
  try {
    if (typeof currentAccountId !== "undefined" && currentAccountId) return String(currentAccountId);
    if (typeof window !== "undefined" && (window.currentAccountId || window.activeAccountId)) {
      return String(window.currentAccountId || window.activeAccountId);
    }
  } catch (_) {}
  return "1";
}

function _setAcSaveStatus(text, tone = "") {
  const el = document.getElementById("ac-save-status");
  if (!el) return;
  if (_acStatusTimer) {
    clearTimeout(_acStatusTimer);
    _acStatusTimer = null;
  }
  el.textContent = text || "";
  el.classList.remove("is-saving", "is-saved", "is-error");
  if (tone) el.classList.add(`is-${tone}`);
  if (tone === "saved") {
    _acStatusTimer = setTimeout(() => {
      el.textContent = "";
      el.classList.remove("is-saved");
    }, 1800);
  }
}

function _markAcDirty(flag) {
  _acDirty = Boolean(flag);
}

function _updateAutoComboTabBadge() {
  const badge = document.getElementById("combo-auto-tab-badge");
  if (!badge) return;
  const activeCount = Object.values(_acDraft.quotasByBoss || {}).filter(
    (q) => (Number(q.pacansky || 0) + Number(q.blotnoy || 0) + Number(q.avtoritetny || 0)) > 0
  ).length;
  if (_acDraft.enabled) {
    badge.textContent = activeCount > 0 ? `ВКЛ · ${activeCount}` : "ВКЛ";
    badge.classList.add("is-on");
  } else {
    badge.textContent = "ВЫКЛ";
    badge.classList.remove("is-on");
  }
}

function _isAutoComboFeatureEnabled() {
  return typeof isFeatureEnabled === "function" && Boolean(isFeatureEnabled("auto_combo"));
}

function _applyAutoComboFeatureVisibility() {
  if (typeof document === "undefined") return;
  const allowed = _isAutoComboFeatureEnabled();
  const autoTabBtn = typeof document.querySelector === "function"
    ? document.querySelector('.combo-subtab-btn[data-combotab="auto"]')
    : null;
  if (autoTabBtn) {
    autoTabBtn.style.display = allowed ? "" : "none";
  }
  if (!allowed && _comboActiveSubtab === "auto") {
    switchComboSubtab("daily");
  }
}

function switchComboSubtab(tab) {
  const allowed = _isAutoComboFeatureEnabled();
  _comboActiveSubtab = (tab === "auto" && allowed) ? "auto" : "daily";
  document.querySelectorAll(".combo-subtab-btn").forEach((btn) => {
    btn.classList.toggle("active", (btn.getAttribute("data-combotab") || "daily") === _comboActiveSubtab);
  });
  const dailyPane = document.getElementById("combo-subpane-daily");
  const autoPane = document.getElementById("combo-subpane-auto");
  if (dailyPane) dailyPane.style.display = _comboActiveSubtab === "daily" ? "" : "none";
  if (autoPane) autoPane.style.display = (_comboActiveSubtab === "auto" && allowed) ? "" : "none";
  if (_comboActiveSubtab === "auto" && allowed) {
    loadAutoComboSettings();
  }
}

function _applyAutoComboResponse(res) {
  _acDraft.enabled = Boolean(res.enabled);
  _acDraft.max_rubles_per_combo = res.max_rubles_per_combo !== null && res.max_rubles_per_combo !== undefined
    ? Number(res.max_rubles_per_combo)
    : null;
  _acDraft.allow_auto_buy_weapons = res.allow_auto_buy_weapons !== false;
  _acDraft.allow_auto_buy_keys = Boolean(res.allow_auto_buy_keys);
  _acDraft.quotasByBoss = {};
  _acBosses = Array.isArray(res.bosses) ? res.bosses : [];
  _acBosses.forEach((b) => {
    const q = b.quotas || {};
    _acDraft.quotasByBoss[String(b.boss_id)] = {
      pacansky: Math.max(0, Number(q.pacansky || 0)),
      blotnoy: Math.max(0, Number(q.blotnoy || 0)),
      avtoritetny: Math.max(0, Number(q.avtoritetny || 0)),
    };
  });

  const enEl = document.getElementById("ac-enabled");
  const rubEl = document.getElementById("ac-max-rubles");
  const weapEl = document.getElementById("ac-allow-weapons");
  const keysEl = document.getElementById("ac-allow-keys");
  if (enEl) enEl.checked = _acDraft.enabled;
  if (rubEl) rubEl.value = _acDraft.max_rubles_per_combo !== null ? String(_acDraft.max_rubles_per_combo) : "";
  if (weapEl) weapEl.checked = _acDraft.allow_auto_buy_weapons;
  if (keysEl) keysEl.checked = _acDraft.allow_auto_buy_keys;

  _markAcDirty(false);
  _updateAutoComboTabBadge();
  renderAutoComboBossList();
}

async function loadAutoComboSettings() {
  if (!_isAutoComboFeatureEnabled()) {
    _applyAutoComboFeatureVisibility();
    return;
  }
  const accKey = _getAcAccountKey();
  if (_acLastAccountKey !== null && _acLastAccountKey !== accKey) {
    if (_acSaveTimer) {
      clearTimeout(_acSaveTimer);
      _acSaveTimer = null;
    }
    _acPendingSave = null;
    _acConfirmedSnapshot = null;
  }
  _acLastAccountKey = accKey;
  const listEl = document.getElementById("ac-boss-list");
  try {
    const res = await apiFetch("/combo/auto-settings");
    if (res && res.success && _getAcAccountKey() === accKey) {
      _acConfirmedSnapshot = JSON.parse(JSON.stringify(res));
      _applyAutoComboResponse(res);
    }
  } catch (e) {
    if (listEl && !_acBosses.length) {
      listEl.innerHTML = `<div class="card" style="color:var(--destructive,#ef4444);">Не удалось загрузить настройки Авто-комбо</div>`;
    }
  }
}

function _buildAutoComboPayload() {
  const targets = [];
  Object.keys(_acDraft.quotasByBoss || {}).forEach((bidStr) => {
    const q = _acDraft.quotasByBoss[bidStr];
    const sum = Number(q.pacansky || 0) + Number(q.blotnoy || 0) + Number(q.avtoritetny || 0);
    if (sum > 0) {
      targets.push({
        boss_id: Number(bidStr),
        quotas: {
          pacansky: Number(q.pacansky || 0),
          blotnoy: Number(q.blotnoy || 0),
          avtoritetny: Number(q.avtoritetny || 0),
        },
      });
    }
  });
  return {
    enabled: _acDraft.enabled,
    max_rubles_per_combo: _acDraft.max_rubles_per_combo,
    allow_auto_buy_weapons: _acDraft.allow_auto_buy_weapons,
    allow_auto_buy_keys: _acDraft.allow_auto_buy_keys,
    targets,
  };
}

function scheduleAutoComboSave(opts = {}) {
  if (!_isAutoComboFeatureEnabled()) return;
  const accKey = _getAcAccountKey();
  if (_acLastAccountKey !== null && _acLastAccountKey !== accKey) {
    if (_acSaveTimer) {
      clearTimeout(_acSaveTimer);
      _acSaveTimer = null;
    }
    _acPendingSave = null;
  }
  _acLastAccountKey = accKey;
  _markAcDirty(true);
  if (_acSaveTimer) {
    clearTimeout(_acSaveTimer);
    _acSaveTimer = null;
  }
  const delayMs = opts.immediate ? 0 : Math.max(0, Number(opts.delayMs ?? 180));
  const run = () => {
    _acSaveTimer = null;
    _flushAutoComboSave(accKey, _buildAutoComboPayload());
  };
  if (delayMs === 0) {
    run();
  } else {
    _acSaveTimer = setTimeout(run, delayMs);
  }
}

async function _flushAutoComboSave(targetAccKey, payload) {
  if (!_isAutoComboFeatureEnabled()) return;
  if (targetAccKey !== _getAcAccountKey()) return;
  if (_acSaving) {
    _acPendingSave = { accountId: targetAccKey, payload };
    return;
  }
  _acSaving = true;
  _setAcSaveStatus("Сохранение...", "saving");
  try {
    const res = await apiFetch("/combo/auto-settings", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (res && res.success && targetAccKey === _getAcAccountKey()) {
      _acConfirmedSnapshot = JSON.parse(JSON.stringify(res));
      if (!_acPendingSave) {
        _applyAutoComboResponse(res);
      }
      _setAcSaveStatus("Сохранено", "saved");
    }
  } catch (e) {
    _setAcSaveStatus("Ошибка", "error");
    if (typeof showToast === "function") showToast((e && e.message) || "Ошибка сохранения Авто-комбо", "error");
    if (_acConfirmedSnapshot && !_acPendingSave && targetAccKey === _getAcAccountKey()) {
      _applyAutoComboResponse(_acConfirmedSnapshot);
    }
  } finally {
    _acSaving = false;
    if (_acPendingSave) {
      const next = _acPendingSave;
      _acPendingSave = null;
      if (next.accountId === _getAcAccountKey()) {
        await _flushAutoComboSave(next.accountId, next.payload);
      }
    }
  }
}

async function saveAutoComboSettings() {
  return _flushAutoComboSave(_getAcAccountKey(), _buildAutoComboPayload());
}

function _formatBattleModeBadgeText(b) {
  const mLabel = _AC_MODE_LABELS[b.resolved_battle_mode] || "Авторитетный";
  if (b.battle_mode_source === "preset") return `Бой: ${mLabel} (пресет)`;
  if (b.battle_mode_source === "auto_attack") return `Бой: ${mLabel} (автоатака)`;
  return `Бой: ${mLabel}`;
}

function _stepAutoComboQuota(bossId, modeKey, delta, dailyLimit) {
  const key = String(bossId);
  if (!_acDraft.quotasByBoss[key]) {
    _acDraft.quotasByBoss[key] = { pacansky: 0, blotnoy: 0, avtoritetny: 0 };
  }
  const q = _acDraft.quotasByBoss[key];
  const sum = Number(q.pacansky || 0) + Number(q.blotnoy || 0) + Number(q.avtoritetny || 0);
  const cur = Number(q[modeKey] || 0);
  if (delta > 0 && sum >= dailyLimit) return;
  if (delta < 0 && cur <= 0) return;
  q[modeKey] = Math.max(0, cur + delta);
  _updateAutoComboTabBadge();
  renderAutoComboBossList();
  scheduleAutoComboSave({ delayMs: 200 });
}

function renderAutoComboBossList() {
  const listEl = document.getElementById("ac-boss-list");
  if (!listEl) return;
  const qLower = (_acSearchQuery || "").trim().toLowerCase();

  const filtered = _acBosses.filter((b) => {
    const nameMatch = !qLower || String(b.name || "").toLowerCase().includes(qLower);
    if (!nameMatch) return false;
    const draftQ = _acDraft.quotasByBoss[String(b.boss_id)] || { pacansky: 0, blotnoy: 0, avtoritetny: 0 };
    const sumQ = Number(draftQ.pacansky || 0) + Number(draftQ.blotnoy || 0) + Number(draftQ.avtoritetny || 0);
    if (_acFilter === "selected") return sumQ > 0;
    if (_acFilter.startsWith("cat:")) {
      return String(b.category_id) === _acFilter.slice(4);
    }
    return true;
  });

  if (!filtered.length) {
    listEl.innerHTML = `<div class="card" style="text-align:center;color:var(--muted-foreground);">Нет боссов по выбранному фильтру</div>`;
    return;
  }

  listEl.innerHTML = filtered.map((b) => {
    const bid = Number(b.boss_id);
    const dLim = Math.max(1, Number(b.daily_limit || 7));
    const q = _acDraft.quotasByBoss[String(bid)] || { pacansky: 0, blotnoy: 0, avtoritetny: 0 };
    const sumQ = Number(q.pacansky || 0) + Number(q.blotnoy || 0) + Number(q.avtoritetny || 0);
    const doneMap = b.done_today || {};
    const doneSum = Number(doneMap.pacansky || 0) + Number(doneMap.blotnoy || 0) + Number(doneMap.avtoritetny || 0);
    const effectiveStatus = _resolveClientBossStatus(b, q, doneMap);
    const stMeta = _AC_STATUS_META[effectiveStatus] || null;
    const modeBadge = _formatBattleModeBadgeText(b);

    const steppersHtml = [
      ["pacansky", "Пацанский"],
      ["blotnoy", "Блатной"],
      ["avtoritetny", "Авторитетный"],
    ].map(([mKey, mTitle]) => {
      const val = Number(q[mKey] || 0);
      const doneM = Number(doneMap[mKey] || 0);
      return `
        <div class="ac-stepper-item">
          <span class="ac-stepper-label">${mTitle}${val > 0 ? ` (${doneM}/${val})` : ""}</span>
          <div class="ac-stepper-controls">
            <button type="button" class="ac-step-btn" data-bid="${bid}" data-mode="${mKey}" data-delta="-1" data-limit="${dLim}" ${val <= 0 ? "disabled" : ""}>-</button>
            <span class="ac-step-val">${val}</span>
            <button type="button" class="ac-step-btn" data-bid="${bid}" data-mode="${mKey}" data-delta="1" data-limit="${dLim}" ${sumQ >= dLim ? "disabled" : ""}>+</button>
          </div>
        </div>
      `;
    }).join("");

    return `
      <div class="card ac-boss-card ${sumQ > 0 ? "is-selected" : ""}">
        <div class="ac-boss-top">
          <div class="ac-boss-title-wrap">
            <div class="ac-boss-name">${escapeHtml(b.name || `Босс #${bid}`)}</div>
            <div class="ac-boss-meta">${escapeHtml(b.category || "")} · Лимит: ${dLim}</div>
          </div>
          <div class="ac-boss-badges">
            <span class="ac-battle-mode-badge">${escapeHtml(modeBadge)}</span>
            <span class="ac-quota-pill ${sumQ > 0 ? "is-active" : ""}">Квота: ${sumQ} / ${dLim}</span>
            ${stMeta && (sumQ > 0 || b.status === "in_progress" || b.status === "paused_waiting_fix") ? `<span class="ac-status-badge ${stMeta.cls}">${escapeHtml(stMeta.label)}</span>` : ""}
          </div>
        </div>
        <div class="ac-steppers-grid">${steppersHtml}</div>
        ${sumQ > 0 ? `<div class="ac-boss-progress">Выполнено сегодня: <b>${doneSum} / ${sumQ}</b></div>` : ""}
      </div>
    `;
  }).join("");

  listEl.querySelectorAll(".ac-step-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const bid = Number(btn.getAttribute("data-bid"));
      const mKey = btn.getAttribute("data-mode");
      const delta = Number(btn.getAttribute("data-delta"));
      const lim = Number(btn.getAttribute("data-limit") || 7);
      _stepAutoComboQuota(bid, mKey, delta, lim);
    });
  });
}

async function refreshAutoComboProgress() {
  if (!_isAutoComboFeatureEnabled()) return;
  if (_acDirty || _acPendingSave || _acSaveTimer !== null) return;
  await loadAutoComboSettings();
}

if (typeof window !== "undefined") {
  window.refreshAutoComboProgress = refreshAutoComboProgress;
  if (!window._acAutoSyncTimer) {
    window._acAutoSyncTimer = setInterval(() => {
      if (typeof document === "undefined" || document.visibilityState !== "visible") return;
      const bossesSec = document.getElementById("sec-bosses");
      const comboView = document.getElementById("bosses-subview-combo");
      if (bossesSec && bossesSec.classList.contains("active") && comboView && comboView.classList.contains("active")) {
        refreshAutoComboProgress();
      }
    }, 25000);
  }
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _bindComboControls);
  } else {
    _bindComboControls();
  }
}

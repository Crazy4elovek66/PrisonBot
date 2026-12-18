// ============================================================================
// POKER, FARTOVY, WHEEL OF FORTUNE & ZARUBY
// ============================================================================

const FARTOVY_REGEN_INTERVAL_SEC = 5760;
let _fartovyNextMatchAtMs = null;
let _fartovyCurrentGreen = 0;
let _fartovyCapGreen = 15;
let _fartovyCountdownTimer = null;
let _fartovyZeroSyncAtMs = 0;

function formatGreenMatchTimer(secondsLeft) {
  const s = Math.max(0, Math.floor(Number(secondsLeft) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return `(+1 через ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")})`;
}

function updateFartovyCountdownDom() {
  const homeTimerEl = document.getElementById("home-fartovy-green-timer");
  const secTimerEl = document.getElementById("fartovy-regen-timer");
  if (_fartovyCurrentGreen >= _fartovyCapGreen) {
    setTextIfChanged(homeTimerEl, "Максимум");
    setTextIfChanged(secTimerEl, "Максимум (15/15)");
    return;
  }
  if (!_fartovyNextMatchAtMs) {
    setTextIfChanged(homeTimerEl, "Зелёные спички");
    setTextIfChanged(secTimerEl, "Ожидание...");
    return;
  }
  const nowMs = typeof getSyncedNowMs === "function" ? getSyncedNowMs() : Date.now();
  let leftSec = Math.floor((_fartovyNextMatchAtMs - nowMs) / 1000);
  if (leftSec <= 0) {
    _fartovyCurrentGreen = Math.min(_fartovyCapGreen, _fartovyCurrentGreen + 1);
    setTextIfChanged(document.getElementById("home-fartovy-green"), `${_fartovyCurrentGreen}/${_fartovyCapGreen}`);
    if (_fartovyCurrentGreen < _fartovyCapGreen) {
      _fartovyNextMatchAtMs = nowMs + FARTOVY_REGEN_INTERVAL_SEC * 1000;
      leftSec = FARTOVY_REGEN_INTERVAL_SEC;
    } else {
      _fartovyNextMatchAtMs = null;
      setTextIfChanged(homeTimerEl, "Максимум");
      setTextIfChanged(secTimerEl, "Максимум (15/15)");
    }
    if (Date.now() - _fartovyZeroSyncAtMs > 2500) {
      _fartovyZeroSyncAtMs = Date.now();
      if (typeof loadProfile === "function") {
        Promise.resolve(loadProfile({ force: true })).catch(() => { });
      }
    }
    if (_fartovyCurrentGreen >= _fartovyCapGreen) return;
  }
  const formatted = formatGreenMatchTimer(leftSec);
  setTextIfChanged(homeTimerEl, formatted);
  setTextIfChanged(secTimerEl, formatted);
}

function startFartovyCountdownTimer() {
  // Обслуживается единым глобальным 1-секундным тикером tickAllTimers()
  updateFartovyCountdownDom();
}

function renderHomeGameResources(res) {
  if (!res || typeof res !== "object") return;
  if (res.poker_chips !== undefined) {
    setTextIfChanged(document.getElementById("home-poker-chips"), Number(res.poker_chips || 0));
  }
  if (res.fartovy_green !== undefined || res.fartovy_cap !== undefined) {
    _fartovyCurrentGreen = Number(res.fartovy_green ?? _fartovyCurrentGreen);
    _fartovyCapGreen = Number(res.fartovy_cap ?? _fartovyCapGreen ?? 15) || 15;
    setTextIfChanged(document.getElementById("home-fartovy-green"), `${_fartovyCurrentGreen}/${_fartovyCapGreen}`);
  }
  if (res.next_green_match_at) {
    const parsed = Date.parse(res.next_green_match_at);
    if (!Number.isNaN(parsed)) _fartovyNextMatchAtMs = parsed;
  } else if (res.energy_ts_utc && _fartovyCurrentGreen < _fartovyCapGreen) {
    const baseMs = Date.parse(res.energy_ts_utc);
    if (!Number.isNaN(baseMs)) _fartovyNextMatchAtMs = baseMs + FARTOVY_REGEN_INTERVAL_SEC * 1000;
  }
  if (res.fartovy_red !== undefined) {
    setTextIfChanged(document.getElementById("home-fartovy-red"), Number(res.fartovy_red || 0));
  }
  if (res.wheel_tickets !== undefined) {
    setTextIfChanged(document.getElementById("home-wheel-tickets"), Number(res.wheel_tickets || 0));
  }
  updateFartovyCountdownDom();
  startFartovyCountdownTimer();
}

function renderRoutineGameBadges(res) {
  if (!res || typeof res !== "object") return;
  if (res.poker_chips !== undefined) {
    setTextIfChanged(document.getElementById("routine-poker-status"), `Фишки: ${Number(res.poker_chips || 0)} | Ур. ${Number(res.poker_level || 0)}`);
  }
  if (res.fartovy_green !== undefined) {
    setTextIfChanged(document.getElementById("routine-fartovy-status"), `Спички: ${Number(res.fartovy_green || 0)}/${Number(res.fartovy_cap || 15)} | Фриспины: ${Number(res.fartovy_free_spins || 0)}`);
  }
  if (res.zaruby_completed !== undefined || res.zaruby_total !== undefined) {
    const comp = Number(res.zaruby_completed || 0);
    const total = Number(res.zaruby_total || 8) || 8;
    const pct = Math.round((comp / total) * 100);
    setTextIfChanged(document.getElementById("routine-zaruby-progress"), `Задания: ${comp}/${total} (${pct}%)`);
  }
}

function formatPokerCardLabel(card) {
  if (!card) return "?";
  if (typeof card === "string") return card;
  const ranks = { 11: "J", 12: "Q", 13: "K", 14: "A", 1: "A" };
  const suits = { spades: "", hearts: "", diamonds: "", clubs: "", S: "", H: "", D: "", C: "" };
  const r = ranks[card.rank] || card.rank || card.value || "?";
  const s = suits[card.suit] || card.suit || "";
  return `${r}${s}`;
}

function getProfileSoapBalance() {
  const pCur = (typeof playerProfile === "object" && playerProfile && playerProfile.currencies)
    ? playerProfile.currencies
    : (typeof liveSlices === "object" && liveSlices?.data?.profile?.currencies) || null;
  if (pCur && pCur.soap !== undefined && pCur.soap !== null) {
    const n = Number(pCur.soap);
    if (Number.isFinite(n)) return n;
  }
  const el = document.getElementById("cur-soap");
  if (el) {
    const raw = String(el.textContent || "").replace(/\s+/g, "").replace(/[^\d.-]/g, "");
    if (raw !== "" && raw !== "-") {
      const n = Number(raw);
      if (Number.isFinite(n)) return n;
    }
  }
  return null;
}

function updatePokerSoapButtonState(explicitSoap) {
  const soapBtn = document.getElementById("btn-poker-play-soap");
  if (!soapBtn) return;
  let soapVal = (explicitSoap !== undefined && explicitSoap !== null) ? Number(explicitSoap) : getProfileSoapBalance();
  if (!Number.isFinite(soapVal)) soapVal = null;
  const insufficient = soapVal === null || soapVal < 5;
  soapBtn.disabled = insufficient;
  soapBtn.title = insufficient ? "Недостаточно мыла для игры (нужно 5)" : "";
}

function renderPokerState(data) {
  if (!data) return;
  const st = data.state || data;
  setTextIfChanged(document.getElementById("poker-level"), Number(st.level || 0));
  setTextIfChanged(document.getElementById("poker-total-hands"), Number(st.totalHands || 0));
  setTextIfChanged(document.getElementById("poker-chips"), Number(st.chips || 0));
  setTextIfChanged(document.getElementById("poker-pink-matches"), Number(st.pinkMatches || 0));
  const limit = Number(st.entry?.soapDailyLimit || 25);
  setTextIfChanged(document.getElementById("poker-soap-used"), `${Number(st.soapPlaysUsedToday || 0)}/${limit}`);

  const guardEl = document.getElementById("poker-guard-banner");
  if (guardEl) {
    if (data.guard_tripped) {
      guardEl.style.display = "block";
      setTextIfChanged(guardEl, `Защита Покера активирована: ${data.guard_reason || "предотвращена платная трата"}`);
    } else {
      guardEl.style.display = "none";
    }
  }

  const cardsRow = document.getElementById("poker-cards-row");
  const handStatus = document.getElementById("poker-hand-status");
  const solverHint = document.getElementById("poker-solver-hint");
  const cards = st.hand?.cards || st.cards || [];
  if (cardsRow) {
    if (cards.length) {
      cardsRow.innerHTML = cards.map(c => `<div class="poker-card-chip">${escapeHtml(formatPokerCardLabel(c))}</div>`).join("");
      setTextIfChanged(handStatus, st.handActive ? "Активная раздача" : "Последняя рука");
    } else {
      cardsRow.innerHTML = `<span style="font-size:12px;color:var(--muted-foreground);">Нажмите «Сыграть за фишку», чтобы начать бесплатную партию</span>`;
      setTextIfChanged(handStatus, st.handActive ? "Активная раздача" : "Нет активной раздачи");
    }
  }
  if (solverHint) {
    setTextIfChanged(solverHint, Number(st.level || 0) >= 20 ? "Умный решатель обмена карт активен (уровень >= 20)" : "Обмен карт откроется на 20 уровне покера");
  }

  const freeBtn = document.getElementById("btn-poker-play-free");
  if (freeBtn) freeBtn.disabled = Number(st.chips || 0) < 1;
  updatePokerSoapButtonState();

  renderHomeGameResources({ poker_chips: Number(st.chips || 0), poker_level: Number(st.level || 0) });
  renderRoutineGameBadges({ poker_chips: Number(st.chips || 0), poker_level: Number(st.level || 0) });
}

async function loadPokerState() {
  try {
    const data = await apiFetch("/poker/state");
    if (data && data.success) renderPokerState(data);
  } catch (e) {
    console.warn("loadPokerState error:", e);
  }
}

function renderFartovyState(data) {
  if (!data) return;
  const st = data.parsed || data.state?.data?.state || data.state?.state || data.state || {};
  const green = Number(st.green_matches ?? st.slotsGrass ?? 0);
  const cap = Number(st.green_cap ?? st.energyRegenCap ?? 15) || 15;
  const red = Number(st.red_matches ?? st.slotsRed ?? 0);
  const freeSpins = Number(st.free_spins ?? st.freeSpins ?? 0);

  setTextIfChanged(document.getElementById("fartovy-level"), Number(st.level || 1));
  setTextIfChanged(document.getElementById("fartovy-bet"), Number(st.bet || 1));
  setTextIfChanged(document.getElementById("fartovy-green-matches"), `${green}/${cap}`);
  setTextIfChanged(document.getElementById("fartovy-red-matches"), red);
  setTextIfChanged(document.getElementById("fartovy-free-spins"), freeSpins);

  const guardEl = document.getElementById("fartovy-guard-banner");
  if (guardEl) {
    if (data.guard_tripped) {
      guardEl.style.display = "block";
      setTextIfChanged(guardEl, `Защита Фартового активирована: ${data.guard_reason || "предотвращена трата рублей"}`);
    } else {
      guardEl.style.display = "none";
    }
  }

  const bonusEl = document.getElementById("fartovy-bonus-banner");
  if (bonusEl) {
    if (st.bonus_active || st.bonusActive) {
      bonusEl.style.display = "block";
      setTextIfChanged(bonusEl, `Активен бонус Козёл! Осталось сундуков: ${Number(st.bonus_boxes_remaining ?? st.bonusBoxesRemaining ?? 0)}`);
    } else {
      bonusEl.style.display = "none";
    }
  }

  const spinBtn = document.getElementById("btn-fartovy-spin");
  if (spinBtn) spinBtn.disabled = green <= 0 && freeSpins <= 0;

  renderHomeGameResources({
    fartovy_green: green,
    fartovy_cap: cap,
    fartovy_red: red,
    fartovy_free_spins: freeSpins,
    next_green_match_at: st.next_green_match_at || null,
    energy_ts_utc: st.energyTsUtc || st.energy_ts_utc || null,
  });
  renderRoutineGameBadges({
    fartovy_green: green,
    fartovy_cap: cap,
    fartovy_free_spins: freeSpins,
  });
}

async function loadFartovyState() {
  try {
    const data = await apiFetch("/fartovy/state");
    if (data && data.success) renderFartovyState(data);
  } catch (e) {
    console.warn("loadFartovyState error:", e);
  }
}

function renderWheelState(data) {
  if (!data) return;
  const st = data.parsed || data.state || {};
  const tickets = Number(st.tickets || 0);
  const blue = Number(st.blue_matches ?? st.blueMatches ?? 0);
  setTextIfChanged(document.getElementById("wheel-level"), Number(st.wheel_level ?? st.wheelLevel ?? 1));
  setTextIfChanged(document.getElementById("wheel-xp"), `${Number(st.wheel_xp ?? st.wheelXp ?? 0)}/${Number(st.wheel_xp_to_next ?? st.wheelXpToNext ?? 100)}`);
  setTextIfChanged(document.getElementById("wheel-jackpot"), Number(st.jackpot_bank ?? st.jackpotBank ?? 0));
  setTextIfChanged(document.getElementById("wheel-tickets"), tickets);
  setTextIfChanged(document.getElementById("wheel-blue-matches"), blue);

  const winner = st.last_jackpot_winner || st.lastJackpotWinner;
  const winnerEl = document.getElementById("wheel-winner-info");
  if (winnerEl) {
    setTextIfChanged(winnerEl, winner && winner.name ? `Последний джекпот: ${winner.name} (${winner.amount || 0})` : "Джекпот ждёт победителя");
  }

  const tattooSet = st.tattoo_set || st.tattooSet;
  const tattooEl = document.getElementById("wheel-tattoo-set");
  if (tattooEl) {
    setTextIfChanged(tattooEl, tattooSet ? `Набор наколок: ${tattooSet.name || tattooSet.id || "доступен"}` : "");
  }

  const slotsEl = document.getElementById("wheel-slots-list");
  const slots = st.slots || [];
  if (slotsEl) {
    slotsEl.innerHTML = slots.map(s => `<div class="wheel-slot-pill">${escapeHtml(s.title || s.name || s.kind || "Сектор")} ${s.amount ? `(${s.amount})` : ""}</div>`).join("");
  }

  const spinBtn = document.getElementById("btn-wheel-spin");
  if (spinBtn) spinBtn.disabled = tickets < 1;

  renderHomeGameResources({ wheel_tickets: tickets });
}

async function loadWheelState() {
  try {
    const data = await apiFetch("/wheel/state");
    if (data && data.success) renderWheelState(data);
  } catch (e) {
    console.warn("loadWheelState error:", e);
  }
}

let _zarubySelectedTaskId = null;
let _zarubyLastState = null;
let _zarubyZeroRefetchAtMs = 0;

function _formatZarubyHMS(sec) {
  if (typeof formatCountdown === "function") return formatCountdown(sec);
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function _updateZarubyTimerTick() {
  const timerEl = document.getElementById("zaruby-timer");
  if (!timerEl || !_zarubyLastState || !_zarubyLastState.active || !_zarubyLastState.end_unix) {
    if (timerEl) timerEl.style.display = "none";
    return;
  }
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const left = Math.max(0, Number(_zarubyLastState.end_unix) - nowSec);
  timerEl.style.display = "inline-flex";
  const zarubyText = _formatZarubyHMS(left);
  if (typeof updateSplitFlapTimer === "function") {
    updateSplitFlapTimer(timerEl, "До конца", left, zarubyText);
  } else {
    setTextIfChanged(timerEl, zarubyText);
  }
  if (left <= 0 && (Date.now() - _zarubyZeroRefetchAtMs) > 15000 && typeof loadZarubyState === "function") {
    _zarubyZeroRefetchAtMs = Date.now();
    loadZarubyState();
  }
}

function _renderZarubySelectedDetail(task) {
  const detailEl = document.getElementById("zaruby-selected-detail");
  if (!detailEl) return;
  if (!task) {
    detailEl.innerHTML = `<div style="font-size:12px;color:var(--muted-foreground);">Выберите задание ниже для просмотра деталей</div>`;
    return;
  }
  const cur = Number(task.current ?? 0);
  const need = Math.max(1, Number(task.target ?? 1));
  const done = Boolean(task.completed || cur >= need);
  const pct = Math.min(100, Math.round((cur / need) * 100));
  const cls = task.classification || "unknown";
  const tag = cls === "safe_auto" ? "Авто" : cls === "skip_damage" ? "Урон (пропуск)" : cls === "skip_paid" ? "Платное (пропуск)" : cls === "skip_energy_conflict" ? "Энергия (пауза)" : "Ручное";
  const iconFile = task.icon || "zaruba_i_avtoritet.webp";
  const soapHint = (!done && Number(task.skip_soap_cost || 0) > 0) ? ` • Пропуск: ${task.skip_soap_cost} мыла` : "";

  detailEl.innerHTML = `
    <div style="display:flex;align-items:center;gap:10px;">
      <img src="${resolveAppAssetUrl(`/static/assets/icons/${iconFile}`)}" class="zaruby-task-tile-icon" alt="">
      <div style="flex:1;min-width:0;">
        <div style="font-size:13px;font-weight:700;color:#fff;line-height:1.3;">${escapeHtml(task.title || `Задание #${task.type || ""}`)}</div>
        <div style="font-size:11px;color:${done ? "#4ade80" : "#93c5fd"};margin-top:2px;">${done ? "Выполнено" : tag}${escapeHtml(soapHint)}</div>
      </div>
      <div style="font-size:12px;font-weight:700;color:#fbbf24;white-space:nowrap;">${formatNum(cur)} / ${formatNum(need)}</div>
    </div>
    <div class="zaruby-mini-bar" style="margin-top:8px;height:7px;">
      <div class="zaruby-mini-bar-fill" style="width:${pct}%;${done ? "background:#4ade80;" : ""}"></div>
    </div>
  `;
}

function renderZarubyState(data) {
  if (!data) return;
  // Поддержка нормализованного data.state (актуальный бэкенд) и legacy data.parsed
  const st = (data.state && typeof data.state.level !== "undefined") ? data.state : (data.parsed || data.state || {});
  _zarubyLastState = st;

  setTextIfChanged(document.getElementById("zaruby-level"), Number(st.level ?? st.progress?.level ?? 0));
  setTextIfChanged(document.getElementById("zaruby-signets"), Number(st.signets ?? st.balances?.signet ?? 0));
  setTextIfChanged(document.getElementById("zaruby-ore"), Number(st.ore_signet ?? st.balances?.ore_signet ?? 0));
  setTextIfChanged(document.getElementById("zaruby-reward-signets"), Number(st.reward_signet ?? 10));

  const isActive = Boolean(st.active);
  const banner = document.getElementById("zaruby-active-banner");
  const claimBtn = document.getElementById("btn-zaruby-claim");
  const startBtn = document.getElementById("btn-zaruby-start");
  const tasksList = document.getElementById("zaruby-tasks-list");
  const lbList = document.getElementById("zaruby-leaderboard-list");

  const tasks = Array.isArray(st.tasks) ? st.tasks : (Array.isArray(st.active?.tasks) ? st.active.tasks : []);
  const completed = Number(st.completed_count ?? tasks.filter(t => t.completed).length);
  const total = Number(st.total_count ?? (tasks.length || 8));
  const pct = Number.isFinite(Number(st.overall_pct)) ? Number(st.overall_pct) : Math.round((completed / Math.max(1, total)) * 100);
  setTextIfChanged(document.getElementById("zaruby-tasks-progress"), `${completed}/${total} (${pct}%)`);
  renderRoutineGameBadges({ zaruby_completed: completed, zaruby_total: total });

  if (banner) {
    if (isActive) {
      const modeTitle = st.tier_title || `режим ${st.mode || "?"}`;
      setTextIfChanged(banner, `Активная заруба: ${modeTitle} • Выполнено: ${completed}/${total} (${pct}%)`);
    } else {
      setTextIfChanged(banner, "Нет активной зарубы — выберите сложность и запустите");
    }
  }
  if (startBtn) startBtn.disabled = isActive;
  if (claimBtn) claimBtn.style.display = st.can_claim ? "inline-flex" : "none";

  _updateZarubyTimerTick();

  if (tasksList) {
    if (tasks.length) {
      if (!_zarubySelectedTaskId || !tasks.some(t => String(t.taskId) === String(_zarubySelectedTaskId))) {
        const firstPending = tasks.find(t => !t.completed && Number(t.current || 0) < Number(t.target || 1));
        _zarubySelectedTaskId = (firstPending || tasks[0]).taskId;
      }
      const selectedTask = tasks.find(t => String(t.taskId) === String(_zarubySelectedTaskId)) || tasks[0];
      _renderZarubySelectedDetail(selectedTask);

      tasksList.innerHTML = tasks.map((t, idx) => {
        const cur = Number(t.current ?? t.progress ?? 0);
        const need = Math.max(1, Number(t.target ?? t.need ?? 1));
        const done = Boolean(t.completed || cur >= need);
        const tPct = Math.min(100, Math.round((cur / need) * 100));
        const isSel = String(t.taskId) === String(selectedTask.taskId);
        const iconFile = t.icon || "zaruba_i_avtoritet.webp";
        return `
          <div class="zaruby-task-tile ${done ? "is-done" : ""} ${isSel ? "is-selected" : ""}" data-task-id="${escapeHtml(String(t.taskId ?? idx))}" title="${escapeHtml(t.title || "")}">
            ${done ? `<img src="${resolveAppAssetUrl("/static/assets/icons/zaruba_winIcon.webp")}" class="zaruby-task-done-badge" alt="${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''}">` : ""}
            <img src="${resolveAppAssetUrl(`/static/assets/icons/${iconFile}`)}" class="zaruby-task-tile-icon" alt="">
            <div style="font-size:10px;color:${done ? "#4ade80" : "#e5e7eb"};font-weight:700;">${formatNum(cur)}/${formatNum(need)}</div>
            <div class="zaruby-mini-bar"><div class="zaruby-mini-bar-fill" style="width:${tPct}%;"></div></div>
          </div>
        `;
      }).join("");

      tasksList.querySelectorAll(".zaruby-task-tile").forEach(tile => {
        tile.addEventListener("click", () => {
          const tid = tile.getAttribute("data-task-id");
          _zarubySelectedTaskId = tid;
          const found = tasks.find(t => String(t.taskId) === String(tid));
          tasksList.querySelectorAll(".zaruby-task-tile").forEach(el => el.classList.remove("is-selected"));
          tile.classList.add("is-selected");
          _renderZarubySelectedDetail(found);
        });
      });
    } else {
      _renderZarubySelectedDetail(null);
      tasksList.innerHTML = `<div style="grid-column:1/-1;font-size:12px;color:var(--muted-foreground);">Задания появятся после старта зарубы</div>`;
    }
  }

  const participants = Array.isArray(st.leaderboard) ? st.leaderboard : (Array.isArray(st.active?.participants) ? st.active.participants : []);
  if (lbList) {
    lbList.innerHTML = participants.length
      ? participants.slice(0, 5).map((p, idx) => {
        const rank = Number(p.rank || idx + 1);
        const pPct = Number(p.progress_pct ?? p.progress ?? p.score ?? 0);
        const pctStr = `${pPct.toFixed(2)}%`;
        const barW = Math.max(2, Math.min(100, pPct));
        const selfCls = p.is_self ? "is-self" : "";
        return `
          <div class="zaruby-leader-row ${selfCls}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span style="font-size:12px;font-weight:${p.is_self ? "700" : "600"};color:${p.is_self ? "#fde68a" : "#fff"};">#${rank} ${escapeHtml(p.nickname || p.name || `Игрок ${p.userId || ""}`)}</span>
              <b style="font-size:12px;color:#fbbf24;">${pctStr}</b>
            </div>
            <div class="zaruby-mini-bar"><div class="zaruby-mini-bar-fill" style="width:${barW}%;"></div></div>
          </div>
        `;
      }).join("")
      : `<div style="font-size:12px;color:var(--muted-foreground);">Нет данных лидерборда</div>`;
  }
}

async function loadZarubyState() {
  try {
    const data = await apiFetch("/zaruby/state");
    if (data && data.success) renderZarubyState(data);
  } catch (e) {
    console.warn("loadZarubyState error:", e);
  }
}

document.getElementById("cfg-auto_zaruby_tier")?.addEventListener("change", async (ev) => {
  const tier = ev.target.value;
  try {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_zaruby_tier: tier }) });
    showToast("Сложность Заруб сохранена", "info");
    refreshState();
  } catch (e) {
    showToast(`Ошибка сохранения: ${e.message}`, "error");
  }
});

document.getElementById("btn-refresh-poker")?.addEventListener("click", loadPokerState);
document.getElementById("btn-refresh-fartovy")?.addEventListener("click", loadFartovyState);
document.getElementById("btn-refresh-wheel")?.addEventListener("click", loadWheelState);
document.getElementById("btn-refresh-zaruby")?.addEventListener("click", loadZarubyState);

document.getElementById("btn-poker-play-free")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/poker/play", { method: "POST", body: JSON.stringify({ mode: "chips", confirm_paid: false }) });
    showToast(res.message || "Партия в покер завершена", res.success ? "success" : "error");
    await loadPokerState();
  } catch (e) {
    showToast(`Ошибка покера: ${e.message}`, "error");
  }
});

document.getElementById("btn-poker-play-soap")?.addEventListener("click", () => {
  const soapVal = getProfileSoapBalance();
  if (soapVal === null || soapVal < 5) {
    updatePokerSoapButtonState(soapVal);
    showToast("Недостаточно мыла для игры (нужно 5)", "warning");
    return;
  }
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "flex";
});
document.getElementById("btn-poker-soap-cancel")?.addEventListener("click", () => {
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "none";
});
document.getElementById("btn-poker-soap-confirm")?.addEventListener("click", async () => {
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "none";
  const soapVal = getProfileSoapBalance();
  if (soapVal === null || soapVal < 5) {
    updatePokerSoapButtonState(soapVal);
    showToast("Недостаточно мыла для игры (нужно 5)", "warning");
    return;
  }
  try {
    const res = await apiFetch("/poker/play", { method: "POST", body: JSON.stringify({ mode: "soap", confirm_paid: true }) });
    showToast(res.message || "Партия за мыло завершена", res.success ? "success" : "error");
    await loadPokerState();
  } catch (e) {
    const msg = String(e?.message || "Ошибка игры в Покер");
    showToast(msg.includes("Недостаточно мыла") ? msg : `Ошибка покера: ${msg}`, msg.includes("Недостаточно мыла") ? "warning" : "error");
  }
});

document.getElementById("btn-fartovy-spin")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/fartovy/spin", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Спин выполнен", res.success ? "success" : "error");
    const reelsEl = document.getElementById("fartovy-reels");
    if (reelsEl && Array.isArray(res.reels)) {
      reelsEl.innerHTML = res.reels.map(r => `<div class="slot-reel-cell">${escapeHtml(String(r))}</div>`).join("");
    }
    await loadFartovyState();
  } catch (e) {
    showToast(`Ошибка Фартового: ${e.message}`, "error");
  }
});

document.getElementById("btn-wheel-spin")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/wheel/spin", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Колесо прокручено", res.success ? "success" : "error");
    setTextIfChanged(document.getElementById("wheel-last-result"), res.message || "");
    await loadWheelState();
  } catch (e) {
    showToast(`Ошибка колеса: ${e.message}`, "error");
  }
});

document.getElementById("btn-zaruby-start")?.addEventListener("click", async () => {
  const tier = document.getElementById("zaruby-start-tier")?.value || "pacan";
  try {
    const res = await apiFetch("/zaruby/start", { method: "POST", body: JSON.stringify({ tier }) });
    showToast(res.message || "Заруба запущена", res.success ? "success" : "error");
    await loadZarubyState();
  } catch (e) {
    showToast(`Ошибка Заруб: ${e.message}`, "error");
  }
});

document.getElementById("btn-zaruby-claim")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/zaruby/claim", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Награда получена", res.success ? "success" : "error");
    await loadZarubyState();
  } catch (e) {
    showToast(`Ошибка получения награды: ${e.message}`, "error");
  }
});

let _menyalaLastState = null;
let _menyalaZeroRefetchAtMs = 0;

function _formatMenyalaCountdown(targetTsSec) {
  const target = Number(targetTsSec || 0);
  if (!target) return "—";
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const diff = Math.max(0, target - nowSec);
  if (typeof formatCountdown === "function") return formatCountdown(diff);
  const d = Math.floor(diff / 86400);
  const rem = diff % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hms = `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return d > 0 ? `${d}д ${hms}` : hms;
}

function _formatMskDateTooltip(tsSec) {
  const ts = Number(tsSec || 0);
  if (!ts) return "";
  try {
    const dt = new Date(ts * 1000 + 3 * 3600 * 1000);
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const hh = String(dt.getUTCHours()).padStart(2, "0");
    const min = String(dt.getUTCMinutes()).padStart(2, "0");
    return `${dd}.${mm} ${hh}:${min} МСК`;
  } catch (e) {
    return "";
  }
}

function _updateMenyalaTimerDom() {
  const timerEl = document.getElementById("menyala-timer");
  if (!timerEl || !_menyalaLastState) return;
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const fmt = (sec) => {
    if (typeof formatCountdown === "function") return formatCountdown(sec);
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const d = Math.floor(s / 86400);
    const r = s % 86400;
    const hms = `${String(Math.floor(r / 3600)).padStart(2, "0")}:${String(Math.floor((r % 3600) / 60)).padStart(2, "0")}:${String(r % 60).padStart(2, "0")}`;
    return d > 0 ? `${d}д ${hms}` : hms;
  };
  if (_menyalaLastState.is_active && _menyalaLastState.departure_ts) {
    const left = Math.max(0, Number(_menyalaLastState.departure_ts) - nowSec);
    const mText = `До отъезда: ${fmt(left)}`;
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "До отъезда", left, mText);
    } else {
      setTextIfChanged(timerEl, mText);
    }
    const mskLabel = _menyalaLastState.departure_msk || _formatMskDateTooltip(_menyalaLastState.departure_ts);
    if (mskLabel) timerEl.title = `Отъезд: ${mskLabel} (в игре на иконке дни округляются вниз)`;
    if (left <= 0 && (Date.now() - _menyalaZeroRefetchAtMs) > 15000 && typeof loadMenyalaState === "function") {
      _menyalaZeroRefetchAtMs = Date.now();
      loadMenyalaState();
    }
  } else if (!_menyalaLastState.is_active && _menyalaLastState.next_arrival_ts) {
    const left = Math.max(0, Number(_menyalaLastState.next_arrival_ts) - nowSec);
    const mText = `Через: ${fmt(left)}`;
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "Через", left, mText);
    } else {
      setTextIfChanged(timerEl, mText);
    }
    const mskLabel = _menyalaLastState.next_arrival_msk || _formatMskDateTooltip(_menyalaLastState.next_arrival_ts);
    if (mskLabel) timerEl.title = `Приезд: ${mskLabel}`;
    if (left <= 0 && (Date.now() - _menyalaZeroRefetchAtMs) > 15000 && typeof loadMenyalaState === "function") {
      _menyalaZeroRefetchAtMs = Date.now();
      loadMenyalaState();
    }
  } else {
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "", null, "—");
    } else {
      setTextIfChanged(timerEl, "—");
    }
    timerEl.title = "";
  }
}

function renderMenyalaState(data) {
  if (!data || typeof data !== "object") return;
  if (data.server_now_ts) syncServerClock(data.server_now_ts);
  const st = data.state && typeof data.state.is_active !== "undefined" ? data.state : data;
  _menyalaLastState = st;

  const waitBox = document.getElementById("menyala-waiting-box");
  const activeBox = document.getElementById("menyala-active-box");
  const subEl = document.getElementById("menyala-subtitle");
  const promosGrid = document.getElementById("menyala-promos-grid");
  const exBox = document.getElementById("menyala-exchange-box");

  _updateMenyalaTimerDom();

  if (!st.is_active) {
    if (subEl) setTextIfChanged(subEl, "Ожидание приезда (каждую пятницу)");
    if (waitBox) {
      waitBox.style.display = "none";
      waitBox.innerHTML = "";
    }
    if (activeBox) activeBox.style.display = "none";
    return;
  }

  if (subEl) setTextIfChanged(subEl, `Меняла в зоне (${st.variant === "Cigarettes" ? "папиросы" : "сахар"})`);
  if (waitBox) waitBox.style.display = "none";
  if (activeBox) activeBox.style.display = "block";

  const promos = Array.isArray(st.promos) ? st.promos : [];
  if (promosGrid) {
    promosGrid.innerHTML = promos.map(p => {
      const claimed = Boolean(p.claimed);
      const isFree = Boolean(p.is_free || Number(p.price_rubles || 0) <= 0);
      const priceHtml = isFree
        ? `<span style="color:#4ade80;font-weight:700;">Бесплатно</span>`
        : `<span style="display:inline-flex;align-items:center;gap:4px;font-weight:700;color:#fde68a;">${formatNum(p.price_rubles)} <img src="${resolveAppAssetUrl("/static/assets/icons/rubles.webp")}" class="game-icon-xs" alt="руб."></span>`;
      const itemsHtml = (Array.isArray(p.items) ? p.items : []).map(it => {
        const iconPath = String(it.icon || "assets/icons/stash.webp").replace(/^\/+/, "");
        const iconUrl = resolveAppAssetUrl(`/static/${iconPath}`);
        return `<span class="menyala-loot-chip" title="${escapeHtml(it.label || it.key || "")}"><img src="${iconUrl}" class="game-icon-xs" alt="">+${formatNum(it.amount)}</span>`;
      }).join("");
      const btnLabel = claimed ? "Получено" : (isFree ? "Забрать" : "Купить");
      const btnCls = claimed ? "btn-secondary" : (isFree ? "btn-primary" : "btn-secondary");
      return `
        <div class="menyala-promo-card ${claimed ? "is-claimed" : ""}">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;">
              <b style="font-size:12px;color:#fff;">${escapeHtml(p.title || p.id)}</b>
              <span style="font-size:11px;">${priceHtml}</span>
            </div>
            <div class="menyala-promo-items">${itemsHtml}</div>
          </div>
          <button type="button" class="btn ${btnCls} btn-sm btn-menyala-promo" data-promo-id="${escapeHtml(p.id)}" data-price="${Number(p.price_rubles || 0)}" data-title="${escapeHtml(p.title || p.id)}" ${claimed ? "disabled" : ""}>${btnLabel}</button>
        </div>
      `;
    }).join("");

    promosGrid.querySelectorAll(".btn-menyala-promo").forEach(btn => {
      btn.addEventListener("click", async () => {
        const promoId = btn.getAttribute("data-promo-id");
        const price = Number(btn.getAttribute("data-price") || 0);
        const title = btn.getAttribute("data-title") || promoId;
        if (price > 0 && typeof showInAppConfirm === "function") {
          const ans = await showInAppConfirm({
            title: "Подтверждение",
            message: `Купить набор «${title}» за ${price} руб.?`,
            confirmText: "Купить",
          });
          if (!ans || !ans.confirmed) return;
        }
        btn.disabled = true;
        try {
          const res = await apiFetch("/menyala/promo/claim", {
            method: "POST",
            body: JSON.stringify({ promo_id: promoId }),
          });
          showToast(`Набор «${title}» получен!`, "success");
          if (res && res.state) renderMenyalaState(res.state);
          else await loadMenyalaState();
          refreshState(true);
        } catch (err) {
          showToast(`Ошибка Менялы: ${err.message}`, "error");
          btn.disabled = false;
        }
      });
    });
  }

  const exchanges = Array.isArray(st.exchanges) ? st.exchanges : [];
  if (exBox) {
    if (!exchanges.length) {
      exBox.innerHTML = "";
    } else {
      const fromLabels = { sugar: "сахара", cigarettes: "папирос" };
      const toLabels = { rubles: "Рубли", paper: "Бумага" };
      const toIcons = { rubles: "rubles.webp", paper: "paper.webp" };
      exBox.innerHTML = `
        <div style="font-size:12px;font-weight:700;color:#fff;margin-bottom:8px;">Обмен (Меняла)</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
          <select id="menyala-exchange-select" class="btn btn-secondary btn-sm" style="padding:5px 8px;">
            ${exchanges.map(ex => `<option value="${escapeHtml(ex.id)}" data-rate="${Number(ex.rate_from || 1)}" data-from="${escapeHtml(ex.from_resource)}">${escapeHtml(toLabels[ex.to_resource] || ex.to_resource)} (1 = ${formatNum(ex.rate_from)} ${escapeHtml(fromLabels[ex.from_resource] || ex.from_resource)})</option>`).join("")}
          </select>
          <input id="menyala-exchange-amount" type="number" min="1" value="1" class="btn btn-secondary btn-sm" style="width:76px;text-align:center;" />
          <span id="menyala-exchange-cost" style="font-size:11px;color:var(--muted-foreground);"></span>
          <button id="btn-menyala-exchange" type="button" class="btn btn-primary btn-sm">Обменять</button>
        </div>
      `;
      const selEl = document.getElementById("menyala-exchange-select");
      const amtEl = document.getElementById("menyala-exchange-amount");
      const costEl = document.getElementById("menyala-exchange-cost");
      const updateCost = () => {
        const opt = selEl?.selectedOptions?.[0];
        const rate = Number(opt?.getAttribute("data-rate") || 1);
        const fromKey = opt?.getAttribute("data-from") || "sugar";
        const amt = Math.max(1, parseInt(amtEl?.value || "1", 10) || 1);
        if (costEl) costEl.textContent = `Цена: ${formatNum(amt * rate)} ${fromLabels[fromKey] || fromKey}`;
      };
      selEl?.addEventListener("change", updateCost);
      amtEl?.addEventListener("input", updateCost);
      updateCost();

      document.getElementById("btn-menyala-exchange")?.addEventListener("click", async () => {
        const exId = selEl?.value;
        const amt = Math.max(1, parseInt(amtEl?.value || "1", 10) || 1);
        try {
          const res = await apiFetch("/menyala/exchange", {
            method: "POST",
            body: JSON.stringify({ exchange_id: exId, amount: amt }),
          });
          showToast("Обмен выполнен!", "success");
          if (res && res.state) renderMenyalaState(res.state);
          else await loadMenyalaState();
          refreshState(true);
        } catch (err) {
          showToast(`Ошибка обмена: ${err.message}`, "error");
        }
      });
    }
  }
}

async function loadMenyalaState() {
  try {
    const data = await apiFetch("/menyala/state");
    if (data && data.success) renderMenyalaState(data);
  } catch (e) {
    console.warn("loadMenyalaState error:", e);
  }
}

document.getElementById("btn-refresh-menyala")?.addEventListener("click", loadMenyalaState);

let _pokerInFlight = false;
let _menyalaInFlight = false;

if (typeof window !== "undefined") {
  window.addEventListener("obwak:state-updated", (ev) => {
    const st = ev && ev.detail ? ev.detail : null;
    if (!st) return;
    if (st.game_resources) {
      renderHomeGameResources(st.game_resources);
      renderRoutineGameBadges(st.game_resources);
    }
    if (typeof document !== "undefined" && !document.hidden) {
      const pokerSec = document.getElementById("sec-poker");
      if (pokerSec && pokerSec.classList.contains("active") && !_pokerInFlight) {
        _pokerInFlight = true;
        loadPokerState().finally(() => { _pokerInFlight = false; });
      }
      const menyalaSec = document.getElementById("sec-menyala");
      if (menyalaSec && menyalaSec.classList.contains("active") && !_menyalaInFlight) {
        _menyalaInFlight = true;
        loadMenyalaState().finally(() => { _menyalaInFlight = false; });
      }
    }
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    formatGreenMatchTimer,
    renderHomeGameResources,
    renderPokerState,
    renderFartovyState,
    renderWheelState,
    renderZarubyState,
    renderMenyalaState,
    syncServerClock: typeof syncServerClock !== "undefined" ? syncServerClock : undefined,
    getSyncedNowMs: typeof getSyncedNowMs !== "undefined" ? getSyncedNowMs : undefined,
    getSyncedNowSec: typeof getSyncedNowSec !== "undefined" ? getSyncedNowSec : undefined,
    formatCountdown: typeof formatCountdown !== "undefined" ? formatCountdown : undefined,
    renderResourceDeltas: typeof renderResourceDeltas !== "undefined" ? renderResourceDeltas : undefined,
    renderNewsPostCard: typeof renderNewsPostCard !== "undefined" ? renderNewsPostCard : undefined,
    prependRealtimeNotification: typeof prependRealtimeNotification !== "undefined" ? prependRealtimeNotification : undefined,
    liveSyncClient: typeof liveSyncClient !== "undefined" ? liveSyncClient : undefined,
    renderRoutineGameBadges,
    handleDomainRevisionsSync,
  };
}

let _lastDomainRevisions = {};

function handleDomainRevisionsSync(nextRevs) {
  if (!nextRevs || typeof nextRevs !== "object") return { refreshed: [] };
  const refreshed = [];
  const changed = (dom) => {
    const nxt = Number(nextRevs[dom] || 0);
    const prev = Number(_lastDomainRevisions[dom] || 0);
    return nxt > 0 && prev > 0 && nxt > prev;
  };

  if (changed("prisons") || changed("boss")) {
    refreshed.push("boss", "prisons");
    if (typeof loadBoss === "function") loadBoss();
    if (typeof loadPrisons === "function") loadPrisons();
    if (typeof loadCatalogs === "function") {
      const bossModal = document.getElementById("modal-boss-menu");
      if (activeSection === "bosses" || (bossModal && bossModal.style.display === "flex")) {
        loadCatalogs();
      }
    }
  }
  if (changed("poker") && activeSection === "poker" && typeof loadPokerState === "function") {
    refreshed.push("poker");
    loadPokerState();
  }
  if (changed("fartovy") && activeSection === "fartovy" && typeof loadFartovyState === "function") {
    refreshed.push("fartovy");
    loadFartovyState();
  }
  if (changed("wheel") && activeSection === "wheel" && typeof loadWheelState === "function") {
    refreshed.push("wheel");
    loadWheelState();
  }
  if (changed("zaruby") && (activeSection === "zaruby" || activeSection === "routine") && typeof loadZarubyState === "function") {
    refreshed.push("zaruby");
    loadZarubyState();
  }
  if (changed("menyala") && typeof loadMenyalaState === "function") {
    refreshed.push("menyala");
    loadMenyalaState();
  }
  if (changed("social")) {
    refreshed.push("social");
    if (typeof loadFriendsSummary === "function") loadFriendsSummary({ force: true });
    if (activeSection === "friends") {
      if (typeof loadFriendRequests === "function") loadFriendRequests();
      if (typeof loadFriendsAudit === "function") loadFriendsAudit();
    }
  }

  _lastDomainRevisions = { ..._lastDomainRevisions, ...nextRevs };
  return { refreshed };
}


// ============================================================================
// UI THEME & HUD INTERACTIONS (Единый стиль "Бетон и Медь")
// ============================================================================
function initConcreteCopperUi() {
  if (typeof document !== "undefined" && document.documentElement?.setAttribute) {
    document.documentElement.setAttribute("data-theme", "concrete-copper");
  }
  const hudStatusBadge = typeof document !== "undefined" ? document.getElementById("hud-status-badge") : null;
  if (hudStatusBadge && !hudStatusBadge.dataset?.sleepBound && typeof openSleepSettings === "function") {
    if (!hudStatusBadge.dataset) hudStatusBadge.dataset = {};
    hudStatusBadge.dataset.sleepBound = "1";
    hudStatusBadge.addEventListener("click", openSleepSettings);
    hudStatusBadge.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openSleepSettings();
      }
    });
  }
  const updateBtn = typeof document !== "undefined" ? document.getElementById("btn-ui-update-apply") : null;
  if (updateBtn && !updateBtn.dataset?.updBound && typeof applyUiUpdateNow === "function") {
    if (!updateBtn.dataset) updateBtn.dataset = {};
    updateBtn.dataset.updBound = "1";
    updateBtn.addEventListener("click", applyUiUpdateNow);
  }
  const dismissBtn = typeof document !== "undefined" ? document.getElementById("btn-ui-update-dismiss") : null;
  if (dismissBtn && !dismissBtn.dataset?.updBound) {
    if (!dismissBtn.dataset) dismissBtn.dataset = {};
    dismissBtn.dataset.updBound = "1";
    dismissBtn.addEventListener("click", () => {
      const banner = document.getElementById("ui-update-banner");
      if (banner) {
        _dismissedAssetVersion = banner.dataset?.serverAssetVersion || null;
        if (typeof _dismissedFrontendHash !== "undefined") {
          _dismissedFrontendHash = banner.dataset?.serverFrontendHash || null;
        }
        if (typeof _dismissedEffectiveUiVersion !== "undefined") {
          _dismissedEffectiveUiVersion = banner.dataset?.serverEffectiveUiVersion || null;
        }
        banner.style.display = "none";
      }
    });
  }
}

function showActionFeedbackToast(res, fallbackSuccessMsg = "") {
  if (!res || typeof res !== "object") {
    if (fallbackSuccessMsg && typeof showToast === "function") showToast(fallbackSuccessMsg, "success");
    return;
  }
  const infoCodes = new Set(["already_done", "cooldown", "limit_reached", "pending_reward", "battle_already_active", "not_available", "insufficient_resources", "insufficient_keys"]);
  const isInfo = res.notice_type === "info" || res.already_done === true || infoCodes.has(String(res.code || ""));
  if (isInfo) {
    if (typeof showToast === "function") showToast(res.message || res.detail || fallbackSuccessMsg || "Действие сейчас недоступно", "info");
    return;
  }
  if (res.success === false) {
    if (typeof showToast === "function") showToast(res.message || res.error || res.detail || "Не удалось выполнить действие", res.notice_type || "warning");
    return;
  }
  if (typeof showToast === "function") showToast(res.message || fallbackSuccessMsg || "Готово", res.notice_type || "success");
}

function showInAppConfirm({
  title = "Подтверждение",
  message = "Подтвердить действие?",
  subtitle = "",
  subtitleHtml = "",
  confirmText = "Подтвердить",
  cancelText = "Отмена",
  showDontAskCheckbox = false,
  dontAskLabel = "Больше не показывать это уведомление",
} = {}) {
  const modal = document.getElementById("modal-inapp-confirm");
  if (!modal) {
    return Promise.resolve({ confirmed: true, dontAsk: false });
  }
  const titleEl = document.getElementById("inapp-confirm-title");
  const msgEl = document.getElementById("inapp-confirm-message");
  const subEl = document.getElementById("inapp-confirm-subtitle");
  const chkWrap = document.getElementById("inapp-confirm-dont-ask-wrap");
  const chkEl = document.getElementById("inapp-confirm-dont-ask");
  const chkText = document.getElementById("inapp-confirm-dont-ask-text");
  const okBtn = document.getElementById("btn-inapp-confirm-ok");
  const cancelBtn = document.getElementById("btn-inapp-confirm-cancel");
  const closeBtn = document.getElementById("btn-inapp-confirm-close");

  if (titleEl) titleEl.textContent = String(title || "Подтверждение");
  if (msgEl) msgEl.textContent = String(message || "");
  if (subEl) {
    const subHtml = String(subtitleHtml || "").trim();
    const sub = String(subtitle || "").trim();
    if (subHtml) {
      subEl.innerHTML = subHtml;
      subEl.style.display = "block";
    } else {
      subEl.textContent = sub;
      subEl.style.display = sub ? "block" : "none";
    }
  }
  if (chkWrap) chkWrap.style.display = showDontAskCheckbox ? "inline-flex" : "none";
  if (chkEl) chkEl.checked = false;
  if (chkText) chkText.textContent = String(dontAskLabel || "Больше не показывать это уведомление");
  if (okBtn) okBtn.textContent = String(confirmText || "Подтвердить");
  if (cancelBtn) cancelBtn.textContent = String(cancelText || "Отмена");

  modal.style.display = "flex";

  return new Promise((resolve) => {
    let settled = false;
    const cleanup = () => {
      okBtn?.removeEventListener("click", onOk);
      cancelBtn?.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
        document.removeEventListener("keydown", onKey);
      }
    };
    const finish = (confirmed) => {
      if (settled) return;
      settled = true;
      const dontAsk = Boolean(confirmed && showDontAskCheckbox && chkEl && chkEl.checked);
      modal.style.display = "none";
      cleanup();
      resolve({ confirmed, dontAsk });
    };
    const onOk = () => finish(true);
    const onCancel = () => finish(false);
    const onBackdrop = (e) => {
      if (e && e.target === modal) finish(false);
    };
    const onKey = (e) => {
      if (e && e.key === "Escape") finish(false);
    };

    okBtn?.addEventListener("click", onOk);
    cancelBtn?.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("keydown", onKey);
    }
  });
}

if (typeof window !== "undefined") {
  window.showInAppConfirm = showInAppConfirm;
  if (typeof openSleepSettings === "function") window.openSleepSettings = openSleepSettings;
  if (typeof checkUiAssetVersion === "function") window.checkUiAssetVersion = checkUiAssetVersion;
  if (typeof applyUiUpdateNow === "function") window.applyUiUpdateNow = applyUiUpdateNow;
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading" && typeof document.addEventListener === "function") {
    document.addEventListener("DOMContentLoaded", initConcreteCopperUi);
  } else {
    initConcreteCopperUi();
  }
}

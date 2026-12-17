/* ============================================================================
   Окна доступа, листа ожидания и гибридного онбординга (initData + Telegram)
   ============================================================================ */

let _obQrPollTimer = null;
let _obResendTimer = null;
let _obFloodTimer = null;
let _obActiveFlowId = null;
let _obOnConnectedCb = null;
let _obVisibilityBound = false;

function _obEscapeHtml(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function _obHeaders(extra) {
  const h = Object.assign({ "Content-Type": "application/json" }, extra || {});
  const tgInit = typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp.initData : "");
  if (tgInit) h["X-Telegram-Init-Data"] = tgInit;
  let adm = "";
  try {
    adm = localStorage.getItem("prison_admin_token") || "";
  } catch (e) {}
  if (adm) h["X-Admin-Token"] = adm;
  return h;
}

async function _obRequest(path, options) {
  const opts = options || {};
  const url = path.startsWith("/api/") ? path : `/api/v1${path}`;
  const resp = await fetch(url, {
    method: opts.method || "GET",
    headers: _obHeaders(opts.headers),
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = {};
  try {
    data = await resp.json();
  } catch (e) {}
  if (!resp.ok) {
    const msg = (data && (data.detail || data.message || data.error)) || `Ошибка сервера (${resp.status})`;
    const err = new Error(msg);
    err.status = resp.status;
    if (data && data.flood_wait_sec != null) err.floodWaitSec = Number(data.flood_wait_sec);
    if (data && data.code) err.code = data.code;
    throw err;
  }
  return data;
}

function _obStopCountdowns() {
  if (_obResendTimer) {
    clearInterval(_obResendTimer);
    _obResendTimer = null;
  }
  if (_obFloodTimer) {
    clearInterval(_obFloodTimer);
    _obFloodTimer = null;
  }
}

function _obNotify(msg, type) {
  if (typeof showToast === "function") {
    showToast(msg, type || "info");
  }
}

function _obStopQrPolling() {
  if (_obQrPollTimer) {
    clearInterval(_obQrPollTimer);
    _obQrPollTimer = null;
  }
}

function _obHideGate() {
  _obStopQrPolling();
  _obStopCountdowns();
  const gate = document.getElementById("onboarding-gate");
  if (gate) {
    gate.style.display = "none";
    gate.innerHTML = "";
  }
}

function _obClearLocalAccountCaches() {
  try {
    if (typeof liveSyncClient !== "undefined" && typeof liveSyncClient.stop === "function") {
      liveSyncClient.stop();
    }
    const toRemove = [];
    for (let i = 0; i < localStorage.length; i += 1) {
      const k = localStorage.key(i);
      if (k && (k.startsWith("obwak_state_cache_acc_") || k === "obwak_last_account_id" || k === "prisonbot_audit_sort" || k === "prison_active_section")) {
        toRemove.push(k);
      }
    }
    toRemove.forEach((k) => localStorage.removeItem(k));
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.clear();
    }
    if (typeof window !== "undefined") {
      window.playerProfile = null;
      window._obCurrentAccountId = null;
      if (window.liveSlices && window.liveSlices.data) {
        window.liveSlices.data = {};
      }
      if (typeof document !== "undefined") {
        document.querySelectorAll(".resource-delta").forEach((el) => {
          el.textContent = "";
          el.className = "resource-delta is-empty";
        });
      }
    }
  } catch (e) {}
}

function _obSyncAccountCache(accountId) {
  if (accountId == null) return;
  try {
    const nextId = String(accountId);
    const prevId = localStorage.getItem("obwak_last_account_id");
    if (prevId && prevId !== nextId) {
      const toRemove = [];
      for (let i = 0; i < localStorage.length; i += 1) {
        const k = localStorage.key(i);
        if (k && (k.startsWith("obwak_state_cache_acc_") || k === "prisonbot_audit_sort")) {
          toRemove.push(k);
        }
      }
      toRemove.forEach((k) => localStorage.removeItem(k));
      if (typeof window !== "undefined") {
        window.playerProfile = null;
        if (window.liveSlices && window.liveSlices.data) {
          window.liveSlices.data = {};
        }
        if (typeof document !== "undefined") {
          document.querySelectorAll(".resource-delta").forEach((el) => {
            el.textContent = "";
            el.className = "resource-delta is-empty";
          });
        }
      }
    }
    localStorage.setItem("obwak_last_account_id", nextId);
    window._obCurrentAccountId = Number(accountId);
  } catch (e) {}
}

async function _obHandleSuccess(res) {
  _obStopQrPolling();
  _obActiveFlowId = null;
  _obHideGate();
  if (res && res.account_id != null) {
    _obSyncAccountCache(res.account_id);
  }
  _obNotify("Игровой аккаунт подключен!", "success");
  if (typeof _obOnConnectedCb === "function") {
    try {
      await _obOnConnectedCb(res);
    } catch (e) {}
  } else {
    if (typeof refreshState === "function") await refreshState();
    if (typeof loadProfile === "function") await loadProfile();
  }
}

function _obSetError(text) {
  const el = document.getElementById("ob-error-box");
  if (!el) return;
  if (!text) {
    el.style.display = "none";
    el.textContent = "";
  } else {
    el.style.display = "block";
    el.textContent = String(text);
  }
}

function _obRenderRegisterScreen(me) {
  const slots = me.slots || {};
  const activeCount = Number(slots.active_user_slots || 0);
  const maxCount = Number(slots.max_active_slots || 0);
  const freeLeft = Number(slots.free_slots_left || 0);
  const btnText = freeLeft > 0 ? "Занять слот" : "Встать в очередь";

  return `
    <div class="ob-panel">
      <div class="ob-brand-head">
        <div class="ob-title">Общак Бот - Открытая регистрация</div>
        <div class="ob-subtitle">Доступ к автономной панели управления ObwakBot</div>
      </div>
      <div class="ob-slot-meter">
        <div class="ob-slot-label">Занято ${activeCount} из ${maxCount} стартовых слотов</div>
        <div class="ob-slot-sub">${freeLeft > 0 ? `Свободно мест: ${freeLeft}` : "Свободные места закончились, вы попадете в очередь"}</div>
      </div>
      <div id="ob-error-box" class="ob-error" style="display:none;"></div>
      <button type="button" id="ob-btn-register" class="btn btn-primary ob-btn-full">${btnText}</button>
    </div>
  `;
}

function _obRenderWaitlistScreen(me) {
  const slots = me.slots || {};
  const pos = me.waitlist_position != null ? `#${_obEscapeHtml(String(me.waitlist_position))}` : "#-";
  const activeCount = Number(slots.active_user_slots || 0);
  const maxCount = Number(slots.max_active_slots || 0);

  return `
    <div class="ob-panel">
      <div class="ob-brand-head">
        <div class="ob-title">Все стартовые слоты заняты</div>
        <div class="ob-subtitle">Вы в листе ожидания</div>
      </div>
      <div class="ob-waitlist-badge">${pos}</div>
      <div class="ob-slot-meter">
        <div class="ob-slot-label">Активных мест: ${activeCount} / ${maxCount}</div>
        <div class="ob-slot-sub">Как только освободится место, бот сразу пришлет уведомление в Telegram.</div>
      </div>
      <div id="ob-error-box" class="ob-error" style="display:none;"></div>
      <button type="button" id="ob-btn-recheck" class="btn btn-secondary ob-btn-full">Проверить статус</button>
    </div>
  `;
}

function _obRenderSuspendedScreen() {
  return `
    <div class="ob-panel">
      <div class="ob-brand-head">
        <div class="ob-title">Доступ ограничен</div>
        <div class="ob-subtitle">Работа аккаунта приостановлена администратором.</div>
      </div>
      <button type="button" id="ob-btn-recheck" class="btn btn-secondary ob-btn-full">Проверить статус</button>
    </div>
  `;
}

function _obRenderSubscribeChannelScreen(me) {
  const chUser = _obEscapeHtml((me && me.channel_username) || "@obwak_channel");
  const chUrl = _obEscapeHtml((me && me.channel_url) || "https://t.me/obwak_channel");
  return `
    <div class="ob-panel">
      <div class="ob-progress-steps" style="display:flex; margin-bottom:12px;">
        <span class="ob-step-pill is-done">1. Оферта</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill is-active">2. Подписка</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill">3. Вход</span>
      </div>
      <div class="ob-brand-head">
        <div class="ob-title">Подписка на канал ${chUser}</div>
        <div class="ob-subtitle">Для запуска бота подпишитесь на официальный канал с новостями, обновлениями и статусом работы сервиса</div>
      </div>
      <div id="ob-error-box" class="ob-error" style="display:none;"></div>
      <button type="button" id="ob-btn-open-channel" data-url="${chUrl}" class="btn btn-primary ob-btn-full ob-btn-lg" style="margin-bottom:10px;">Подписаться на ${chUser}</button>
      <button type="button" id="ob-btn-check-sub" class="btn btn-secondary ob-btn-full">Я подписался - проверить</button>
    </div>
  `;
}

function _obRenderOfferScreen() {
  return `
    <div class="ob-panel">
      <div class="ob-progress-steps" style="display:flex; margin-bottom:12px;">
        <span class="ob-step-pill is-active">1. Оферта</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill">2. Подписка</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill">3. Вход</span>
      </div>
      <div class="ob-brand-head">
        <div class="ob-title">Пользовательское соглашение</div>
        <div class="ob-subtitle">Перед входом ознакомьтесь с условиями использования ObwakBot</div>
      </div>
      <div class="ob-offer-body">
        <ul>
          <li>Бот автоматизирует игровые действия исключительно по вашей инициативе и вашим настройкам.</li>
          <li>Личные переписки в Telegram не читаются; токены доступа и параметры прокси в базе данных шифруются, а локальные файлы сессий защищены правами доступа на сервере.</li>
          <li>Вы можете в любой момент отключить сессию в настройках Telegram или остановить автоматизацию.</li>
        </ul>
      </div>
      <div id="ob-error-box" class="ob-error" style="display:none;"></div>
      <button type="button" id="ob-btn-accept-offer" class="btn btn-primary ob-btn-full ob-btn-lg">Принять и продолжить</button>
    </div>
  `;
}

function _obRenderConnectScreen(me, isReconnect) {
  const telethonOk = me.telethon_available !== false;
  const closeBtn = isReconnect
    ? `<button type="button" id="ob-btn-close-gate" class="btn btn-secondary btn-sm">Закрыть</button>`
    : "";

  return `
    <div class="ob-panel ob-panel-wide">
      <div class="ob-header-row">
        <div>
          <div class="ob-title">Общак Бот - Подключение игрового аккаунта</div>
          <div class="ob-subtitle">Выберите удобный способ подключения к игре (ObwakBot)</div>
        </div>
        ${closeBtn}
      </div>

      <div id="ob-error-box" class="ob-error" style="display:none;"></div>
      <div id="ob-flood-banner" class="ob-warn" style="display:none;"></div>

      <div id="ob-progress-steps" class="ob-progress-steps" style="display:none;">
        <span class="ob-step-pill" data-step="1">1. Вход в Telegram</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill" data-step="2">2. Подключение к Тюряге</span>
        <span class="ob-step-arrow">-&gt;</span>
        <span class="ob-step-pill" data-step="3">3. Готово!</span>
      </div>

      <div class="ob-card ob-card-primary">
        <div class="ob-card-head">
          <span class="ob-card-title">Вход по номеру телефона</span>
          <span class="ob-badge ob-badge-accent">Рекомендуется для телефона</span>
        </div>
        <p class="ob-card-desc">Бот автоматически подключит игровой профиль и продлит доступ при сбросе сессии. Личные чаты не читаются.</p>

        ${telethonOk ? `
        <div class="ob-tg-tabs">
          <button type="button" class="ob-tg-tab active" data-tg-mode="phone">По номеру телефона</button>
          <button type="button" class="ob-tg-tab" data-tg-mode="qr">По QR-коду (ПК)</button>
        </div>

        <div id="ob-tg-phone-pane" class="ob-tg-pane">
          <div id="ob-tg-phone-start-step" class="ob-tg-step-box">
            <button type="button" id="ob-btn-request-contact" class="btn btn-primary ob-btn-full ob-btn-lg">Поделиться номером (1 тап)</button>
            <div class="ob-divider"><span>или введите номер вручную</span></div>
            <input type="tel" id="ob-tg-phone" class="ob-input" inputmode="tel" autocomplete="tel" placeholder="+7 999 123-45-67">
            <button type="button" id="ob-btn-tg-send-code" class="btn btn-secondary ob-btn-full">Получить код</button>
          </div>

          <div id="ob-tg-code-step" class="ob-tg-step-box" style="display:none;">
            <div id="ob-tg-masked-phone-lbl" class="ob-hint-pill"></div>
            <div class="ob-qr-hint">Код придет в чат от Telegram. Введите 5 цифр сюда, не пересылая сообщение.</div>
            <input type="text" id="ob-tg-code" class="ob-input ob-input-code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="12345">
            <button type="button" id="ob-btn-tg-verify-code" class="btn btn-primary ob-btn-full">Подтвердить</button>
            <div class="ob-inline-actions">
              <button type="button" id="ob-btn-tg-resend" class="btn btn-secondary btn-sm">Отправить код повторно</button>
              <button type="button" id="ob-btn-tg-change-phone" class="btn btn-secondary btn-sm">Изменить номер</button>
            </div>
          </div>

          <div id="ob-tg-2fa-wrap" class="ob-tg-step-box" style="display:none;">
            <div id="ob-tg-2fa-masked-lbl" class="ob-hint-pill"></div>
            <div class="ob-qr-hint">На аккаунте включен облачный пароль (2FA). Введите его для завершения входа.</div>
            <div id="ob-tg-2fa-hint" class="ob-hint-pill" style="display:none;"></div>
            <div class="ob-pwd-row">
              <input type="password" id="ob-tg-2fa" class="ob-input" autocomplete="current-password" placeholder="Облачный пароль (2FA)">
              <button type="button" id="ob-btn-toggle-2fa" class="btn btn-secondary btn-sm">Показать</button>
            </div>
            <button type="button" id="ob-btn-tg-verify-2fa" class="btn btn-primary ob-btn-full">Подтвердить 2FA</button>
            <button type="button" id="ob-btn-tg-2fa-cancel" class="btn btn-secondary btn-sm ob-btn-full">Изменить номер</button>
          </div>

          <div id="ob-tg-retry-game-wrap" class="ob-tg-step-box" style="display:none;">
            <div class="ob-qr-hint">Вход в Telegram выполнен, но игровой сервер временно не ответил. Нажмите кнопку ниже, чтобы завершить подключение без повторного ввода кода.</div>
            <button type="button" id="ob-btn-retry-game" class="btn btn-primary ob-btn-full">Повторить подключение к игре</button>
          </div>
        </div>

        <div id="ob-tg-qr-pane" class="ob-tg-pane" style="display:none;">
          <button type="button" id="ob-btn-tg-qr-start" class="btn btn-primary ob-btn-full">Показать QR-код</button>
          <div id="ob-tg-qr-box" class="ob-qr-box" style="display:none;">
            <img id="ob-tg-qr-img" alt="QR для входа в Telegram" class="ob-qr-img">
            <div class="ob-qr-hint">Отсканируйте QR-код на другом устройстве: Telegram -&gt; Настройки -&gt; Устройства -&gt; Подключить устройство. Код обновляется автоматически.</div>
            <button type="button" id="ob-btn-qr-copy" class="btn btn-secondary btn-sm">Скопировать ссылку</button>
            <div id="ob-tg-qr-2fa-wrap" style="display:none; width:100%;">
              <input type="password" id="ob-tg-qr-2fa" class="ob-input" placeholder="Облачный пароль (2FA)">
              <button type="button" id="ob-btn-tg-qr-2fa" class="btn btn-primary ob-btn-full">Подтвердить 2FA</button>
            </div>
          </div>
        </div>
        ` : `<div class="ob-warn">Вход через Telegram на сервере отключен - используйте способ ниже.</div>`}
      </div>

      <details class="ob-guide ob-advanced-spoiler">
        <summary>Для продвинутых (ручной ввод initData)</summary>
        <div class="ob-advanced-body">
          <p class="ob-card-desc">Подходит для ПК/WebView без входа в Telegram. Автопродление работает само при наличии refreshToken.</p>
          <textarea id="ob-initdata-input" class="ob-textarea" rows="3" placeholder="Вставьте полную ссылку с tgWebAppData=... или строку initData"></textarea>
          <button type="button" id="ob-btn-connect-initdata" class="btn btn-primary ob-btn-full">Подключить игру</button>
        </div>
      </details>
    </div>
  `;
}

function _obSetProgressStep(stepNum) {
  const wrap = document.getElementById("ob-progress-steps");
  if (!wrap) return;
  if (!stepNum) {
    wrap.style.display = "none";
    return;
  }
  wrap.style.display = "flex";
  wrap.querySelectorAll(".ob-step-pill").forEach((el) => {
    const n = Number(el.getAttribute("data-step") || 0);
    el.classList.toggle("active", n === stepNum);
    el.classList.toggle("done", n < stepNum);
  });
}

function _obStartResendCountdown(seconds) {
  if (_obResendTimer) clearInterval(_obResendTimer);
  const btn = document.getElementById("ob-btn-tg-resend");
  if (!btn) return;
  let rem = Math.max(0, Number(seconds || 0));
  const update = () => {
    if (rem <= 0) {
      clearInterval(_obResendTimer);
      _obResendTimer = null;
      btn.disabled = false;
      btn.textContent = "Отправить код повторно";
      return;
    }
    btn.disabled = true;
    btn.textContent = `Повторно через ${rem}с`;
    rem -= 1;
  };
  update();
  if (rem > 0) _obResendTimer = setInterval(update, 1000);
}

function _obStartFloodCountdown(seconds) {
  if (_obFloodTimer) clearInterval(_obFloodTimer);
  const banner = document.getElementById("ob-flood-banner");
  if (!banner) return;
  let rem = Math.max(0, Number(seconds || 0));
  const buttons = [
    document.getElementById("ob-btn-request-contact"),
    document.getElementById("ob-btn-tg-send-code"),
    document.getElementById("ob-btn-tg-verify-code"),
    document.getElementById("ob-btn-tg-verify-2fa"),
  ].filter(Boolean);

  const update = () => {
    if (rem <= 0) {
      clearInterval(_obFloodTimer);
      _obFloodTimer = null;
      banner.style.display = "none";
      buttons.forEach((b) => { b.disabled = false; });
      return;
    }
    banner.style.display = "block";
    banner.textContent = `Ограничение Telegram: повторите через ${rem} сек.`;
    buttons.forEach((b) => { b.disabled = true; });
    rem -= 1;
  };
  update();
  if (rem > 0) _obFloodTimer = setInterval(update, 1000);
}

function _obApplyPhoneStepUI(step, info) {
  const startStep = document.getElementById("ob-tg-phone-start-step");
  const codeStep = document.getElementById("ob-tg-code-step");
  const twoFaStep = document.getElementById("ob-tg-2fa-wrap");
  const retryGameStep = document.getElementById("ob-tg-retry-game-wrap");
  if (!startStep || !codeStep || !twoFaStep) return;

  const data = info || {};
  const masked = data.masked_phone || "";
  startStep.style.display = step === "choose_method" || step === "start" ? "flex" : "none";
  codeStep.style.display = step === "waiting_code" ? "flex" : "none";
  twoFaStep.style.display = step === "waiting_2fa" ? "flex" : "none";
  if (retryGameStep) retryGameStep.style.display = step === "game_connect_error" ? "flex" : "none";

  if (step === "waiting_code") {
    const lbl = document.getElementById("ob-tg-masked-phone-lbl");
    if (lbl) lbl.textContent = masked ? `Номер: ${masked}` : "Ожидание 5-значного кода";
    if (data.resend_after_sec != null) _obStartResendCountdown(data.resend_after_sec);
    _obSetProgressStep(1);
  } else if (step === "waiting_2fa") {
    const lbl2 = document.getElementById("ob-tg-2fa-masked-lbl");
    if (lbl2) lbl2.textContent = masked ? `Номер: ${masked}` : "Подтверждение облачного пароля";
    const hintEl = document.getElementById("ob-tg-2fa-hint");
    if (hintEl) {
      if (data.password_hint) {
        hintEl.textContent = `Подсказка Telegram: ${data.password_hint}`;
        hintEl.style.display = "block";
      } else {
        hintEl.style.display = "none";
      }
    }
    _obSetProgressStep(1);
  } else if (step === "connecting_game" || step === "game_connect_error") {
    _obSetProgressStep(2);
  } else {
    _obSetProgressStep(0);
  }
  if (data.flood_wait_sec > 0) {
    _obStartFloodCountdown(data.flood_wait_sec);
  }
}

async function _obCheckChannelSubscription(silent = false) {
  const btn = document.getElementById("ob-btn-check-sub");
  if (btn && !silent) btn.disabled = true;
  if (!silent) _obSetError("");
  try {
    const res = await _obRequest("/account/subscription/check", { method: "POST", body: {} });
    if (res && res.subscribed) {
      await checkOnboardingGate({ onConnected: _obOnConnectedCb });
      return true;
    }
    if (!silent) {
      _obSetError(`Подписка на ${(res && res.channel_username) || "@obwak_channel"} пока не найдена. Подпишитесь и нажмите снова.`);
    }
    return false;
  } catch (e) {
    if (!silent) _obSetError(e.message || "Не удалось проверить подписку");
    return false;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function _obSyncServerOnboardingStatus() {
  const gate = document.getElementById("onboarding-gate");
  if (!gate || gate.style.display === "none") return;
  if (document.getElementById("ob-btn-check-sub")) {
    await _obCheckChannelSubscription(true);
    return;
  }
  try {
    const st = await _obRequest("/onboarding/status");
    if (!st) return;
    if (st.onboarding_step === "completed" || st.status === "active") {
      await _obHandleSuccess(st);
      return;
    }
    if (st.flow_id) _obActiveFlowId = st.flow_id;
    if (st.onboarding_step === "waiting_code" || st.onboarding_step === "waiting_2fa" || st.onboarding_step === "game_connect_error") {
      const phonePane = document.getElementById("ob-tg-phone-pane");
      const qrPane = document.getElementById("ob-tg-qr-pane");
      if (phonePane) phonePane.style.display = "flex";
      if (qrPane) qrPane.style.display = "none";
      document.querySelectorAll(".ob-tg-tab").forEach((t) => {
        t.classList.toggle("active", t.getAttribute("data-tg-mode") === "phone");
      });
      _obApplyPhoneStepUI(st.onboarding_step, st);
    }
  } catch (e) {}
}

function _obBindHandlers(me, isReconnect) {
  const btnReg = document.getElementById("ob-btn-register");
  if (btnReg) {
    btnReg.onclick = async () => {
      _obSetError("");
      btnReg.disabled = true;
      try {
        await _obRequest("/account/register", { method: "POST" });
        await checkOnboardingGate({ onConnected: _obOnConnectedCb });
      } catch (e) {
        _obSetError(e.message);
        btnReg.disabled = false;
      }
    };
  }

  const btnOpenChannel = document.getElementById("ob-btn-open-channel");
  if (btnOpenChannel) {
    btnOpenChannel.onclick = () => {
      const url = btnOpenChannel.getAttribute("data-url") || "https://t.me/obwak_channel";
      const tg = window.Telegram && window.Telegram.WebApp;
      if (tg && typeof tg.openTelegramLink === "function") {
        tg.openTelegramLink(url);
      } else {
        window.open(url, "_blank", "noopener,noreferrer");
      }
    };
  }

  const btnCheckSub = document.getElementById("ob-btn-check-sub");
  if (btnCheckSub) {
    btnCheckSub.onclick = async () => {
      await _obCheckChannelSubscription(false);
    };
  }

  const btnAcceptOffer = document.getElementById("ob-btn-accept-offer");
  if (btnAcceptOffer) {
    btnAcceptOffer.onclick = async () => {
      if (btnAcceptOffer.disabled || btnAcceptOffer.dataset.inFlight === "1") return;
      btnAcceptOffer.dataset.inFlight = "1";
      _obSetError("");
      btnAcceptOffer.disabled = true;
      const origTxt = btnAcceptOffer.textContent;
      btnAcceptOffer.textContent = "Сохранение...";
      try {
        await _obRequest("/account/accept-offer", { method: "POST", body: {} });
        await checkOnboardingGate({ onConnected: _obOnConnectedCb });
      } catch (e) {
        _obSetError(e.message);
        btnAcceptOffer.disabled = false;
        btnAcceptOffer.textContent = origTxt;
        btnAcceptOffer.dataset.inFlight = "0";
      }
    };
  }

  const btnRecheck = document.getElementById("ob-btn-recheck");
  if (btnRecheck) {
    btnRecheck.onclick = async () => {
      _obSetError("");
      await checkOnboardingGate({ onConnected: _obOnConnectedCb });
    };
  }

  const btnClose = document.getElementById("ob-btn-close-gate");
  if (btnClose) {
    btnClose.onclick = () => _obHideGate();
  }

  const btnInitData = document.getElementById("ob-btn-connect-initdata");
  if (btnInitData) {
    btnInitData.onclick = async () => {
      _obSetError("");
      const val = (document.getElementById("ob-initdata-input")?.value || "").trim();
      if (!val) {
        _obSetError("Вставьте ссылку или данные игры.");
        return;
      }
      btnInitData.disabled = true;
      try {
        const res = await _obRequest("/account/connect/init-data", {
          method: "POST",
          body: { raw_input: val },
        });
        await _obHandleSuccess(res);
      } catch (e) {
        _obSetError(e.message);
      } finally {
        btnInitData.disabled = false;
      }
    };
  }

  document.querySelectorAll(".ob-tg-tab").forEach((tab) => {
    tab.onclick = () => {
      const mode = tab.getAttribute("data-tg-mode");
      document.querySelectorAll(".ob-tg-tab").forEach((t) => t.classList.toggle("active", t === tab));
      const phonePane = document.getElementById("ob-tg-phone-pane");
      const qrPane = document.getElementById("ob-tg-qr-pane");
      if (phonePane) phonePane.style.display = mode === "phone" ? "flex" : "none";
      if (qrPane) qrPane.style.display = mode === "qr" ? "flex" : "none";
      if (mode !== "qr") _obStopQrPolling();
    };
  });

  async function _startPhoneWithNumber(phoneVal) {
    _obSetError("");
    try {
      const res = await _obRequest("/onboarding/phone/start", {
        method: "POST",
        body: { phone: phoneVal },
      });
      _obActiveFlowId = res.flow_id;
      _obApplyPhoneStepUI("waiting_code", res);
      _obNotify("Код отправлен в Telegram", "success");
    } catch (e) {
      _obSetError(e.message);
      if (e.floodWaitSec > 0) _obStartFloodCountdown(e.floodWaitSec);
    }
  }

  const btnRequestContact = document.getElementById("ob-btn-request-contact");
  if (btnRequestContact) {
    btnRequestContact.onclick = async () => {
      _obSetError("");
      const tgApp = window.Telegram && window.Telegram.WebApp;
      if (!tgApp || typeof tgApp.requestContact !== "function") {
        _obSetError("Ваш клиент не поддерживает быструю отправку контакта. Введите номер вручную ниже.");
        return;
      }
      btnRequestContact.disabled = true;
      try {
        tgApp.requestContact(async (ok, response) => {
          if (!ok) {
            btnRequestContact.disabled = false;
            return;
          }
          const directPhone = response && response.responseUnsafe && response.responseUnsafe.contact && response.responseUnsafe.contact.phone_number;
          if (directPhone) {
            await _startPhoneWithNumber(directPhone);
            btnRequestContact.disabled = false;
            return;
          }
          // Поллинг GET /onboarding/status (до 5 сек) для подхвата контакта из bot/handlers.py
          let foundPhone = null;
          for (let i = 0; i < 10; i += 1) {
            await new Promise((r) => setTimeout(r, 500));
            try {
              const st = await _obRequest("/onboarding/status");
              if (st && st.received_contact_phone) {
                foundPhone = st.received_contact_phone;
                break;
              }
            } catch (err) {}
          }
          if (foundPhone) {
            await _startPhoneWithNumber(foundPhone);
          } else {
            _obSetError("Не удалось получить номер автоматически. Введите номер вручную ниже.");
          }
          btnRequestContact.disabled = false;
        });
      } catch (e) {
        btnRequestContact.disabled = false;
        _obSetError("Введите номер вручную ниже.");
      }
    };
  }

  const btnSendCode = document.getElementById("ob-btn-tg-send-code");
  if (btnSendCode) {
    btnSendCode.onclick = async () => {
      const phone = (document.getElementById("ob-tg-phone")?.value || "").trim();
      btnSendCode.disabled = true;
      try {
        await _startPhoneWithNumber(phone);
      } finally {
        btnSendCode.disabled = false;
      }
    };
  }

  const btnVerifyCode = document.getElementById("ob-btn-tg-verify-code");
  if (btnVerifyCode) {
    btnVerifyCode.onclick = async () => {
      _obSetError("");
      const code = (document.getElementById("ob-tg-code")?.value || "").trim();
      btnVerifyCode.disabled = true;
      _obSetProgressStep(1);
      try {
        const res = await _obRequest("/onboarding/phone/verify", {
          method: "POST",
          body: { flow_id: _obActiveFlowId, code },
        });
        if (res.state === "awaiting_2fa" || res.status === "waiting_2fa") {
          _obApplyPhoneStepUI("waiting_2fa", res);
          _obNotify("Введите облачный пароль (2FA)", "info");
        } else if (res.status === "active" || res.onboarding_step === "completed") {
          _obSetProgressStep(3);
          await _obHandleSuccess(res);
        }
      } catch (e) {
        _obSetError(e.message);
        if (e.floodWaitSec > 0) _obStartFloodCountdown(e.floodWaitSec);
        if (e.code === "game_connect_retryable") {
          _obApplyPhoneStepUI("game_connect_error", {});
        }
      } finally {
        btnVerifyCode.disabled = false;
      }
    };
  }

  const btnVerify2fa = document.getElementById("ob-btn-tg-verify-2fa");
  if (btnVerify2fa) {
    btnVerify2fa.onclick = async () => {
      _obSetError("");
      const password = document.getElementById("ob-tg-2fa")?.value || "";
      btnVerify2fa.disabled = true;
      _obSetProgressStep(2);
      try {
        const res = await _obRequest("/onboarding/phone/2fa", {
          method: "POST",
          body: { flow_id: _obActiveFlowId, password },
        });
        if (res.status === "active" || res.onboarding_step === "completed") {
          _obSetProgressStep(3);
          await _obHandleSuccess(res);
        }
      } catch (e) {
        _obSetError(e.message);
        if (e.floodWaitSec > 0) _obStartFloodCountdown(e.floodWaitSec);
        if (e.code === "game_connect_retryable") {
          _obApplyPhoneStepUI("game_connect_error", {});
        }
      } finally {
        btnVerify2fa.disabled = false;
      }
    };
  }

  const btnToggle2fa = document.getElementById("ob-btn-toggle-2fa");
  if (btnToggle2fa) {
    btnToggle2fa.onclick = () => {
      const inp = document.getElementById("ob-tg-2fa");
      if (!inp) return;
      const isPwd = inp.type === "password";
      inp.type = isPwd ? "text" : "password";
      btnToggle2fa.textContent = isPwd ? "Скрыть" : "Показать";
    };
  }

  const btnResend = document.getElementById("ob-btn-tg-resend");
  if (btnResend) {
    btnResend.onclick = async () => {
      _obSetError("");
      btnResend.disabled = true;
      try {
        const res = await _obRequest("/onboarding/phone/resend", {
          method: "POST",
          body: { flow_id: _obActiveFlowId },
        });
        _obStartResendCountdown(res.resend_after_sec || 60);
        _obNotify("Код отправлен повторно", "success");
      } catch (e) {
        _obSetError(e.message);
        if (e.floodWaitSec > 0) _obStartResendCountdown(e.floodWaitSec);
      }
    };
  }

  async function _cancelPhoneFlow() {
    _obSetError("");
    _obStopCountdowns();
    try {
      await _obRequest("/onboarding/phone/cancel", {
        method: "POST",
        body: { flow_id: _obActiveFlowId },
      });
    } catch (e) {}
    _obActiveFlowId = null;
    _obApplyPhoneStepUI("choose_method", {});
  }

  const btnChangePhone = document.getElementById("ob-btn-tg-change-phone");
  if (btnChangePhone) btnChangePhone.onclick = _cancelPhoneFlow;
  const btnCancel2fa = document.getElementById("ob-btn-tg-2fa-cancel");
  if (btnCancel2fa) btnCancel2fa.onclick = _cancelPhoneFlow;

  const btnRetryGame = document.getElementById("ob-btn-retry-game");
  if (btnRetryGame) {
    btnRetryGame.onclick = async () => {
      _obSetError("");
      btnRetryGame.disabled = true;
      _obSetProgressStep(2);
      try {
        const res = await _obRequest("/onboarding/game/retry", { method: "POST" });
        if (res.status === "active" || res.onboarding_step === "completed") {
          _obSetProgressStep(3);
          await _obHandleSuccess(res);
        }
      } catch (e) {
        _obSetError(e.message);
      } finally {
        btnRetryGame.disabled = false;
      }
    };
  }

  const btnQrStart = document.getElementById("ob-btn-tg-qr-start");
  if (btnQrStart) {
    btnQrStart.onclick = async () => {
      _obSetError("");
      _obStopQrPolling();
      btnQrStart.disabled = true;
      try {
        const res = await _obRequest("/account/connect/tg/qr/start", { method: "POST" });
        _obActiveFlowId = res.flow_id;
        window._obCurrentQrUrl = res.qr_url || "";
        const box = document.getElementById("ob-tg-qr-box");
        const img = document.getElementById("ob-tg-qr-img");
        const copyBtn = document.getElementById("ob-btn-qr-copy");
        if (img) img.src = res.qr_svg_data_uri || "";
        if (copyBtn) {
          copyBtn.onclick = async () => {
            const urlVal = window._obCurrentQrUrl || "";
            if (!urlVal) return;
            try {
              if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(urlVal);
              } else {
                const ta = document.createElement("textarea");
                ta.value = urlVal;
                document.body.appendChild(ta);
                ta.select();
                document.execCommand("copy");
                document.body.removeChild(ta);
              }
              _obNotify("Ссылка скопирована", "success");
            } catch (err) {
              _obNotify("Не удалось скопировать ссылку", "error");
            }
          };
        }
        if (box) box.style.display = "flex";

        _obQrPollTimer = setInterval(async () => {
          if (!_obActiveFlowId) return;
          try {
            const p = await _obRequest("/account/connect/tg/qr/poll", {
              method: "POST",
              body: { flow_id: _obActiveFlowId },
            });
            if (p.state === "awaiting_qr" && p.qr_svg_data_uri) {
              if (img && img.src !== p.qr_svg_data_uri) {
                img.src = p.qr_svg_data_uri;
              }
              if (p.qr_url) window._obCurrentQrUrl = p.qr_url;
            } else if (p.state === "awaiting_2fa") {
              _obStopQrPolling();
              const w = document.getElementById("ob-tg-qr-2fa-wrap");
              if (w) w.style.display = "block";
            } else if (p.state === "completed" || p.status === "active") {
              await _obHandleSuccess(p);
            }
          } catch (err) {
            _obStopQrPolling();
            _obSetError(err.message);
          }
        }, 2000);
      } catch (e) {
        _obSetError(e.message);
      } finally {
        btnQrStart.disabled = false;
      }
    };
  }

  const btnQr2fa = document.getElementById("ob-btn-tg-qr-2fa");
  if (btnQr2fa) {
    btnQr2fa.onclick = async () => {
      _obSetError("");
      const pwd = document.getElementById("ob-tg-qr-2fa")?.value || "";
      btnQr2fa.disabled = true;
      try {
        const res = await _obRequest("/account/connect/tg/qr/poll", {
          method: "POST",
          body: { flow_id: _obActiveFlowId, password: pwd },
        });
        if (res.status === "active") {
          await _obHandleSuccess(res);
        }
      } catch (e) {
        _obSetError(e.message);
      } finally {
        btnQr2fa.disabled = false;
      }
    };
  }
}

function renderOnboardingGate(me, isReconnect) {
  const gate = document.getElementById("onboarding-gate");
  if (!gate) return;

  let html = "";
  if (!me.registered && !isReconnect) {
    html = _obRenderRegisterScreen(me);
  } else if (me.status === "waitlisted") {
    html = _obRenderWaitlistScreen(me);
  } else if (me.status === "suspended") {
    html = _obRenderSuspendedScreen();
  } else if (me && me.offer_accepted === false && !me.is_superadmin) {
    html = _obRenderOfferScreen(me);
  } else if (me && !me.is_superadmin && me.channel_sub_required && !me.channel_subscribed) {
    html = _obRenderSubscribeChannelScreen(me);
  } else if (isReconnect) {
    html = _obRenderConnectScreen(me, true);
  } else {
    html = _obRenderConnectScreen(me, false);
  }

  gate.innerHTML = html;
  gate.style.display = "flex";
  _obBindHandlers(me, Boolean(isReconnect));
  if (me && me.registered && me.status !== "waitlisted" && me.status !== "suspended" && me.offer_accepted !== false && !(me.channel_sub_required && !me.channel_subscribed)) {
    _obSyncServerOnboardingStatus();
  }
  if (!_obVisibilityBound && typeof document !== "undefined") {
    _obVisibilityBound = true;
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        _obSyncServerOnboardingStatus();
      }
    });
    if (typeof window !== "undefined") {
      window.addEventListener("focus", () => {
        _obSyncServerOnboardingStatus();
      });
    }
  }
}

async function openReconnectModal() {
  try {
    const me = await _obRequest("/account/me");
    renderOnboardingGate(me, true);
  } catch (e) {
    _obNotify(e.message || "Не удалось открыть окно подключения", "error");
  }
}

async function checkOnboardingGate(options) {
  const opts = options || {};
  _obOnConnectedCb = opts.onConnected || null;

  const btnReconnect = document.getElementById("btn-reconnect-game");
  if (btnReconnect && !btnReconnect._obBound) {
    btnReconnect._obBound = true;
    btnReconnect.addEventListener("click", () => {
      openReconnectModal();
    });
  }

  let hasAdminToken = false;
  try {
    hasAdminToken = Boolean(localStorage.getItem("prison_admin_token"));
  } catch (e) {}
  if (hasAdminToken) {
    _obHideGate();
    return { allowed: true };
  }

  const tgInit = typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp.initData : "");
  if (!tgInit) {
    _obHideGate();
    return { allowed: true };
  }

  try {
    const me = await _obRequest("/account/me");
    if (me && typeof window.setDemoModeContext === "function") {
      window.setDemoModeContext(Boolean(me.is_demo), me.demo_expires_at || null);
    }
    if (me && me.account_id != null) {
      _obSyncAccountCache(me.account_id);
    }
    if (me && me.registered && (me.is_superadmin === true || me.status === "active") && !me.requires_onboarding) {
      _obHideGate();
      if (me.subscription_paused && typeof window.renderSubscriptionPauseOverlay === "function") {
        window.renderSubscriptionPauseOverlay({
          paused: true,
          channel_username: me.channel_username,
          channel_url: me.channel_url,
          delete_in_sec: me.subscription_delete_in_sec,
        });
      }
      return { allowed: true, me };
    }
    if (me && me.subscription_paused && !me.is_superadmin) {
      _obHideGate();
      if (typeof window.renderSubscriptionPauseOverlay === "function") {
        window.renderSubscriptionPauseOverlay({
          paused: true,
          channel_username: me.channel_username,
          channel_url: me.channel_url,
          delete_in_sec: me.subscription_delete_in_sec,
        });
      }
      return { allowed: true, me };
    }
    _obClearLocalAccountCaches();
    renderOnboardingGate(me || { registered: false, status: "pending_auth", slots: {} }, false);
    return { allowed: false, me };
  } catch (e) {
    _obClearLocalAccountCaches();
    const errMsg = String((e && e.message) || "");
    const isAuthErr = e && (e.status === 401 || e.status === 403);
    const isUnregistered = errMsg.includes("account_deleted_or_unregistered");
    if (isAuthErr && !isUnregistered && typeof window.showAuthRecoveryModal === "function" && typeof window.isTelegramMiniAppContext === "function" && window.isTelegramMiniAppContext()) {
      window.showAuthRecoveryModal({ inTelegram: true });
      return { allowed: false };
    }
    renderOnboardingGate({ registered: false, status: "pending_auth", slots: {} }, false);
    return { allowed: false };
  }
}

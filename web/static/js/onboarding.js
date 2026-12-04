/* ============================================================================
   Окна доступа, листа ожидания и гибридного онбординга (initData + Telegram)
   ============================================================================ */

let _obQrPollTimer = null;
let _obActiveFlowId = null;
let _obOnConnectedCb = null;

function _obEscapeHtml(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function _obHeaders(extra) {
  const h = Object.assign({ "Content-Type": "application/json" }, extra || {});
  const tgInit = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp.initData : "";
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
    throw new Error(msg);
  }
  return data;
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
  const gate = document.getElementById("onboarding-gate");
  if (gate) {
    gate.style.display = "none";
    gate.innerHTML = "";
  }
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
  const pos = me.waitlist_position != null ? `#${me.waitlist_position}` : "#-";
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

      <div class="ob-method-grid">
        <div class="ob-card">
          <div class="ob-card-head">
            <span class="ob-card-title">Через ссылку из игры (initData)</span>
            <span class="ob-badge">Без входа в Telegram</span>
          </div>
          <p class="ob-card-desc">Автопродление работает само; обновить ссылку нужно только при редком сбросе сессии игрой.</p>
          <textarea id="ob-initdata-input" class="ob-textarea" rows="3" placeholder="Вставьте полную ссылку с tgWebAppData=... или строку initData"></textarea>
          <details class="ob-guide">
            <summary>Как получить ссылку за 10 секунд (3 шага)</summary>
            <ol>
              <li>Откройте игру в Telegram (Desktop или Web).</li>
              <li>Нажмите правой кнопкой / в меню WebView выберите «Копировать ссылку» или скопируйте URL с tgWebAppData.</li>
              <li>Вставьте ссылку в поле выше и нажмите «Подключить игру».</li>
            </ol>
          </details>
          <button type="button" id="ob-btn-connect-initdata" class="btn btn-primary ob-btn-full">Подключить игру</button>
        </div>

        <div class="ob-card">
          <div class="ob-card-head">
            <span class="ob-card-title">Через Telegram (код или QR)</span>
            <span class="ob-badge ob-badge-accent">Полный автопилот</span>
          </div>
          <p class="ob-card-desc">Не нужно искать ссылку вручную, бот сам восстановит доступ даже после сброса сессии игрой. Личные чаты не читаются, сессию можно отключить в настройках Telegram.</p>

          ${telethonOk ? `
          <div class="ob-tg-tabs">
            <button type="button" class="ob-tg-tab active" data-tg-mode="phone">По номеру и коду</button>
            <button type="button" class="ob-tg-tab" data-tg-mode="qr">По QR-коду</button>
          </div>

          <div id="ob-tg-phone-pane" class="ob-tg-pane">
            <input type="tel" id="ob-tg-phone" class="ob-input" placeholder="+7 999 123-45-67 или 9991234567">
            <button type="button" id="ob-btn-tg-send-code" class="btn btn-primary ob-btn-full">Отправить код</button>

            <div id="ob-tg-code-step" style="display:none;">
              <input type="text" id="ob-tg-code" class="ob-input" placeholder="Код из Telegram">
              <div id="ob-tg-2fa-wrap" style="display:none;">
                <input type="password" id="ob-tg-2fa" class="ob-input" placeholder="Облачный пароль (2FA)">
              </div>
              <button type="button" id="ob-btn-tg-verify-code" class="btn btn-primary ob-btn-full">Подтвердить вход</button>
            </div>
          </div>

          <div id="ob-tg-qr-pane" class="ob-tg-pane" style="display:none;">
            <button type="button" id="ob-btn-tg-qr-start" class="btn btn-primary ob-btn-full">Показать QR-код</button>
            <div id="ob-tg-qr-box" class="ob-qr-box" style="display:none;">
              <img id="ob-tg-qr-img" alt="QR для входа в Telegram" class="ob-qr-img">
              <div class="ob-qr-hint">Отсканируйте QR-код на другом устройстве: Telegram -> Настройки -> Устройства -> Подключить устройство. Код обновляется автоматически.</div>
              <button type="button" id="ob-btn-qr-copy" class="btn btn-secondary btn-sm">Скопировать ссылку</button>
              <div id="ob-tg-qr-2fa-wrap" style="display:none; width:100%;">
                <input type="password" id="ob-tg-qr-2fa" class="ob-input" placeholder="Облачный пароль (2FA)">
                <button type="button" id="ob-btn-tg-qr-2fa" class="btn btn-primary ob-btn-full">Подтвердить 2FA</button>
              </div>
            </div>
          </div>
          ` : `<div class="ob-warn">Вход через Telegram на сервере отключен - используйте способ через ссылку из игры.</div>`}
        </div>
      </div>
    </div>
  `;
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

  const btnSendCode = document.getElementById("ob-btn-tg-send-code");
  if (btnSendCode) {
    btnSendCode.onclick = async () => {
      _obSetError("");
      const phone = (document.getElementById("ob-tg-phone")?.value || "").trim();
      btnSendCode.disabled = true;
      try {
        const res = await _obRequest("/account/connect/tg/phone/start", {
          method: "POST",
          body: { phone },
        });
        _obActiveFlowId = res.flow_id;
        const step = document.getElementById("ob-tg-code-step");
        if (step) step.style.display = "flex";
        _obNotify("Код отправлен в Telegram", "success");
      } catch (e) {
        _obSetError(e.message);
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
      const password = document.getElementById("ob-tg-2fa")?.value || "";
      btnVerifyCode.disabled = true;
      try {
        const res = await _obRequest("/account/connect/tg/phone/verify", {
          method: "POST",
          body: { flow_id: _obActiveFlowId, code, password: password || undefined },
        });
        if (res.state === "awaiting_2fa") {
          const wrap = document.getElementById("ob-tg-2fa-wrap");
          if (wrap) wrap.style.display = "block";
          _obNotify("Введите облачный пароль (2FA)", "info");
        } else if (res.status === "active") {
          await _obHandleSuccess(res);
        }
      } catch (e) {
        _obSetError(e.message);
      } finally {
        btnVerifyCode.disabled = false;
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
  if (isReconnect) {
    html = _obRenderConnectScreen(me, true);
  } else if (!me.registered) {
    html = _obRenderRegisterScreen(me);
  } else if (me.status === "waitlisted") {
    html = _obRenderWaitlistScreen(me);
  } else if (me.status === "suspended") {
    html = _obRenderSuspendedScreen();
  } else {
    html = _obRenderConnectScreen(me, false);
  }

  gate.innerHTML = html;
  gate.style.display = "flex";
  _obBindHandlers(me, Boolean(isReconnect));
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

  const tgInit = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp.initData : "";
  if (!tgInit) {
    _obHideGate();
    return { allowed: true };
  }

  try {
    const me = await _obRequest("/account/me");
    if (me && me.account_id != null) {
      _obSyncAccountCache(me.account_id);
    }
    if (me.is_superadmin === true || me.status === "active") {
      _obHideGate();
      return { allowed: true, me };
    }
    renderOnboardingGate(me, false);
    return { allowed: false, me };
  } catch (e) {
    return { allowed: true };
  }
}

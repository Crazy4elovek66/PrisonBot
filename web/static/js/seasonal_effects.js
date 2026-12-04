/**
 * Seasonal Effects Controller (Winter GPU Snow)
 * Renders 20 lightweight DOM flakes animated strictly on the GPU compositor thread via CSS translate3d.
 */
(function (global) {
  "use strict";

  const LAYER_ID = "seasonal-snow-layer";
  const PARTICLE_COUNT = 20;

  let _layer = null;
  let _running = false;
  let _listenersBound = false;

  function prefersReducedMotion() {
    try {
      return Boolean(
        global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches
      );
    } catch (_) {
      return false;
    }
  }

  function buildSnowLayer() {
    const container = document.createElement("div");
    container.id = LAYER_ID;
    container.setAttribute("aria-hidden", "true");
    const frag = document.createDocumentFragment();
    for (let i = 0; i < PARTICLE_COUNT; i++) {
      const flake = document.createElement("span");
      flake.className = "winter-flake";
      const xPct = ((i + 0.5) * (100 / PARTICLE_COUNT) + (Math.random() - 0.5) * 4).toFixed(2);
      const sizePx = (2 + Math.random() * 2.4).toFixed(2);
      const opacity = (0.18 + Math.random() * 0.28).toFixed(3);
      const durationSec = (11 + Math.random() * 9).toFixed(2);
      const delaySec = (-Math.random() * 18).toFixed(2);
      const driftPx = ((Math.random() > 0.5 ? 1 : -1) * (10 + Math.random() * 18)).toFixed(1);
      flake.style.setProperty("--flake-x", `${xPct}%`);
      flake.style.setProperty("--flake-size", `${sizePx}px`);
      flake.style.setProperty("--flake-opacity", opacity);
      flake.style.setProperty("--flake-duration", `${durationSec}s`);
      flake.style.setProperty("--flake-delay", `${delaySec}s`);
      flake.style.setProperty("--flake-drift", `${driftPx}px`);
      frag.appendChild(flake);
    }
    container.appendChild(frag);
    return container;
  }

  function syncVisibilityPause() {
    if (!_layer) return;
    if (document.hidden) {
      _layer.classList.add("paused");
    } else {
      _layer.classList.remove("paused");
    }
  }

  function start() {
    if (prefersReducedMotion()) {
      stop();
      return;
    }
    if (!document || !document.body) return;

    if (!_layer || !_layer.parentNode) {
      _layer = document.getElementById(LAYER_ID);
      if (!_layer) {
        _layer = buildSnowLayer();
        document.body.insertBefore(_layer, document.body.firstChild);
      }
    }

    if (!_listenersBound) {
      document.addEventListener("visibilitychange", syncVisibilityPause);
      _listenersBound = true;
    }

    _running = true;
    syncVisibilityPause();
  }

  function stop() {
    _running = false;
    if (_listenersBound) {
      document.removeEventListener("visibilitychange", syncVisibilityPause);
      _listenersBound = false;
    }
    if (_layer && _layer.parentNode) {
      _layer.parentNode.removeChild(_layer);
    }
    const orphan = document && document.getElementById(LAYER_ID);
    if (orphan && orphan.parentNode) {
      orphan.parentNode.removeChild(orphan);
    }
    _layer = null;
  }

  function apply(config) {
    const cfg = config && typeof config === "object" ? config : {};
    const isWinter = cfg.season === "winter" && cfg.winter_snow !== false;
    if (isWinter) {
      start();
    } else {
      stop();
    }
  }

  global.SeasonalEffects = {
    apply: apply,
    stop: stop,
  };
})(window);

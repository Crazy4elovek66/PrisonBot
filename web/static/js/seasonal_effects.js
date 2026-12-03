/**
 * Seasonal Effects Controller (Winter subtle snow)
 * Draws 20 soft translucent particles on a fixed pointer-events:none canvas behind UI.
 */
(function (global) {
  "use strict";

  const CANVAS_ID = "seasonal-snow-canvas";
  const PARTICLE_COUNT = 20;

  let _canvas = null;
  let _ctx = null;
  let _rafId = null;
  let _particles = [];
  let _running = false;
  let _pausedByVisibility = false;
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

  function resizeCanvas() {
    if (!_canvas) return;
    const dpr = Math.min(global.devicePixelRatio || 1, 2);
    const w = Math.max(1, global.innerWidth || 360);
    const h = Math.max(1, global.innerHeight || 640);
    _canvas.width = Math.floor(w * dpr);
    _canvas.height = Math.floor(h * dpr);
    if (_ctx) {
      _ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
  }

  function createParticles() {
    const w = Math.max(1, global.innerWidth || 360);
    const h = Math.max(1, global.innerHeight || 640);
    _particles = [];
    for (let i = 0; i < PARTICLE_COUNT; i++) {
      _particles.push({
        x: Math.random() * w,
        y: Math.random() * h,
        r: 1.0 + Math.random() * 1.6,
        alpha: 0.15 + Math.random() * 0.27,
        speedY: 0.22 + Math.random() * 0.42,
        driftPhase: Math.random() * Math.PI * 2,
        driftSpeed: 0.008 + Math.random() * 0.014,
        driftAmp: 0.22 + Math.random() * 0.35,
      });
    }
  }

  function step() {
    if (!_running || _pausedByVisibility || !_ctx || !_canvas) {
      _rafId = null;
      return;
    }
    const w = Math.max(1, global.innerWidth || 360);
    const h = Math.max(1, global.innerHeight || 640);

    _ctx.clearRect(0, 0, w, h);
    for (let i = 0; i < _particles.length; i++) {
      const p = _particles[i];
      p.y += p.speedY;
      p.driftPhase += p.driftSpeed;
      p.x += Math.sin(p.driftPhase) * p.driftAmp;

      if (p.y > h + 6) {
        p.y = -6;
        p.x = Math.random() * w;
      }
      if (p.x > w + 6) p.x = -6;
      if (p.x < -6) p.x = w + 6;

      _ctx.beginPath();
      _ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      _ctx.fillStyle = "rgba(220, 238, 255, " + p.alpha.toFixed(3) + ")";
      _ctx.fill();
    }

    _rafId = global.requestAnimationFrame(step);
  }

  function onVisibilityChange() {
    if (!_running) return;
    if (document.hidden) {
      _pausedByVisibility = true;
      if (_rafId !== null) {
        global.cancelAnimationFrame(_rafId);
        _rafId = null;
      }
    } else {
      _pausedByVisibility = false;
      if (_rafId === null) {
        _rafId = global.requestAnimationFrame(step);
      }
    }
  }

  function start() {
    if (prefersReducedMotion()) {
      stop();
      return;
    }
    if (!document || !document.body) return;

    if (!_canvas) {
      _canvas = document.getElementById(CANVAS_ID);
      if (!_canvas) {
        _canvas = document.createElement("canvas");
        _canvas.id = CANVAS_ID;
        _canvas.setAttribute("aria-hidden", "true");
        _canvas.style.cssText =
          "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:1;";
        document.body.insertBefore(_canvas, document.body.firstChild);
      }
      _ctx = _canvas.getContext("2d");
    }

    resizeCanvas();
    if (!_particles.length) {
      createParticles();
    }

    if (!_listenersBound) {
      global.addEventListener("resize", resizeCanvas);
      document.addEventListener("visibilitychange", onVisibilityChange);
      _listenersBound = true;
    }

    _running = true;
    _pausedByVisibility = Boolean(document.hidden);
    if (!_pausedByVisibility && _rafId === null) {
      _rafId = global.requestAnimationFrame(step);
    }
  }

  function stop() {
    _running = false;
    _pausedByVisibility = false;
    if (_rafId !== null) {
      global.cancelAnimationFrame(_rafId);
      _rafId = null;
    }
    if (_listenersBound) {
      global.removeEventListener("resize", resizeCanvas);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      _listenersBound = false;
    }
    if (_canvas && _canvas.parentNode) {
      _canvas.parentNode.removeChild(_canvas);
    }
    _canvas = null;
    _ctx = null;
    _particles = [];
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

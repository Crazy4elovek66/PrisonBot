/* ============================================================================
   SIMPLE & SAFE MODAL SCROLL LOCK (Overlay-Scoped, No body position:fixed)
   ============================================================================ */
(function (globalScope) {
  const OVERLAY_SELECTOR = ".modal-overlay, #terms-modal-overlay, #auth-modal, #friends-cleanup-modal, #poker-soap-modal, #drawer-overlay";
  const SCROLLABLE_CLASS_RE = /\b(boss-menu-list|modal-body|version-modal-body|terms-modal-body|boss-strategy-chain|drawer-nav)\b/;

  let _isLocked = false;
  let _observer = null;
  let _initialized = false;
  const _boundOverlays = typeof WeakSet === "function" ? new WeakSet() : null;

  function _getDoc() {
    return globalScope.document || null;
  }

  function isOverlayTrulyVisible(el) {
    if (!el) return false;
    try {
      if (typeof el.hasAttribute === "function" && el.hasAttribute("hidden")) {
        return false;
      }
      if (el.classList && el.classList.contains("hidden")) {
        return false;
      }
      let cs = null;
      if (typeof globalScope.getComputedStyle === "function") {
        cs = globalScope.getComputedStyle(el);
      }
      const styleObj = cs || el.style || {};
      const displayVal = String(styleObj.display || (el.style && el.style.display) || "").trim().toLowerCase();
      if (!displayVal || displayVal === "none") {
        return false;
      }
      const visVal = String(styleObj.visibility || (el.style && el.style.visibility) || "visible").trim().toLowerCase();
      if (visVal === "hidden" || visVal === "collapse") {
        return false;
      }
      const peVal = String(styleObj.pointerEvents || (el.style && el.style.pointerEvents) || "auto").trim().toLowerCase();
      if (peVal === "none") {
        return false;
      }
      const rawOpacity = styleObj.opacity !== undefined && styleObj.opacity !== ""
        ? styleObj.opacity
        : (el.style && el.style.opacity !== undefined && el.style.opacity !== "" ? el.style.opacity : "1");
      const opacityNum = parseFloat(String(rawOpacity));
      if (!Number.isNaN(opacityNum) && opacityNum <= 0.05) {
        return false;
      }
      if (typeof el.getBoundingClientRect === "function") {
        const rect = el.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) {
          return false;
        }
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  function getVisibleOverlays() {
    const doc = _getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return [];
    const nodes = doc.querySelectorAll(OVERLAY_SELECTOR);
    const visible = [];
    for (let i = 0; i < nodes.length; i += 1) {
      if (isOverlayTrulyVisible(nodes[i])) {
        visible.push(nodes[i]);
      }
    }
    return visible;
  }

  function _isScrollableNode(el) {
    if (!el || el.nodeType !== 1) return false;
    const cls = typeof el.className === "string" ? el.className : "";
    let overflowY = "";
    if (typeof globalScope.getComputedStyle === "function") {
      try {
        overflowY = String(globalScope.getComputedStyle(el).overflowY || "").toLowerCase();
      } catch (_) {}
    }
    if (!overflowY && el.style) {
      overflowY = String(el.style.overflowY || "").toLowerCase();
    }
    const isScrollOverflow = overflowY === "auto" || overflowY === "scroll";
    if (!isScrollOverflow && !SCROLLABLE_CLASS_RE.test(cls)) {
      return false;
    }
    const sh = Number(el.scrollHeight || 0);
    const ch = Number(el.clientHeight || 0);
    return sh > ch + 1;
  }

  function _findScrollableInsideOverlay(target, overlayEl, doc) {
    let cur = target;
    while (cur && cur !== overlayEl && cur !== doc && cur !== doc.body && cur !== doc.documentElement) {
      if (_isScrollableNode(cur)) {
        return cur;
      }
      cur = cur.parentElement || cur.parentNode;
    }
    return null;
  }

  function _handleOverlayScrollEvent(e, overlayEl) {
    if (!e || !isOverlayTrulyVisible(overlayEl)) return;
    if (e.touches && e.touches.length > 1) return;
    const doc = _getDoc();
    if (!doc) return;
    const scrollable = _findScrollableInsideOverlay(e.target, overlayEl, doc);
    if (!scrollable) {
      if (typeof e.preventDefault === "function") {
        e.preventDefault();
      }
    }
  }

  function _bindOverlayElement(el) {
    if (!el || typeof el.addEventListener !== "function") return;
    if (_boundOverlays && _boundOverlays.has(el)) return;
    if (_boundOverlays) _boundOverlays.add(el);

    el.addEventListener("touchmove", (e) => _handleOverlayScrollEvent(e, el), { passive: false });
    el.addEventListener("wheel", (e) => _handleOverlayScrollEvent(e, el), { passive: false });
  }

  function _bindAllOverlays() {
    const doc = _getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    const nodes = doc.querySelectorAll(OVERLAY_SELECTOR);
    for (let i = 0; i < nodes.length; i += 1) {
      _bindOverlayElement(nodes[i]);
    }
  }

  function syncModalScrollLock() {
    const doc = _getDoc();
    if (!doc) return false;
    _bindAllOverlays();
    const shouldLock = getVisibleOverlays().length > 0;
    _isLocked = shouldLock;
    if (doc.documentElement && doc.documentElement.classList) {
      doc.documentElement.classList.toggle("modal-open", shouldLock);
    }
    if (doc.body && doc.body.classList) {
      doc.body.classList.toggle("modal-open", shouldLock);
    }
    return _isLocked;
  }

  function initModalScrollLock() {
    const doc = _getDoc();
    if (!doc || _initialized) return;
    _initialized = true;

    _bindAllOverlays();

    if (typeof doc.addEventListener === "function") {
      doc.addEventListener("keydown", (ev) => {
        if (ev && ev.key === "Escape") {
          setTimeout(syncModalScrollLock, 0);
        }
      });
    }

    if (typeof globalScope.MutationObserver === "function" && doc.body) {
      _observer = new globalScope.MutationObserver(() => {
        syncModalScrollLock();
      });
      _observer.observe(doc.body, {
        attributes: true,
        attributeFilter: ["style", "class", "hidden"],
        subtree: true,
      });
    }

    syncModalScrollLock();
  }

  globalScope.syncModalScrollLock = syncModalScrollLock;
  globalScope.isModalScrollLocked = () => _isLocked;
  globalScope.ModalScrollLock = {
    init: initModalScrollLock,
    sync: syncModalScrollLock,
    isOverlayTrulyVisible,
    getVisibleOverlays,
    hasOpenModal: () => getVisibleOverlays().length > 0,
    isLocked: () => _isLocked,
    _handleOverlayScrollEvent,
  };

  const doc = _getDoc();
  if (doc) {
    if (doc.readyState === "loading" && typeof doc.addEventListener === "function") {
      doc.addEventListener("DOMContentLoaded", initModalScrollLock);
    } else {
      initModalScrollLock();
    }
  }
})(typeof window !== "undefined" ? window : globalThis);

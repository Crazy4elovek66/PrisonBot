/**
 * PRISONBOT WEBAPP CONTROLLER
 * Full SPA controller for player profile, bosses, prisons, routine, notifications & settings.
 */

const API_BASE = "/api/v1";
const ASSET_VERSION = "20261207_03";

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeNewsHtml(rawHtml) {
  if (!rawHtml) return "";
  const tpl = document.createElement("template");
  tpl.innerHTML = String(rawHtml);
  const allowedTags = new Set(["B", "STRONG", "I", "EM", "U", "S", "CODE", "PRE", "BLOCKQUOTE", "BR", "P", "A"]);
  const walk = (node) => {
    for (const child of Array.from(node.childNodes)) {
      if (child.nodeType === 1) {
        if (!allowedTags.has(child.tagName)) {
          const text = document.createTextNode(child.textContent || "");
          node.replaceChild(text, child);
          continue;
        }
        for (const attr of Array.from(child.attributes)) {
          const aname = attr.name.toLowerCase();
          if (child.tagName === "A" && aname === "href") {
            const hrefVal = (attr.value || "").trim();
            if (!/^(https?:\/\/|tg:\/\/)/i.test(hrefVal)) {
              child.removeAttribute("href");
            } else {
              child.setAttribute("target", "_blank");
              child.setAttribute("rel", "noopener noreferrer");
            }
          } else if (child.tagName === "A" && (aname === "target" || aname === "rel")) {
            continue;
          } else {
            child.removeAttribute(attr.name);
          }
        }
        walk(child);
      } else if (child.nodeType !== 3) {
        node.removeChild(child);
      }
    }
  };
  walk(tpl.content);
  return tpl.innerHTML;
}

// Original Game Assets Icons Map
const GAME_ICONS = {
  rubles: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`,
  soap: `/static/assets/icons/soap.webp?v=${ASSET_VERSION}`,
  sugar: `/static/assets/icons/sugar.webp?v=${ASSET_VERSION}`,
  cigarettes: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`,
  sprats: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`,
  stew: `/static/assets/icons/stew.webp?v=${ASSET_VERSION}`,
  paper: "/static/assets/icons/paper.webp?v=2",
  knife: "/static/assets/icons/knife.webp",
  poison: "/static/assets/icons/poison.webp",
  gunshot: "/static/assets/icons/gunshot.webp",
  energy: "/static/assets/icons/energy.webp",
  authority: `/static/assets/icons/authority.webp?v=${ASSET_VERSION}`,
  respect: "/static/assets/icons/respect.webp",
  rating: "/static/assets/icons/respect.webp",
  biceps: `/static/assets/icons/game_biceps.webp?v=${ASSET_VERSION}`,
  keys: "/static/assets/icons/keys.webp",
  talents: "/static/assets/icons/talents.webp?v=2",
  boss: `/static/assets/icons/boss.webp?v=${ASSET_VERSION}`,
  vote: "/static/assets/icons/vote.webp",
  punchChest: "/static/assets/icons/punchChest.webp",
  kickBalls: "/static/assets/icons/kickBalls.webp",
  pokeEyes: "/static/assets/icons/pokeEyes.webp",
  kneeEar: "/static/assets/icons/kneeEar.webp",
  kolsik: "/static/assets/icons/kolsik.webp",
  baul: "/static/assets/icons/baul.webp",
  stash: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`,
  stashed_gear: `/static/assets/icons/stashed_gear.webp?v=${ASSET_VERSION}`,
  complect: `/static/assets/icons/complect.webp?v=${ASSET_VERSION}`,
  room_reward: `/static/assets/icons/room_reward.webp?v=${ASSET_VERSION}`,
  podogrev: `/static/assets/icons/podogrev.webp?v=${ASSET_VERSION}`,
  combo: "/static/assets/icons/combo.webp",
};

const UI_SVG_ICONS = {
  check: '<path d="M20 6 9 17l-5-5"/>',
  checkDouble: '<path d="M18 6 7 17l-5-5"/><path d="m22 10-7.5 7.5L13 16"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',
  clock: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M9 2h6"/>',
  bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
  lock: '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  unlock: '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 9.9-1"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  "alert-triangle": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  gift: '<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13"/><path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/>',
  dice: '<rect width="12" height="12" x="2" y="10" rx="2"/><path d="m17.92 14 3.5-3.5a2.24 2.24 0 0 0 0-3l-5-4.92a2.24 2.24 0 0 0-3 0L10 6"/>',
  cards: '<rect width="12" height="16" x="4" y="4" rx="2"/><path d="m16 6 4 2-3 12-4-1"/>',
  flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  trophy: '<path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  "shield-check": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
  crown: '<path d="m2 4 3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/>',
  authority: '<path d="m2 4 3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/>',
  zap: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  bolt: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="M2 12h2"/><path d="M20 12h2"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
  sword: '<polyline points="14.5 17.5 3 6 3 3 6 3 17.5 14.5"/><line x1="13" x2="19" y1="19" y2="13"/><line x1="16" x2="20" y1="16" y2="20"/>',
  swords: '<polyline points="14.5 17.5 3 6 3 3 6 3 17.5 14.5"/><line x1="13" x2="19" y1="19" y2="13"/><line x1="16" x2="20" y1="16" y2="20"/>',
  clipboard: '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  pause: '<rect width="4" height="16" x="6" y="4"/><rect width="4" height="16" x="14" y="4"/>',
  square: '<rect width="14" height="14" x="5" y="5" rx="2"/>',
  dot: '<circle cx="12" cy="12" r="5" fill="currentColor"/>',
  chain: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  radar: '<path d="M19.07 4.93A10 10 0 0 0 6.99 3.34"/><path d="M4 6h.01"/><path d="M2.29 9.62A10 10 0 1 0 21.31 8.35"/><circle cx="12" cy="12" r="2"/>',
  castle: '<path d="M22 20v-9H2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2Z"/><path d="M18 11V4H6v7"/>',
  news: '<path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2"/>',
  ban: '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
  user: '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
  "user-minus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="22" x2="16" y1="11" y2="11"/>',
  "user-plus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/>',
  "user-check": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><polyline points="16 11 18 13 22 9"/>',
  eye: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  filter: '<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>',
  refresh: '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
  pin: '<line x1="12" x2="12" y1="17" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/>',
  star: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
  edit: '<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="m15 5 4 4"/>',
  save: '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/>',
  copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  "external-link": '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  calendar: '<rect width="18" height="18" x="3" y="4" rx="2"/><line x1="3" x2="21" y1="10" y2="10"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  "chevron-down": '<path d="m6 9 6 6 6-6"/>',
  "chevron-right": '<path d="m9 18 6-6-6-6"/>',
};
const UI_SVG_PATHS = UI_SVG_ICONS;

function renderUiSvgIcon(name, options = {}) {
  const opts = typeof options === "number" ? { size: options } : (options || {});
  const size = Number(opts.size) > 0 ? Number(opts.size) : 15;
  const className = opts.className ? `ui-svg-icon ${String(opts.className).trim()}` : "ui-svg-icon";
  const filled = Boolean(opts.filled);
  let paths = UI_SVG_ICONS[name];
  if (!paths) {
    if (typeof console !== "undefined" && typeof console.warn === "function") {
      console.warn("[UI_SVG_ICONS] Unknown icon:", name);
    }
    paths = '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2" fill="currentColor"/>';
  }
  const fillAttr = filled ? "currentColor" : "none";
  return `<svg class="${className}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${fillAttr}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
}

function renderUiIcon(name, size = 14) {
  return renderUiSvgIcon(name, { size });
}

function getDropIconHtml(drop) {
  const k = String((drop && (drop.kind || drop.type)) || "").toLowerCase();
  if (k === "stashed_gear" || k === "stash_gear") {
    return gameIcon("stashed_gear", "Заныканный шмот", "game-icon-sm");
  }
  if (k === "stash" || k === "collection" || k === "nycka") {
    return gameIcon("stash", "Нычка", "game-icon-sm");
  }
  if (k === "tattoo" || k === "tattoo_set") {
    return gameIcon("kolsik", "Наколка", "game-icon-sm");
  }
  if (k === "clothing" || k === "clothing_set" || k === "complect") {
    return gameIcon("complect", "Шмот", "game-icon-sm");
  }
  if (k === "room" || k === "camera") {
    return gameIcon("room_reward", "Хата", "game-icon-sm");
  }
  return renderUiIcon("gift", 14);
}

function getAppBasePrefix() {
  if (typeof window !== "undefined" && window.location && (window.location.pathname === "/prison" || window.location.pathname.startsWith("/prison/"))) {
    return "/prison";
  }
  return "";
}

function resolveAppAssetUrl(rawUrl) {
  if (!rawUrl) return "";
  let u = String(rawUrl).trim();
  if (!u) return "";
  if (/^data:/i.test(u)) return u;

  const cdnPrefix = "https://oldprison-prod-assets-cdn-yandex.luckygem.online/";
  if (u.startsWith(cdnPrefix)) {
    u = "api/v1/assets/proxy?path=" + u.slice(cdnPrefix.length).replace(/^\/+/, "");
  } else if (/^https?:\/\//i.test(u)) {
    try {
      const parsed = new URL(u);
      if (typeof window !== "undefined" && window.location && parsed.origin === window.location.origin && (parsed.pathname.includes("assets/proxy") || parsed.pathname.includes("/prison/"))) {
        u = parsed.pathname + parsed.search + parsed.hash;
      } else {
        return u;
      }
    } catch (e) {
      return u;
    }
  }

  let cleanPath = u.replace(/^(?:\.\/)+/, "").replace(/^\/+/, "");
  while (/^prison(?:\/|$)/i.test(cleanPath)) {
    cleanPath = cleanPath.replace(/^prison\/?/i, "");
  }
  if (!cleanPath) return "";
  if (/(?:^|\/)assets\/icons\/[^?#]+\.(?:webp|png|ico|svg)(?:$|\?|#)/i.test(cleanPath) && !/assets\/proxy/i.test(cleanPath)) {
    const ver = (typeof ASSET_VERSION !== "undefined" ? ASSET_VERSION : "20261126_03");
    const [pathAndQuery, hashPart] = cleanPath.split("#");
    const qIdx = pathAndQuery.indexOf("?");
    const pathOnly = qIdx >= 0 ? pathAndQuery.slice(0, qIdx) : pathAndQuery;
    const rawQuery = qIdx >= 0 ? pathAndQuery.slice(qIdx + 1) : "";
    const params = new URLSearchParams(rawQuery);
    params.set("v", ver);
    cleanPath = `${pathOnly}?${params.toString()}${hashPart ? "#" + hashPart : ""}`;
  }
  const base = getAppBasePrefix();
  return `${base}/${cleanPath}`;
}

function resolveAssetUrl(rawUrl) {
  return resolveAppAssetUrl(rawUrl);
}

const _failedAvatarUrls = new Set();

function buildAvatarFallbackSvg(initial = "?") {
  const ch = String(initial || "?").trim().charAt(0).toUpperCase() || "?";
  const safeCh = ch.replace(/[<>&"']/g, "");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40"><rect width="40" height="40" rx="20" fill="#27272a"/><text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" fill="#a1a1aa" font-family="system-ui,sans-serif" font-size="16" font-weight="700">${safeCh}</text></svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

function resolvePlayerAvatarUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") return "";
  const u = rawUrl.trim();
  if (!u || _failedAvatarUrls.has(u)) return "";
  if (/^data:image\//i.test(u)) return u;

  // Голые имена файлов вроде "8668683578.png" или "9000000000521527_1796665945511.png" не запрашиваем
  if (!u.includes("/") && /\.(png|jpe?g|webp|gif|svg)$/i.test(u)) {
    return "";
  }
  // Относительные пути без ведущего "/" (например "prison/avatars/...") бьют 404 на корень домена
  if (/^prison\/avatars\//i.test(u)) {
    return "";
  }

  let resolved = "";
  if (/^https?:\/\//i.test(u)) {
    resolved = u;
  } else if (u.startsWith("/static/") || u.startsWith("/prison/") || u.startsWith("/api/v1/assets/proxy")) {
    resolved = resolveAppAssetUrl(u);
  } else {
    return "";
  }

  if (!resolved || _failedAvatarUrls.has(resolved)) return "";
  return resolved;
}

function handlePlayerAvatarError(imgEl, rawUrl = "", initial = "?") {
  if (!imgEl) return;
  imgEl.onerror = null;
  if (rawUrl) _failedAvatarUrls.add(String(rawUrl).trim());
  if (imgEl.dataset && imgEl.dataset.avatarSrc) {
    _failedAvatarUrls.add(imgEl.dataset.avatarSrc);
  }
  const srcAttr = imgEl.getAttribute ? imgEl.getAttribute("src") : imgEl.src;
  if (srcAttr && !String(srcAttr).startsWith("data:")) {
    _failedAvatarUrls.add(String(srcAttr));
  }
  const fallbackSpan = imgEl.nextElementSibling;
  if (fallbackSpan && fallbackSpan.classList && fallbackSpan.classList.contains("avatar-fallback-initial")) {
    imgEl.style.display = "none";
    fallbackSpan.style.display = "inline";
  } else {
    imgEl.src = buildAvatarFallbackSvg(initial);
  }
}

function gameIcon(key, alt = "", cls = "game-icon") {
  const src = GAME_ICONS[key];
  if (!src) return alt ? `<span>${alt}</span>` : "";
  const resolved = resolveAppAssetUrl(src);
  return `<img src="${resolved}" class="${cls}" alt="${alt}" onerror="this.onerror=null;this.replaceWith('${alt || ''}')">`;
}

// Unified Resource Icon Map (Делюги -> Список предприятий & Центр уведомлений)
const RESOURCE_ICON_MAP = {
  authority: { src: `/static/assets/icons/authority.webp?v=${ASSET_VERSION}`, label: "Авторитет" },
  respect: { src: "/static/assets/icons/respect.webp", label: "Уважение" },
  rating: { src: "/static/assets/icons/respect.webp", label: "Уважение" },
  cigarettes: { src: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`, label: "Папиросы" },
  cigs: { src: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`, label: "Папиросы" },
  rubles: { src: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`, label: "Рубли" },
  coins: { src: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`, label: "Рубли" },
  sugar: { src: `/static/assets/icons/sugar.webp?v=${ASSET_VERSION}`, label: "Сахар" },
  paper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  toiletpaper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  toilet_paper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  soap: { src: `/static/assets/icons/soap.webp?v=${ASSET_VERSION}`, label: "Мыло" },
  sprats: { src: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`, label: "Шпроты" },
  shproty: { src: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`, label: "Шпроты" },
  stew: { src: `/static/assets/icons/stew.webp?v=${ASSET_VERSION}`, label: "Тушенка" },
  condensed_milk: { src: null, label: "Сгущёнка" },
  hides: { src: null, label: "Нычки" },
  armband_5: { src: null, label: "Повязки" },
  energy: { src: "/static/assets/icons/energy.webp", label: "Энергия" },
  biceps: { src: `/static/assets/icons/game_biceps.webp?v=${ASSET_VERSION}`, label: "Бицепс" },
  talents: { src: "/static/assets/icons/talents.webp?v=2", label: "Таланты" },
  intellect: { src: "/static/assets/icons/talents.webp?v=2", label: "Интеллект" },
  keys: { src: "/static/assets/icons/keys.webp", label: "Ключи" },
  stash: { src: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`, label: "Нычка" },
  stashes: { src: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`, label: "Нычка" },
  stashed_gear: { src: `/static/assets/icons/stashed_gear.webp?v=${ASSET_VERSION}`, label: "Заныканный шмот" },
  signet: { src: `/static/assets/icons/game_signet.webp?v=${ASSET_VERSION}`, label: "Перстень" },
  ore_signet: { src: `/static/assets/icons/game_ore.webp?v=${ASSET_VERSION}`, label: "Руда" },
  knife: { src: "/static/assets/icons/knife.webp", label: "Финка" },
  poison: { src: "/static/assets/icons/poison.webp", label: "Яд" },
  gunshot: { src: "/static/assets/icons/gunshot.webp", label: "Самопал" },
};

function resolveResourceMeta(key, fallbackLabel = "") {
  const norm = String(key || "").trim().toLowerCase();
  if (RESOURCE_ICON_MAP[norm]) return RESOURCE_ICON_MAP[norm];
  const noPrefix = norm.replace(/^reward/, "");
  if (RESOURCE_ICON_MAP[noPrefix]) return RESOURCE_ICON_MAP[noPrefix];
  return { src: null, label: fallbackLabel || key || "Ресурс" };
}

function renderResourceIcon(key, cls = "res-icon", fallbackLabel = "") {
  const meta = resolveResourceMeta(key, fallbackLabel);
  if (!meta.src) {
    return `<span class="res-fallback-label" title="${meta.label}">${meta.label}</span>`;
  }
  const resolved = resolveAppAssetUrl(meta.src);
  return `<img src="${resolved}" class="${cls}" title="${meta.label}" alt="${meta.label}" onerror="this.onerror=null;this.replaceWith('${meta.label}')">`;
}

function renderResourceBadge(reward) {
  if (!reward) return "";
  const rawKey = reward.currency || reward.type || reward.rewardType || "";
  const meta = resolveResourceMeta(rawKey, reward.label || rawKey);
  const amt = Number(reward.amount ?? reward.value ?? 0);
  const iconHtml = meta.src
    ? `<img src="${meta.src}" class="res-icon" title="${meta.label}" alt="${meta.label}">`
    : `<span style="color: var(--muted-foreground); font-size: 10px;">${meta.label}</span>`;
  return `
    <span class="res-badge" title="${meta.label}">
      ${iconHtml}
      <span class="res-amt">+${formatNum(amt)}</span>
    </span>
  `;
}

// Global App State
let activeSection = "main";
let botConfig = {};
let playerProfile = {};
let bossData = {};
let prisonsData = {};
let catalogsData = { bosses: [], prisons: [], masters: [] };
let currentCatFilter = "all";
let currentPrisonId = 1;
let currentIsDay = true;

// Wardrobe & Fitting Room State
let wardrobeData = null;
let wardrobeTab = "regular"; // "regular" or "blind_kolsik"
let wardrobeSubtab = "tattoos"; // "tattoos", "clothing", "cameras"
let wardrobeFilterStatus = "all"; // "all", "owned", "unowned"
let wardrobeFilterCanBuy = false;
let wardrobeFilterBonus = "all"; // "all", "knife", "poison", "gunshot", "energy", "biceps", "special"
let wardrobeFilterSource = "all";
let wardrobeSearchQuery = "";
let fittingRoomPreview = null; // item or set previewed
let imageCache = new Map();

// ============================================================================
// 1. TELEGRAM WEBAPP & AUTH
// ============================================================================

const SEASONAL_THEME_STORAGE_KEY = "obwak_seasonal_theme";
const tg = window.Telegram?.WebApp;

function getActiveTelegramBgHex() {
  const season = document.documentElement.getAttribute("data-season");
  return season === "winter" ? "#0d1014" : "#0e0e0f";
}

function applyTelegramChromeColors() {
  const bgHex = getActiveTelegramBgHex();
  try {
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", bgHex);
  } catch (_) {}
  if (!tg) return;
  try {
    if (typeof tg.setHeaderColor === "function") tg.setHeaderColor(bgHex);
  } catch (_) {}
  try {
    if (typeof tg.setBackgroundColor === "function") tg.setBackgroundColor(bgHex);
  } catch (_) {}
  try {
    if (typeof tg.setBottomBarColor === "function") tg.setBottomBarColor(bgHex);
  } catch (_) {}
}

function applySeasonalAppearance(cfg) {
  const data = cfg && typeof cfg === "object" ? cfg : {};
  const season = data.season === "winter" ? "winter" : "none";
  if (season === "winter") {
    document.documentElement.setAttribute("data-season", "winter");
  } else {
    document.documentElement.removeAttribute("data-season");
  }
  try {
    localStorage.setItem(SEASONAL_THEME_STORAGE_KEY, season);
  } catch (_) {}
  applyTelegramChromeColors();
  if (window.SeasonalEffects && typeof window.SeasonalEffects.apply === "function") {
    window.SeasonalEffects.apply(data);
  }
}

async function loadAndApplySeasonalAppearance() {
  try {
    const resp = await fetch(`${API_BASE}/ui/appearance`, { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    applySeasonalAppearance(data);
  } catch (_) {
    // Fail-open: оставляем кэшированную или базовую тему
  }
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      loadAndApplySeasonalAppearance();
    });
  } else {
    loadAndApplySeasonalAppearance();
  }
}

function isMobileTelegramPlatform(webApp) {
  const platform = String((webApp && webApp.platform) || "").toLowerCase();
  return platform === "ios" || platform === "android" || platform === "android_x";
}

function syncTelegramViewport() {
  const webApp = window.Telegram?.WebApp;
  const root = document.documentElement;
  if (!webApp || !root) return;
  if (typeof webApp.viewportHeight === "number" && webApp.viewportHeight > 0) {
    root.style.setProperty("--tg-viewport-height", `${webApp.viewportHeight}px`);
  }
  if (typeof webApp.viewportStableHeight === "number" && webApp.viewportStableHeight > 0) {
    root.style.setProperty("--tg-viewport-stable-height", `${webApp.viewportStableHeight}px`);
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("resize", syncTelegramViewport);
}

if (tg) {
  try {
    tg.ready();
    tg.expand();
    applyTelegramChromeColors();
    syncTelegramViewport();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => syncTelegramViewport());
    }
    setTimeout(syncTelegramViewport, 80);
    if (isMobileTelegramPlatform(tg) && typeof tg.disableVerticalSwipes === "function") {
      tg.disableVerticalSwipes();
    }
    if (typeof tg.onEvent === "function") {
      tg.onEvent("themeChanged", applyTelegramChromeColors);
      tg.onEvent("viewportChanged", syncTelegramViewport);
    }
    if (tg.enableClosingConfirmation) {
      tg.enableClosingConfirmation();
    }
  } catch (e) {
    console.warn("Telegram WebApp initialization error:", e);
  }
}

function getTelegramInitData() {
  try {
    const direct = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData;
    if (typeof direct === "string" && direct.trim().length > 0) {
      return direct.trim();
    }
  } catch (_) {}

  try {
    const hash = String(window.location.hash || "").replace(/^#/, "");
    if (hash) {
      const params = new URLSearchParams(hash);
      const fromHash = params.get("tgWebAppData");
      if (fromHash && fromHash.trim().length > 0) {
        return fromHash.trim();
      }
    }
  } catch (_) {}

  try {
    const raw = window.sessionStorage && window.sessionStorage.getItem("__telegram__initParams");
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.tgWebAppData === "string" && parsed.tgWebAppData.trim().length > 0) {
        return parsed.tgWebAppData.trim();
      }
    }
  } catch (_) {}

  return "";
}
window.getTelegramInitData = getTelegramInitData;

function getAuthHeaders() {
  const headers = { "Content-Type": "application/json" };
  const adminToken = localStorage.getItem("prison_admin_token") || localStorage.getItem("admin_token") || "";
  if (adminToken) {
    headers["X-Admin-Token"] = adminToken;
  }
  const tgInitData = getTelegramInitData();
  if (tgInitData && tgInitData.length > 0) {
    headers["X-Telegram-Init-Data"] = tgInitData;
  }
  return headers;
}

let serverClockOffsetMs = 0;
let hasServerClockSync = false;

function syncServerClock(serverNowTs) {
  const ts = Number(serverNowTs);
  if (!Number.isFinite(ts) || ts <= 0) return;
  const serverMs = ts > 1e12 ? ts : ts * 1000;
  const measuredOffset = serverMs - Date.now();
  if (!hasServerClockSync || Math.abs(measuredOffset - serverClockOffsetMs) > 2000) {
    serverClockOffsetMs = measuredOffset;
    hasServerClockSync = true;
  } else {
    serverClockOffsetMs = serverClockOffsetMs * 0.7 + measuredOffset * 0.3;
  }
}

function getSyncedNowMs() {
  return Date.now() + serverClockOffsetMs;
}

function getSyncedNowSec() {
  return Math.floor(getSyncedNowMs() / 1000);
}

async function apiFetch(endpoint, options = {}) {
  const headers = { ...getAuthHeaders(), ...(options.headers || {}) };
  try {
    const res = await fetch(`${API_BASE}${endpoint}`, { ...options, headers });

    if (res.status === 401 || res.status === 403) {
      if (res.status === 403 && typeof window.handleDemoForbiddenResponse === "function") { const dm = await window.handleDemoForbiddenResponse(res); if (dm) throw new Error(dm); }
      const hasTgInit = Boolean(getTelegramInitData());
      if (hasTgInit) {
        if (typeof _obClearLocalAccountCaches === "function") _obClearLocalAccountCaches();
        if (typeof checkOnboardingGate === "function") checkOnboardingGate();
      } else { const modal = document.getElementById("auth-modal"); if (modal) modal.style.display = "flex"; }
      throw new Error("Unauthorized");
    }

    const data = await res.json();
    if (data && typeof data === "object" && data.server_now_ts) {
      syncServerClock(data.server_now_ts);
    }
    return data;
  } catch (err) {
    console.error(`API Error [${endpoint}]:`, err);
    throw err;
  }
}

function updatePing(ms, tooltipText = "") {
  const el = document.getElementById("hud-ping");
  if (el) {
    el.textContent = `${ms} мс`;
    if (tooltipText) el.title = tooltipText;
    if (ms < 150) {
      el.style.color = "#34d399";
    } else if (ms < 350) {
      el.style.color = "#fbbf24";
    } else {
      el.style.color = "#f87171";
    }
  }
}

let _pingInFlight = false;
let _pingAbort = null;
let _pingTimerId = null;

async function measurePing() {
  if (_pingInFlight) return;
  _pingInFlight = true;
  if (_pingAbort) {
    try { _pingAbort.abort(); } catch (e) { }
  }
  _pingAbort = new AbortController();
  const timer = setTimeout(() => {
    try { _pingAbort?.abort(); } catch (e) { }
  }, 4000);
  const t0 = performance.now();
  try {
    const res = await fetch(`${API_BASE}/ping`, {
      headers: getAuthHeaders(),
      signal: _pingAbort.signal,
    });
    if (res.ok) {
      const uiRtt = Math.round(performance.now() - t0);
      const data = await res.json();
      if (data && data.ok) {
        const gamePing = Number(data.game_ping_ms);
        const hasGamePing = Number.isFinite(gamePing) && gamePing > 0;
        const displayMs = hasGamePing ? Math.round(gamePing) : uiRtt;
        const tooltip = `Игра (VPS -> Сервер): ${hasGamePing ? Math.round(gamePing) + " мс" : "н/д"} | Интерфейс (Браузер <-> VPS): ${uiRtt} мс`;
        updatePing(displayMs, tooltip);
      }
    }
  } catch (e) {
    // silent fallback
  } finally {
    clearTimeout(timer);
    _pingInFlight = false;
  }
}

function scheduleNextPing() {
  if (_pingTimerId) clearTimeout(_pingTimerId);
  _pingTimerId = setTimeout(async () => {
    if (!document.hidden) {
      await measurePing();
    }
    scheduleNextPing();
  }, 15000);
}

function _toastSvgIcon(type) {
  if (type === "success") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>';
  }
  if (type === "error") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>';
  }
  if (type === "warning") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';
  }
  return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>';
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  while (container.children.length >= 3) {
    container.firstElementChild?.remove();
  }
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;

  const iconEl = document.createElement("span");
  iconEl.className = "toast-icon";
  iconEl.innerHTML = _toastSvgIcon(type);

  const msgEl = document.createElement("span");
  msgEl.className = "toast-msg";
  msgEl.textContent = String(message || "");

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Закрыть");
  closeBtn.innerHTML = '<svg class="ui-svg-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';

  let removed = false;
  const dismiss = () => {
    if (removed) return;
    removed = true;
    toast.remove();
  };
  closeBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    dismiss();
  });
  toast.addEventListener("click", dismiss);

  toast.appendChild(iconEl);
  toast.appendChild(msgEl);
  toast.appendChild(closeBtn);
  container.appendChild(toast);
  setTimeout(dismiss, 3500);
}

// ============================================================================
// STALE-WHILE-REVALIDATE (SWR) CACHE (Мгновенное переключение вкладок 0 мс)
// ============================================================================
const _swrMemoryCache = new Map();

async function fetchWithSWR(cacheKey, fetcher, onData) {
  let cachedEntry = _swrMemoryCache.get(cacheKey);

  if (!cachedEntry) {
    try {
      const stored = sessionStorage.getItem("prison_swr_" + cacheKey);
      if (stored) {
        cachedEntry = JSON.parse(stored);
        _swrMemoryCache.set(cacheKey, cachedEntry);
      }
    } catch (e) { }
  }

  // 1. Немедленный показ кэшированных данных (0 мс)
  if (cachedEntry && cachedEntry.data) {
    try {
      onData(cachedEntry.data, true /* fromCache */);
    } catch (e) {
      console.debug("SWR cached render error:", e);
    }
  }

  // 2. Фоновое обновление с предотвращением лишней перерисовки DOM
  try {
    const freshData = await fetcher();
    const freshJson = JSON.stringify(freshData);
    if (!cachedEntry || cachedEntry.json !== freshJson) {
      _swrMemoryCache.set(cacheKey, { ts: Date.now(), json: freshJson, data: freshData });
      try {
        sessionStorage.setItem("prison_swr_" + cacheKey, JSON.stringify({ ts: Date.now(), json: freshJson, data: freshData }));
      } catch (e) { }
      onData(freshData, false /* fromCache */);
    }
    return freshData;
  } catch (err) {
    if (!cachedEntry) throw err;
    console.warn("SWR background update failed:", err);
  }
}

// ============================================================================
// 2. NAVIGATION & DRAWER
// ============================================================================

const drawer = document.getElementById("drawer");
const drawerOverlay = document.getElementById("drawer-overlay");
const btnDrawerOpen = document.getElementById("btn-drawer-open");
const btnDrawerClose = document.getElementById("btn-drawer-close");
const btnBell = document.getElementById("btn-bell");
const hudSectionTitle = document.getElementById("hud-section-title");

function openDrawer() {
  drawer.classList.add("open");
  drawerOverlay.classList.add("open");
}

function closeDrawer() {
  drawer.classList.remove("open");
  drawerOverlay.classList.remove("open");
}

btnDrawerOpen?.addEventListener("click", openDrawer);
btnDrawerClose?.addEventListener("click", closeDrawer);
drawerOverlay?.addEventListener("click", closeDrawer);

const sectionTitles = {
  main: "Главная (Профиль)",
  bosses: "Боссы и Рейды",
  combo: "Комбо",
  prisons: "Ходки и Мастера",
  wardrobe: "Тату и Шмот",
  routine: "Делюги",
  poker: "Покер",
  fartovy: "Фартовый",
  wheel: "Колесо фортуны",
  zaruby: "Зарубы",
  sled: "Санки",
  friends: "Кореша (Заявки в друзья)",
  raids: "Рейды и Новости",
  notifications: "Центр уведомлений",
  settings: "Настройки (Мозг)",
};

function setTextIfChanged(el, nextText) {
  if (!el) return;
  const s = String(nextText ?? "");
  if (el.textContent !== s) el.textContent = s;
}

function setWidthIfChanged(el, pctStr) {
  if (!el) return;
  if (el.style.width !== pctStr) el.style.width = pctStr;
}

/**
 * Ключевой патчер DOM-списков: обновляет только изменившиеся элементы,
 * сохраняя существующие узлы DOM, фокус, hover и позицию скролла без мерцания.
 */
function reconcileKeyedList(container, items, getKey, getFp, createEl, updateEl, emptyHtml = "") {
  if (!container) return;
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) {
    if (container.dataset.emptySig !== "empty" || container.children.length !== 1) {
      container.innerHTML = emptyHtml;
      container.dataset.emptySig = "empty";
    }
    return;
  }

  if (container.dataset.emptySig === "empty") {
    container.innerHTML = "";
  }
  container.dataset.emptySig = "";

  const existingMap = new Map();
  Array.from(container.children).forEach(child => {
    const k = child.getAttribute("data-item-key");
    if (k) {
      existingMap.set(k, child);
    } else {
      child.remove();
    }
  });

  const keepKeys = new Set();
  list.forEach((item, idx) => {
    keepKeys.add(String(getKey(item, idx)));
  });

  existingMap.forEach((el, k) => {
    if (!keepKeys.has(k)) {
      el.remove();
      existingMap.delete(k);
    }
  });

  list.forEach((item, idx) => {
    const key = String(getKey(item, idx));
    const fp = String(getFp(item, idx));
    let el = existingMap.get(key);
    if (el) {
      if (el.dataset.fp !== fp) {
        updateEl(el, item, idx);
        el.dataset.fp = fp;
      }
    } else {
      el = createEl(item, idx);
      el.setAttribute("data-item-key", key);
      el.dataset.fp = fp;
    }
    const curAtIdx = container.children[idx] || null;
    if (curAtIdx !== el) {
      container.insertBefore(el, curAtIdx);
    }
  });
}

// Global LiveStateHub cache (warm slices & versions)
const liveSlices = {
  versions: {},
  data: {},
};

// Switch section with instant 0 ms synchronous hydration from warm LiveStateHub slices
function switchSection(secName) {
  if (!sectionTitles[secName]) secName = "main";
  activeSection = secName;

  try {
    document.documentElement.setAttribute("data-active-sec", secName);
    localStorage.setItem("prison_active_section", secName);
    window.location.hash = secName;
  } catch (e) { }

  document.querySelectorAll(".drawer-item").forEach(item => {
    if (item.getAttribute("data-sec") === secName) {
      item.classList.add("active");
    } else {
      item.classList.remove("active");
    }
  });

  document.querySelectorAll(".section-pane").forEach(pane => {
    if (pane.id === `sec-${secName}`) {
      pane.classList.add("active");
    } else {
      pane.classList.remove("active");
    }
  });

  if (hudSectionTitle) {
    hudSectionTitle.textContent = sectionTitles[secName] || "PrisonBot";
  }

  closeDrawer();

  // Instant 0 ms synchronous render from warm LiveStateHub cache (if already warmed)
  if (secName === "main") {
    if (liveSlices.data.profile) renderProfileData(liveSlices.data.profile);
    else loadProfile();
    loadTalents();
    if (liveSlices.data.collections) {
      if (typeof renderCollectionsData === "function") renderCollectionsData(liveSlices.data.collections);
    } else {
      loadCollections();
    }
  }
  if (secName === "bosses") {
    if (liveSlices.data.boss) renderBossData(liveSlices.data.boss);
    else loadBoss();
    loadBossBuffs();
  }
  if (secName === "combo" && typeof loadComboDaily === "function") loadComboDaily();
  if (secName === "prisons") {
    if (liveSlices.data.prisons) renderPrisonsData(liveSlices.data.prisons);
    else loadPrisons();
  }
  if (secName === "wardrobe") loadWardrobe();
  if (secName === "routine") {
    renderBusinesses();
    if (liveSlices.data.monthly) renderMonthlyStateData(liveSlices.data.monthly);
    else loadMonthlyState();
    if (liveSlices.data.bauls) renderBaulsData(liveSlices.data.bauls);
    else loadBauls();
    loadKatalaStatus();
    if (typeof loadZarubyState === "function") loadZarubyState();
    if (typeof loadSledState === "function") loadSledState();
  }
  if (secName === "poker" && typeof loadPokerState === "function") loadPokerState();
  if (secName === "fartovy" && typeof loadFartovyState === "function") loadFartovyState();
  if (secName === "wheel" && typeof loadWheelState === "function") loadWheelState();
  if (secName === "zaruby" && typeof loadZarubyState === "function") loadZarubyState();
  if (secName === "sled" && typeof loadSledState === "function") loadSledState();
  if (secName === "friends") {
    if (liveSlices.data.friends) renderFriendsSummaryData(liveSlices.data.friends);
    else loadFriendsSummary();
    if (liveSlices.data.friend_requests) renderFriendRequestsData(liveSlices.data.friend_requests);
    else loadFriendRequests();
    if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
    else loadFriendsAudit();
  }
  if (secName === "raids") {
    if (liveSlices.data.radar && typeof renderActivePlayersRadarFromData === "function") {
      renderActivePlayersRadarFromData(liveSlices.data.radar);
    }
    loadRaidsSection({ silent: Boolean(liveSlices.data.radar) });
  }
  if (secName === "notifications") loadNotifications(currentCatFilter);
}

document.querySelectorAll(".drawer-item").forEach(item => {
  item.addEventListener("click", () => {
    const sec = item.getAttribute("data-sec");
    if (sec) switchSection(sec);
  });
});

btnBell?.addEventListener("click", () => {
  switchSection("notifications");
});

// ============================================================================
// 3. NUMBER & TIME FORMATTERS
// ============================================================================

function formatNum(num) {
  if (num === null || num === undefined) return "-";
  return Number(num).toLocaleString("ru-RU");
}

function formatShopCurrencyRu(currency, amount = 0) {
  const key = String(currency || "").trim().toLowerCase();
  const n = Math.abs(Math.floor(Number(amount) || 0));
  const r100 = n % 100;
  const r10 = n % 10;
  const form = (r100 >= 11 && r100 <= 14) ? 2 : (r10 === 1 ? 0 : (r10 >= 2 && r10 <= 4 ? 1 : 2));
  const formsMap = {
    soap: ["мыла", "мыла", "мыла"],
    rubles: ["руб.", "руб.", "руб."],
    ruble: ["руб.", "руб.", "руб."],
    rub: ["руб.", "руб.", "руб."],
    coins: ["руб.", "руб.", "руб."],
    cigarettes: ["папирос", "папирос", "папирос"],
    cigs: ["папирос", "папирос", "папирос"],
    sugar: ["сахара", "сахара", "сахара"],
    paper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    toilet_paper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    toiletpaper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    tp: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    signet: ["печатки", "печаток", "печаток"],
    signets: ["печатки", "печаток", "печаток"],
    vote: ["голоса", "голосов", "голосов"],
    votes: ["голоса", "голосов", "голосов"],
    energy: ["энергии", "энергии", "энергии"],
    chips: ["фишки", "фишек", "фишек"],
    gold: ["золота", "золота", "золота"],
    keys: ["ключа", "ключей", "ключей"],
    key: ["ключа", "ключей", "ключей"],
    authority: ["авторитета", "авторитета", "авторитета"],
    respect: ["уважения", "уважения", "уважения"],
  };
  if (formsMap[key]) return formsMap[key][form];
  return currency ? String(currency) : "";
}

function parseUtcOrIsoDate(raw) {
  if (!raw) return null;
  if (raw instanceof Date) return Number.isNaN(raw.getTime()) ? null : raw;
  let s = String(raw).trim();
  if (!s) return null;
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(s)) {
    s = s.replace(" ", "T");
  }
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(s)) {
    s += "Z";
  }
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatMoscowTime(raw) {
  const d = parseUtcOrIsoDate(raw);
  if (!d) return "";
  return d.toLocaleTimeString("ru-RU", {
    timeZone: "Europe/Moscow",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatMoscowDateTime(raw) {
  const d = parseUtcOrIsoDate(raw);
  if (!d) return "";
  return d.toLocaleString("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatCountdown(totalSeconds, opts = {}) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  if (sec <= 0) return opts.compact ? "00:00" : "00:00:00";
  const d = Math.floor(sec / 86400);
  const rem = sec % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hh = String(h).padStart(2, "0");
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  if (d > 0) {
    return `${d}д ${hh}:${mm}:${ss}`;
  }
  if (opts.compact && h === 0) {
    return `${mm}:${ss}`;
  }
  return `${hh}:${mm}:${ss}`;
}

function getSplitFlapUrgency(remainingSec) {
  if (remainingSec === null || remainingSec === undefined) return "ended";
  const num = Number(remainingSec);
  if (!Number.isFinite(num) || num <= 0) return "ended";
  const sec = Math.floor(num);
  if (sec <= 600) return "critical";
  if (sec <= 3600) return "urgent";
  return "normal";
}

function formatSplitFlapParts(remainingSec) {
  if (remainingSec === null || remainingSec === undefined || !Number.isFinite(Number(remainingSec))) {
    return { days: null, h1: "-", h2: "-", m1: "-", m2: "-", s1: "-", s2: "-", hasDays: false, isEmpty: true };
  }
  const sec = Math.max(0, Math.floor(Number(remainingSec)));
  const d = Math.floor(sec / 86400);
  const rem = sec % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hh = String(h).padStart(2, "0");
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return {
    days: d > 0 ? String(d) : null,
    h1: hh[0],
    h2: hh[1],
    m1: mm[0],
    m2: mm[1],
    s1: ss[0],
    s2: ss[1],
    hasDays: d > 0,
    isEmpty: false,
  };
}

function _triggerSplitFlapTick(slotEl) {
  if (!slotEl || !slotEl.classList) return;
  if (slotEl._ccTickTimer) {
    clearTimeout(slotEl._ccTickTimer);
    slotEl._ccTickTimer = null;
  }
  slotEl.classList.remove("cc-flap-tick");
  const addTick = () => {
    if (slotEl.classList) slotEl.classList.add("cc-flap-tick");
  };
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(addTick);
  } else {
    setTimeout(addTick, 0);
  }
  slotEl._ccTickTimer = setTimeout(() => {
    if (slotEl.classList) slotEl.classList.remove("cc-flap-tick");
    slotEl._ccTickTimer = null;
  }, 200);
}

function updateSplitFlapTimer(el, label, remainingSec, fallbackText) {
  if (!el) return;
  if (el.classList && !el.classList.contains("event-timer-host")) {
    el.classList.add("event-timer-host");
  }
  const urgency = getSplitFlapUrgency(remainingSec);
  const parts = formatSplitFlapParts(remainingSec);
  const safeLabel = String(label || "").trim();
  const safeFallback = String(fallbackText != null ? fallbackText : "—");
  const sig = parts.hasDays ? "d_hms" : "hms";

  if (el.dataset && el.dataset.urgency !== urgency) {
    el.dataset.urgency = urgency;
  }

  let isInitialBuild = false;
  if (!el._ccSplitBuilt || el._ccSplitSig !== sig) {
    isInitialBuild = true;
    el._ccSplitBuilt = true;
    el._ccSplitSig = sig;
    const daysHtml = parts.hasDays
      ? `<span class="cc-flap-group cc-flap-days-group"><span class="cc-flap-digit cc-flap-days" data-slot="days"></span><span class="cc-flap-unit">д</span></span>`
      : "";
    el.innerHTML =
      `<span class="theme-stock-only cc-split-stock-fallback"></span>` +
      `<span class="theme-cc-only cc-split-timer" aria-label="">` +
      `<span class="cc-split-label"></span>` +
      `<span class="cc-split-digits">` +
      daysHtml +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="h1"></span><span class="cc-flap-digit" data-slot="h2"></span></span>` +
      `<span class="cc-flap-sep">:</span>` +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="m1"></span><span class="cc-flap-digit" data-slot="m2"></span></span>` +
      `<span class="cc-flap-sep">:</span>` +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="s1"></span><span class="cc-flap-digit" data-slot="s2"></span></span>` +
      `</span>` +
      `</span>`;
    const fallbackEl = el.querySelector(".cc-split-stock-fallback");
    const timerEl = el.querySelector(".cc-split-timer");
    const labelEl = el.querySelector(".cc-split-label");
    const slots = {};
    el.querySelectorAll(".cc-flap-digit[data-slot]").forEach((node) => {
      const k = node.getAttribute("data-slot");
      if (k) slots[k] = node;
    });
    el._ccSplitRefs = { fallbackEl, timerEl, labelEl, slots };
  }

  const refs = el._ccSplitRefs || {};
  if (!refs.timerEl && !refs.fallbackEl) {
    if (el.textContent !== safeFallback) el.textContent = safeFallback;
    return;
  }
  if (refs.fallbackEl && refs.fallbackEl.textContent !== safeFallback) {
    refs.fallbackEl.textContent = safeFallback;
  }
  if (refs.timerEl && refs.timerEl.getAttribute("aria-label") !== safeFallback) {
    refs.timerEl.setAttribute("aria-label", safeFallback);
  }
  if (refs.labelEl) {
    if (refs.labelEl.textContent !== safeLabel) {
      refs.labelEl.textContent = safeLabel;
    }
    const wantDisplay = safeLabel ? "" : "none";
    if (refs.labelEl.style && refs.labelEl.style.display !== wantDisplay) {
      refs.labelEl.style.display = wantDisplay;
    }
  }
  const slots = refs.slots || {};
  Object.keys(slots).forEach((key) => {
    const slotEl = slots[key];
    const nextChar = parts[key] != null ? String(parts[key]) : "";
    if (slotEl && slotEl.textContent !== nextChar) {
      slotEl.textContent = nextChar;
      if (!isInitialBuild) {
        _triggerSplitFlapTick(slotEl);
      }
    }
  });
}


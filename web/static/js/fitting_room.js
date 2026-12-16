// ============================================================================
// FITTING ROOM MODAL & ANIMATED CANVAS RENDERER (1-v-1 REFERENCE ENGINE)
// ============================================================================

let fittingRoomAnimFrameId = null;
let fittingRoomLayersReady = false;
let fittingRoomActiveLayers = [];
let fittingRoomRoomData = null;
let drawFittingRoomToken = 0;

const _atlasCache = new Map();
const _canvasImgCache = new Map();
const _sha256Memo = new Map();

function sha256Hex(ascii) {
  const s = String(ascii || "");
  if (_sha256Memo.has(s)) return _sha256Memo.get(s);
  const bytes = new TextEncoder().encode(s);
  const K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ];
  const H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const l = bytes.length;
  const totalLen = ((l + 9 + 63) >> 6) << 6;
  const padded = new Uint8Array(totalLen);
  padded.set(bytes);
  padded[l] = 0x80;
  const bitLenHi = Math.floor((l * 8) / 0x100000000);
  const bitLenLo = (l * 8) >>> 0;
  const dv = new DataView(padded.buffer);
  dv.setUint32(totalLen - 8, bitLenHi, false);
  dv.setUint32(totalLen - 4, bitLenLo, false);
  const W = new Uint32Array(64);
  for (let off = 0; off < totalLen; off += 64) {
    for (let i = 0; i < 16; i++) W[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((W[i - 15] >>> 7) | (W[i - 15] << 25)) ^ ((W[i - 15] >>> 18) | (W[i - 15] << 14)) ^ (W[i - 15] >>> 3);
      const s1 = ((W[i - 2] >>> 17) | (W[i - 2] << 15)) ^ ((W[i - 2] >>> 19) | (W[i - 2] << 13)) ^ (W[i - 2] >>> 10);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + temp1) >>> 0; d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
    }
    H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
    H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
  }
  const hex = H.map(x => x.toString(16).padStart(8, "0")).join("");
  _sha256Memo.set(s, hex);
  return hex;
}

function normalizeAssetRelPath(url) {
  let clean = String(url || "").trim();
  if (!clean) return "";
  if (clean.includes("path=")) {
    try {
      clean = decodeURIComponent(clean.split("path=")[1].split("&")[0]);
    } catch { }
  } else {
    const cdnMarker = "/assets/";
    const idx = clean.indexOf(cdnMarker);
    if (idx !== -1) {
      clean = "assets/" + clean.substring(idx + cdnMarker.length);
    } else if (clean.startsWith("http://") || clean.startsWith("https://")) {
      try {
        clean = new URL(clean).pathname;
      } catch { }
    }
  }
  return clean.replace(/^\/+/, "").trim();
}

function _assetExtFromPath(relPath) {
  const base = relPath.split("/").pop() || "";
  const dot = base.lastIndexOf(".");
  if (dot <= 0) return ".png";
  return base.slice(dot).toLowerCase() || ".png";
}

function isWardrobePreviewableReward(item, fallbackKind = "") {
  if (!item || typeof item !== "object") return false;
  if (item.previewable === false) return false;
  const kind = String(item.kind || item.type || fallbackKind || "").toLowerCase().trim();
  if (
    kind === "stashed_gear" ||
    kind === "stash_gear" ||
    kind === "stashgear" ||
    kind === "stashgear_reward" ||
    kind === "hidden_item" ||
    kind === "zanykanny" ||
    kind === "stash" ||
    kind === "nycka" ||
    kind === "hides" ||
    kind === "currency" ||
    kind === "key" ||
    kind === "keys" ||
    kind === "resource" ||
    kind === "weapon" ||
    kind === "other"
  ) {
    return false;
  }
  const icon = String(item.icon || item.previewUrl || "").toLowerCase();
  const title = String(item.title || item.name || "").toLowerCase();
  if (icon.includes("stashed_gear.webp") || icon.includes("stash.webp") || title.includes("заныкан")) {
    return false;
  }
  return (
    kind === "tattoo" ||
    kind === "tattoos" ||
    kind === "tattoo_set" ||
    kind === "tattoo_pool" ||
    kind === "clothing" ||
    kind === "clothing_set" ||
    kind === "complect" ||
    kind === "camera" ||
    kind === "room"
  );
}

function proxyAssetUrl(url, opts = {}) {
  if (!url) return "";
  const clean = String(url).trim();
  if (clean.startsWith("/static")) {
    return typeof resolveAppAssetUrl === "function" ? resolveAppAssetUrl(clean) : clean;
  }
  if (clean.includes("/assets_cache/")) {
    return clean;
  }
  const relPath = normalizeAssetRelPath(clean);
  if (!relPath) return "";
  const basePrefix = (typeof API_BASE === "string" ? API_BASE : "/api/v1").replace(/\/api\/v1\/?$/, "");
  const ext = _assetExtFromPath(relPath);
  if (opts && opts.thumb) {
    if (ext === ".json" || ext === ".atlas" || ext === ".bundle" || ext === ".skel") {
      return `${basePrefix}/static/assets/icons/room_reward.webp?v=${ASSET_VERSION}`;
    }
    return `${basePrefix}/api/v1/assets/proxy?path=${encodeURIComponent(relPath)}&thumb=1`;
  }
  const hash = sha256Hex(relPath);
  return `${basePrefix}/assets_cache/${hash}${ext}?path=${encodeURIComponent(relPath)}`;
}

if (typeof window !== "undefined") {
  window.prisonSha256Hex = sha256Hex;
  window.normalizeAssetRelPath = normalizeAssetRelPath;
  window.proxyAssetUrl = proxyAssetUrl;
  window.isWardrobePreviewableReward = isWardrobePreviewableReward;
}

function extractRawAssetPath(url) {
  if (!url) return "";
  let clean = String(url).trim();
  if (clean.includes("path=")) {
    try {
      const parts = clean.split("path=");
      return decodeURIComponent(parts[1].split("&")[0]).replace(/^\/+/, "");
    } catch {
      // fallback
    }
  }
  const cdnMarker = "/assets/";
  const idx = clean.indexOf(cdnMarker);
  if (idx !== -1) {
    return "assets/" + clean.substring(idx + cdnMarker.length);
  }
  return clean.replace(/^\/+/, "");
}

let _assetCachePromise = null;
function getBrowserAssetCache() {
  if (!_assetCachePromise) {
    if (typeof window !== "undefined" && "caches" in window) {
      _assetCachePromise = caches.open("prison-assets-v1").catch(() => null);
    } else {
      _assetCachePromise = Promise.resolve(null);
    }
  }
  return _assetCachePromise;
}

async function batchLoadAssets(urls) {
  if (!Array.isArray(urls) || urls.length === 0) return;
  const uncached = [];
  for (const u of urls) {
    if (!u) continue;
    const cleanUrl = proxyAssetUrl(u);
    if (!_canvasImgCache.has(cleanUrl)) {
      const rawPath = extractRawAssetPath(u);
      if (rawPath && !rawPath.startsWith("/static")) {
        uncached.push(rawPath);
      }
    }
  }
  if (uncached.length >= 3) {
    try {
      const resp = await fetch(`${API_BASE}/assets/batch`, {
        method: "POST",
        headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({ paths: uncached.slice(0, 50) }),
      });
      if (resp.ok) {
        const data = await resp.json();
        const items = data.items || {};
        for (const [p, durl] of Object.entries(items)) {
          const proxiedUrl = proxyAssetUrl(p);
          if (!_canvasImgCache.has(proxiedUrl)) {
            const img = new Image();
            img.crossOrigin = "anonymous";
            const pLoad = new Promise((resolve) => {
              img.onload = () => resolve(img);
              img.onerror = () => resolve(null);
              img.src = durl;
            });
            _canvasImgCache.set(proxiedUrl, pLoad);
          }
        }
      }
    } catch (e) {
      console.debug("Batch asset load error:", e);
    }
  }
}

function getCanvasImage(url) {
  if (!url) return Promise.resolve(null);
  const cleanUrl = proxyAssetUrl(url);
  if (_canvasImgCache.has(cleanUrl)) {
    return _canvasImgCache.get(cleanUrl);
  }
  const promise = (async () => {
    try {
      const cache = await getBrowserAssetCache();
      if (cache) {
        const cachedResp = await cache.match(cleanUrl);
        if (cachedResp) {
          const blob = await cachedResp.blob();
          const objUrl = URL.createObjectURL(blob);
          const img = new Image();
          img.crossOrigin = "anonymous";
          return await new Promise((resolve) => {
            img.onload = () => {
              URL.revokeObjectURL(objUrl);
              resolve(img);
            };
            img.onerror = () => {
              URL.revokeObjectURL(objUrl);
              resolve(null);
            };
            img.src = objUrl;
          });
        }
      }
    } catch (e) {
      // fallback to direct load
    }

    return new Promise((resolve) => {
      let settled = false;
      const finish = (val) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (!val) _canvasImgCache.delete(cleanUrl);
        resolve(val);
      };
      const timer = setTimeout(() => finish(null), 8000);
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        try {
          if (cleanUrl.includes("/assets_cache/") || cleanUrl.startsWith("/api/v1/assets/proxy")) {
            getBrowserAssetCache().then(cache => {
              if (cache) {
                fetch(cleanUrl, { mode: "cors" }).then(res => {
                  if (res.ok) cache.put(cleanUrl, res.clone());
                }).catch(() => { });
              }
            });
          }
        } catch (e) { }
        finish(img);
      };
      img.onerror = () => finish(null);
      img.src = cleanUrl;
    });
  })();

  _canvasImgCache.set(cleanUrl, promise);
  return promise;
}

const FITTING_CONFIG = {
  U: { x: 485, y: 217, w: 755, h: 562, r: 20 },
  o: { x: 1055, y: 780, scale: 0.811 },
  e: { cx: 1000, cy: 800, dx: -138, dy: -302, scale: 1.302 },
  b: { x: -241, y: -382, scale: 1.183 },
  f: { x: -245, y: -342, scale: 1.192 },
  h: { x: -244, y: -378, scale: 1.2 },
  m: { x: -244, y: -380, scale: 1.183 },
  defaultKist: "assets/PrisonV3/Clotch/C_Zone6DefaultKist.png",
  playerSprite: "/static/assets/icons/PlayerSprite.png",
  playerSpriteBack: "/static/assets/icons/PlayerSpriteBack.png",
  rotateButton: "/static/assets/icons/back_poworot.webp",
  shiftRooms: new Set(["30", "31", "32", "33", "34", "35", "37"]),
  // Канонический порядок слоев одежды (bundle.js -> Zr._sortOrderForZone + _wireClothingZone3BelowBeard):
  // Зона 7 (обувь) всегда ниже зоны 5 (штаны) как спереди, так и со спины.
  clothingZoneOrder: ["7", "5", "4", "8", "2", "1", "6", "3"],
  clothingZoneZIndex: { 7: 10, 5: 20, 4: 30, 8: 35, 2: 40, 1: 50, 6: 60, 3: 70 },
  density: {
    body: { legacyWidth: 489, density: 2 },
    bodyBack: { legacyWidth: 410, density: 880 / 410 },
    eyes: { legacyWidth: 78, density: 2 },
    nose: { legacyWidth: 198, density: 2 },
    mouth: { legacyWidth: 230, density: 2 },
    beard: { legacyWidth: 410, density: 2.4 },
  },
  brushOffsets: {
    1: { x: -14, y: 83, scale: 1.183 },
    2: { x: -151, y: -24, scale: 1.183 },
    3: { x: -222, y: -256, scale: 1.283 },
    4: { x: -235, y: -265, scale: 1.2 },
    5: { x: -215, y: -285, scale: 1.3 },
    6: { x: -215, y: -250, scale: 1.2 },
    7: { x: -238, y: -255, scale: 1.2 },
    8: { x: -236, y: -159, scale: 1.2 },
    9: { x: -246, y: -305, scale: 1.5 },
    10: { x: -246, y: -305, scale: 1.5 },
    11: { x: -212, y: -275, scale: 1.5 },
    12: { x: -228, y: -300, scale: 1.5 },
    13: { x: -265, y: -205, scale: 1.5 },
    14: { x: -245, y: -310, scale: 1.1 },
    15: { x: -250, y: -250, scale: 1.3 },
    16: { x: -230, y: -190, scale: 1.5 },
    17: { x: -210, y: -225, scale: 1.5 },
    18: { x: -232, y: -302, scale: 1.5 },
    19: { x: -222, y: -250, scale: 1.3 },
    20: { x: -242, y: -250, scale: 1.3 },
    21: { x: -218, y: -212, scale: 1.5 },
    22: { x: -225, y: -228, scale: 1.6 },
    23: { x: -235, y: -280, scale: 1.5 },
    24: { x: -235, y: -225, scale: 1.7 },
    25: { x: -215, y: -245, scale: 1.3 },
    26: { x: -220, y: -222, scale: 1.3 },
    27: { x: -253, y: -276, scale: 1.63 },
    28: { x: -265, y: -191, scale: 1.25 },
    29: { x: -245, y: -343, scale: 1.2 },
    30: { x: -205, y: -259, scale: 1.2 },
    31: { x: -213, y: -268, scale: 1.2 },
    32: { x: -265, y: -292, scale: 1.2 },
    33: { x: -350, y: -390, scale: 1.2 },
    34: { x: -205, y: -162, scale: 1.2 },
    35: { x: -305, y: -250, scale: 1.6 },
    36: { x: -305, y: -280, scale: 1.45 },
    37: { x: -215, y: -252, scale: 1.45 },
    38: { x: -245, y: -283, scale: 1.15 },
    39: { x: -225, y: -240, scale: 1.15 },
    40: { x: -298, y: -254, scale: 1.16 },
    41: { x: -242, y: -288, scale: 1.15 },
    42: { x: -230, y: -180, scale: 1.2 },
    43: { x: -205, y: -246, scale: 1.6 },
    44: { x: -255, y: -262, scale: 1.5 },
    45: { x: -248, y: -130, scale: 1.65 },
    46: { x: -282, y: -298, scale: 1.5 },
    47: { x: -249, y: -255, scale: 1.52 },
    48: { x: -205, y: -197, scale: 1.52 },
    49: { x: -322, y: -288, scale: 1.73 },
    50: { x: -206, y: -406, scale: 1.559 },
    51: { x: -260, y: -246, scale: 1.38, angle: 25 },
    52: { x: -312.8, y: -387.3, scale: 1.42 },
    53: { x: -255.35, y: -249.57, scale: 0.53007 },
    89: { x: -263.3, y: -295.68, scale: 0.79511 },
  },
  staticClothingOffsets: {
    1: { x: -244, y: -382, scale: 1.183 },
    2: { x: -244, y: -380, scale: 1.183 },
    3: { x: -244, y: -380, scale: 1.183 },
    4: { x: -244, y: -382, scale: 1.183 },
    5: { x: -244, y: -380, scale: 1.183 },
    6: { x: 690, y: 460, scale: 1.183 },
    7: { x: -244, y: -380, scale: 1.183 },
    8: { x: -244, y: -380, scale: 1.183 },
  },
  eyesOffsets: {
    Eyes1: { x: -202, y: -602, scale: 1 },
    Eyes2: { x: -201, y: -598, scale: 0.95 },
    Eyes3: { x: -202, y: -602, scale: 1 },
    Eyes4: { x: -201, y: -602, scale: 1 },
    Eyes5: { x: -202, y: -602, scale: 1 },
    Eyes6: { x: -202, y: -600, scale: 1 },
    Eyes7: { x: -202, y: -599, scale: 1 },
    Eyes8: { x: -202, y: -599, scale: 1 },
    Eyes9: { x: -202, y: -591, scale: 1 },
  },
  faceOffsets: {
    nose: { x: -205, y: -582, scale: 1 },
    mouth: { x: -207, y: -543, scale: 1 },
  },
  mouthOffsets: {
    1: { x: -208, y: -544, scale: 1.2 },
    2: { x: -326, y: -595, scale: 1.2 },
  },
};

function getResolutionDensity(dim, resConfig) {
  if (!resConfig) return 1;
  const { legacyWidth, density } = resConfig;
  return dim > (legacyWidth * (1 + density)) / 2 ? density : 1;
}

function getSequenceFrame(atlas, timeMs) {
  if (!atlas.sequence || atlas.sequence.length === 0) {
    const firstKey = atlas.order[0];
    return firstKey ? atlas.frames.get(firstKey) : null;
  }
  const total = atlas.sequence.reduce((acc, step) => acc + step.delay, 0);
  if (total <= 0) return atlas.frames.get(atlas.sequence[0].frame);
  let rem = timeMs % total;
  for (const step of atlas.sequence) {
    if (rem < step.delay) {
      let f = atlas.frames.get(step.frame);
      if (!f) {
        const clean = String(step.frame).replace(/\.(png|webp)$/i, "");
        f = atlas.frames.get(clean) || atlas.frames.get(`${clean}.webp`) || atlas.frames.get(`${clean}.png`);
      }
      return f || atlas.frames.values().next().value;
    }
    rem -= step.delay;
  }
  const last = atlas.sequence[atlas.sequence.length - 1];
  return atlas.frames.get(last.frame) || atlas.frames.values().next().value;
}

async function loadAtlas(folder, name, type) {
  const cleanRawFolder = extractRawAssetPath(folder).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
  const cacheKey = `${cleanRawFolder}|${name}|${type}`;
  if (_atlasCache.has(cacheKey)) {
    return _atlasCache.get(cacheKey);
  }
  const promise = (async () => {
    try {
      const jsonPath = `${cleanRawFolder}${name}.json`;
      const configPath = `${cleanRawFolder}${name}_config.json`;

      const withTimeout = (p, ms = 8000) => Promise.race([
        p.catch(() => null),
        new Promise((res) => setTimeout(() => res(null), ms)),
      ]);
      const [atlasJson, configJson] = await Promise.all([
        withTimeout(apiFetch(`/assets/proxy?path=${encodeURIComponent(jsonPath)}`)),
        withTimeout(apiFetch(`/assets/proxy?path=${encodeURIComponent(configPath)}`)),
      ]);
      if (!atlasJson || !atlasJson.frames) return null;

      const metaImg = atlasJson.meta?.image;
      const candidates = type === "png" ? [`${name}.png`] : [metaImg, `${name}.webp`, `${name}.png`].filter(Boolean);
      let pageImg = null;
      for (const cand of new Set(candidates)) {
        pageImg = await getCanvasImage(`${cleanRawFolder}${cand}`);
        if (pageImg) break;
      }
      if (!pageImg) return null;

      const frames = new Map();
      const order = [];
      const rawFrames = atlasJson.frames;
      const parseFrame = (f) => {
        const r = f.frame || f;
        const sss = f.spriteSourceSize || { x: 0, y: 0 };
        const ss = f.sourceSize || { w: r.w, h: r.h };
        return {
          x: r.x,
          y: r.y,
          w: r.w,
          h: r.h,
          ox: sss.x || 0,
          oy: sss.y || 0,
          sw: ss.w,
          sh: ss.h,
        };
      };

      if (Array.isArray(rawFrames)) {
        for (const f of rawFrames) {
          const k = String(f.filename ?? order.length);
          frames.set(k, parseFrame(f));
          order.push(k);
        }
      } else if (rawFrames && typeof rawFrames === "object") {
        for (const [k, f] of Object.entries(rawFrames)) {
          frames.set(k, parseFrame(f));
          order.push(k);
        }
      }
      if (order.length === 0) return null;

      let sequence = null;
      if (Array.isArray(configJson?.sequence) && configJson.sequence.length) {
        sequence = configJson.sequence.map((s) => ({
          frame: String(s.frame),
          delay: Math.max(1, Number(s.delay) || 100),
        }));
      } else if (type === "clothing") {
        sequence = [...order]
          .sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
          .map((f) => ({ frame: f, delay: 45 }));
      } else if (type === "png" || type === "eyes") {
        sequence = [...order]
          .sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
          .map((f) => ({ frame: f, delay: 42 }));
      }

      return {
        page: pageImg,
        frames,
        order,
        sequence,
        zoom: Number(configJson?.zoom) || 1,
      };
    } catch (e) {
      console.warn("Failed to load atlas:", folder, name, e);
      return null;
    }
  })();
  _atlasCache.set(cacheKey, promise);
  return promise;
}

function buildBackBeardLayer(beardImg) {
  const BACK_BEARD_TRIMS = {
    1: { x: 382, y: 19, width: 192, height: 168 },
    2: { x: 389, y: 15, width: 187, height: 161 },
    3: { x: 388, y: 11, width: 189, height: 179 },
    4: { x: 378, y: 9, width: 209, height: 187 },
    5: { x: 369, y: 7, width: 220, height: 213 },
  };
  const beardPhase = arguments.length > 1 ? arguments[1] : 0;
  const w = Number(beardImg?.naturalWidth || beardImg?.width || 0);
  const h = Number(beardImg?.naturalHeight || beardImg?.height || 0);
  if (w >= 700 && h >= 1000) {
    return {
      x: 0,
      y: 0,
      scale: 1.192,
      origin: [1, 1],
      img: beardImg,
      resolution: FITTING_CONFIG.density.bodyBack || { legacyWidth: 410, density: 880 / 410 },
    };
  }
  if (w >= 380 && h >= 500) {
    return {
      x: 0,
      y: 0,
      scale: 1.192,
      origin: [1, 1],
      img: beardImg,
      resolution: { legacyWidth: 410, density: 1 },
    };
  }
  // Точные координаты трима из bundle.js (sourceWidth=880, sourceHeight=1232) по фазе затылка
  const backDensity = (FITTING_CONFIG.density.bodyBack && FITTING_CONFIG.density.bodyBack.density) || (880 / 410);
  const invDensity = 1 / backDensity;
  const phaseNum = Number(beardPhase) || 0;
  let trim = BACK_BEARD_TRIMS[phaseNum] || null;
  if (!trim && w > 0 && h > 0) {
    trim = Object.values(BACK_BEARD_TRIMS).find(t => t.width === w && t.height === h) || null;
  }
  const trimX = trim ? trim.x : 382;
  const trimY = trim ? trim.y : 19;
  const cx2x = trimX + (w > 0 ? w / 2 : (trim ? trim.width / 2 : 96));
  return {
    x: (cx2x - 880) * invDensity * 1.192,
    y: (trimY - 1232) * invDensity * 1.192,
    scale: 1.192 * invDensity,
    origin: [0.5, 0],
    img: beardImg,
    resolution: { legacyWidth: 410, density: 1 },
  };
}

function drawLayer(ctx, layer, timeMs) {
  const [ox, oy] = layer.origin || [0.5, 0.5];
  if (layer.img) {
    const w = layer.trim?.w ?? layer.img.naturalWidth;
    const h = layer.trim?.h ?? layer.img.naturalHeight;
    const density = getResolutionDensity(w, layer.resolution);
    const c = layer.scale / density;
    const fw = layer.img.naturalWidth * c;
    const fh = layer.img.naturalHeight * c;
    if (!fw || !fh) return;
    const dx = layer.x + (((layer.trim?.x ?? 0) - ox * w) * c);
    const dy = layer.y + (((layer.trim?.y ?? 0) - oy * h) * c);
    ctx.drawImage(layer.img, dx, dy, fw, fh);
    return;
  }
  const atlas = layer.atlas;
  if (!atlas) return;
  const frame = getSequenceFrame(atlas, timeMs);
  if (!frame || !frame.w || !frame.h) return;
  const density = getResolutionDensity(frame.sw, layer.resolution);
  const d = layer.scale / density;
  const m = layer.x - ox * frame.sw * d;
  const g = layer.y - oy * frame.sh * d;
  ctx.drawImage(
    atlas.page,
    frame.x,
    frame.y,
    frame.w,
    frame.h,
    m + frame.ox * d,
    g + frame.oy * d,
    frame.w * d,
    frame.h * d
  );
}

let fittingRoomStaticCanvas = null;
let fittingRoomStaticCtx = null;
let fittingRoomTopStaticCanvas = null;
let fittingRoomTopStaticCtx = null;
let fittingRoomAnimLayers = [];

function canRotateFittingPreview(previewData) {
  if (!previewData) return true;
  if (previewData.type === "camera" || previewData.type === "room") return false;
  if (previewData.type === "item") {
    const k = String(previewData.kind || previewData.item?.kind || "").toLowerCase();
    if (k.includes("cloth") || k === "camera" || k === "room") return false;
    return true;
  }
  if (previewData.type === "set") {
    const k = String(previewData.kind || previewData.set?.kind || "").toLowerCase();
    if (k.includes("cloth")) return false;
    return true;
  }
  if (previewData.type === "loot") {
    const itm = previewData.item || {};
    const k = String(itm.kind || "").toLowerCase();
    if (k.includes("cloth") || k === "camera" || k === "room") return false;
    if (Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
      return itm.previewParts.some(p => String(p.kind || "").toLowerCase().includes("tattoo"));
    }
    return k.includes("tattoo");
  }
  return true;
}

function renderItemStatBadges(bonuses, compact = false) {
  if (!bonuses || typeof bonuses !== "object") return "";
  const statOrder = ["authority", "biceps", "energy", "knife", "poison", "gunshot", "respect", "bossAttackLimit", "comboSaveChance"];
  const statLabels = {
    authority: "Авторитет",
    biceps: "Бицуха",
    energy: "Энергия",
    knife: "Финка",
    poison: "Яд",
    gunshot: "Самопал",
    respect: "Уважение",
    bossAttackLimit: "Лимит атак",
    comboSaveChance: "Шанс комбо",
  };
  const entries = Object.entries(bonuses)
    .filter(([, v]) => Number(v) > 0)
    .sort((a, b) => {
      const ia = statOrder.indexOf(a[0]);
      const ib = statOrder.indexOf(b[0]);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
  if (entries.length === 0) return "";
  return entries
    .map(([k, v]) => {
      const label = statLabels[k] || k;
      const iconHtml = gameIcon(k, label, "game-icon-sm");
      const valStr = typeof formatNum === "function" ? formatNum(Number(v)) : String(v);
      if (compact) {
        return `<span class="part-stat-pill" title="${label}: +${valStr}">${iconHtml} +${valStr}</span>`;
      }
      return `<span class="set-bonus-badge gold" style="margin-right:4px;" title="${label}">${iconHtml} +${valStr}</span>`;
    })
    .join(" ");
}

function formatFittingBonusesHtml(bonuses) {
  return renderItemStatBadges(bonuses, false);
}

function extractRoomFolderId(cameraUrl, fallbackId = "1") {
  const s = String(cameraUrl || "");
  const m1 = s.match(/RoomCameraUrl\/([^/?#&]+)\//i);
  if (m1) return m1[1];
  const m2 = s.match(/room_(\d+)\.(?:webp|png)/i);
  if (m2) return m2[1];
  return String(fallbackId || "1");
}

function drawFittingRoomImage(ctx, img, roomFolderId) {
  if (!ctx || !img || img.naturalWidth <= 1 || img.naturalHeight <= 1) return;
  ctx.save();
  try {
    ctx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
    if (img.naturalWidth === 755 && img.naturalHeight === 562) {
      ctx.drawImage(img, FITTING_CONFIG.U.x, FITTING_CONFIG.U.y, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
    } else {
      const scale = 1.302 * (580 / (img.naturalWidth || 580));
      const nw = img.naturalWidth * scale;
      const nh = img.naturalHeight * scale;
      const isShift = FITTING_CONFIG.shiftRooms.has(String(roomFolderId));
      const dx = isShift ? FITTING_CONFIG.e.dx - 376 : FITTING_CONFIG.e.dx;
      const dy = isShift ? FITTING_CONFIG.e.dy - 279 : FITTING_CONFIG.e.dy;
      ctx.drawImage(
        img,
        FITTING_CONFIG.e.cx + dx - nw / 2,
        FITTING_CONFIG.e.cy + dy - nh / 2,
        nw,
        nh
      );
    }
  } finally {
    ctx.restore();
  }
}

function startFittingRoomLoop() {
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }

  const stage = document.getElementById("fitting-stage");
  if (!stage) return;
  const canvas = stage.querySelector("#fitting-main-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");

  function renderFrame(timeMs) {
    const modal = document.getElementById("modal-fitting-room");
    if (!modal || modal.style.display === "none") {
      fittingRoomAnimFrameId = null;
      return;
    }

    if (document.hidden) {
      fittingRoomAnimFrameId = null;
      return;
    }

    const dpr = canvas.width / FITTING_CONFIG.U.w; // 2 (1510 / 755)
    let curRoomId = null;
    ctx.save();
    try {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);

      // 1. Фон хаты: официальный Spine / room.bundle ("back") или статический оригинальный фон + эффекты effect_config
      curRoomId = fittingRoomRoomData
        ? (Number(extractRoomFolderId(fittingRoomRoomData.url || fittingRoomRoomData.img?.src, fittingRoomRoomData.id)) || fittingRoomRoomData.id)
        : null;
      const roomPlayer = window.SpineRoomPlayer;
      let fullBgDrawn = false;
      if (curRoomId && roomPlayer && roomPlayer.hasFullBackground(curRoomId)) {
        fullBgDrawn = roomPlayer.renderBack(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }
      if (!fullBgDrawn) {
        if (fittingRoomRoomData && fittingRoomRoomData.img && fittingRoomRoomData.img.naturalWidth > 1) {
          drawFittingRoomImage(ctx, fittingRoomRoomData.img, curRoomId);
        } else {
          ctx.fillStyle = "#1e2124";
          ctx.fillRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
        }
      }
      if (curRoomId && roomPlayer && roomPlayer.isReady(curRoomId)) {
        roomPlayer.renderEffects(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }

      // 2. Персонаж (тело + тату + шмот) строго поверх фона
      if (fittingRoomStaticCanvas) {
        ctx.drawImage(fittingRoomStaticCanvas, 0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      }

      // 3. Живые анимационные слои персонажа (EyesAnim, BrushAnim)
      if (fittingRoomAnimLayers && fittingRoomAnimLayers.length > 0) {
        ctx.save();
        ctx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
        ctx.translate(FITTING_CONFIG.o.x, FITTING_CONFIG.o.y);
        ctx.scale(FITTING_CONFIG.o.scale, FITTING_CONFIG.o.scale);

        for (const layer of fittingRoomAnimLayers) {
          if (layer.angle) {
            ctx.save();
            ctx.translate(layer.x, layer.y);
            ctx.rotate((layer.angle * Math.PI) / 180);
            drawLayer(ctx, { ...layer, x: 0, y: 0 }, timeMs);
            ctx.restore();
          } else {
            drawLayer(ctx, layer, timeMs);
          }
        }
        ctx.restore();
      }

      // 4. Головные уборы и верхняя одежда (зоны 4, 8, 3) строго поверх EyesAnim
      if (fittingRoomTopStaticCanvas) {
        ctx.drawImage(fittingRoomTopStaticCanvas, 0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      }

      // 4. Передний слой room.bundle (для хаты 54 — gameBirthday_back_front со столом, тортом, свечами и котом строго поверх персонажа)
      if (curRoomId && roomPlayer && roomPlayer.hasBundleFront(curRoomId)) {
        roomPlayer.renderFront(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }
    } finally {
      ctx.restore();
    }

    const needAnimLoop =
      (fittingRoomAnimLayers && fittingRoomAnimLayers.length > 0) ||
      (curRoomId && window.SpineRoomPlayer && window.SpineRoomPlayer.isReady(curRoomId));

    if (needAnimLoop) {
      fittingRoomAnimFrameId = requestAnimationFrame(renderFrame);
    } else {
      fittingRoomAnimFrameId = null;
    }
  }

  if (!window.__fittingRoomVisBound && typeof document !== "undefined") {
    window.__fittingRoomVisBound = true;
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !fittingRoomAnimFrameId) {
        const modal = document.getElementById("modal-fitting-room");
        if (modal && modal.style.display !== "none") {
          startFittingRoomLoop();
        }
      }
    });
  }

  renderFrame(performance.now());
}

function getClothingZoneZIndex(zone) {
  const k = Number(String(zone ?? "").replace(/\D+/g, ""));
  return (FITTING_CONFIG.clothingZoneZIndex && FITTING_CONFIG.clothingZoneZIndex[k]) ?? 0;
}

function sortClothingZoneEntries(zonesMap) {
  return Object.entries(zonesMap || {}).sort(
    ([za], [zb]) => getClothingZoneZIndex(za) - getClothingZoneZIndex(zb)
  );
}

function normalizeSetName(name) {
  if (!name) return "";
  let s = String(name).replace(/^(?:Комплект|Сет|Сборка)\s+/i, "");
  return s.replace(/["'«»]/g, "").trim().toLowerCase();
}

function resolveSpriteFromWardrobe(partId, partKind) {
  const wData = (typeof wardrobeData !== "undefined" && wardrobeData) || (typeof window !== "undefined" && window.wardrobeData) || null;
  if (!wData || !wData.sets) return null;
  const pools = partKind === "tattoo"
    ? [...(wData.sets.regular?.tattoos || []), ...(wData.sets.blind_kolsik?.tattoos || [])]
    : [...(wData.sets.regular?.clothing || []), ...(wData.sets.blind_kolsik?.clothing || [])];
  for (const s of pools) {
    const found = (s.parts || []).find(sp => Number(sp.id || sp.clothingId || sp.tattooId) === Number(partId));
    if (found) return found;
  }
  return null;
}

function resolveLootClothingParts(itm, bossObj = null) {
  if (!itm) return [];
  const partsOut = [];
  const seenZone = new Set();
  const pushPart = (zone, imageUrl, imageBackUrl) => {
    const zk = String(zone ?? "").replace(/\D+/g, "");
    if (!zk || (!imageUrl && !imageBackUrl)) return;
    if (seenZone.has(zk)) return;
    seenZone.add(zk);
    partsOut.push({ zone: zk, imageUrl: imageUrl || "", imageBackUrl: imageBackUrl || "" });
  };

  // Шаг 1: Приоритетный резолв по точным itemIds / modeItemIds / previewParts
  const rawPreviewParts = Array.isArray(itm.previewParts) ? itm.previewParts : [];
  for (const p of rawPreviewParts) {
    const pKind = p.kind || (itm.kind === "clothing_set" || itm.kind === "clothing" ? "clothing" : "");
    if (pKind !== "clothing") continue;
    let z = p.zone;
    let imgU = p.imageUrl || "";
    let backU = p.imageBackUrl || p.backImageUrl || "";
    const wb = resolveSpriteFromWardrobe(p.id || p.clothingId, "clothing");
    if (wb) {
      z = z || wb.zone;
      if (!imgU || /\/P\/|prev_brash|ClothesPreview_/i.test(imgU)) {
        if (wb.imageUrl) imgU = wb.imageUrl;
      }
      if (!backU && (wb.imageBackUrl || wb.backImageUrl)) {
        backU = wb.imageBackUrl || wb.backImageUrl;
      }
    }
    if (!imgU && p.previewUrl && !/\/P\/|prev_brash|ClothesPreview_/i.test(p.previewUrl)) {
      imgU = p.previewUrl;
    }
    pushPart(z, imgU, backU);
  }

  const explicitIds = Array.isArray(itm.modeItemIds) && itm.modeItemIds.length
    ? itm.modeItemIds
    : (Array.isArray(itm.itemIds) ? itm.itemIds : []);
  if (partsOut.length === 0 && explicitIds.length > 0 && (itm.kind === "clothing_set" || itm.kind === "clothing")) {
    for (const pid of explicitIds) {
      const wb = resolveSpriteFromWardrobe(pid, "clothing");
      if (wb) {
        pushPart(wb.zone, wb.imageUrl || "", wb.imageBackUrl || wb.backImageUrl || "");
      }
    }
  }

  // Шаг 2: Fallback по точному нормализованному setName (только если по ID ничего не найдено)
  if (partsOut.length === 0 && itm.kind === "clothing_set") {
    const norm = normalizeSetName(itm.setName || itm.name);
    const wData = (typeof wardrobeData !== "undefined" && wardrobeData) || (typeof window !== "undefined" && window.wardrobeData) || null;
    if (norm && wData && wData.sets) {
      const allClothingSets = [
        ...(wData.sets.regular?.clothing || []),
        ...(wData.sets.blind_kolsik?.clothing || []),
      ];
      const candidates = allClothingSets.filter(s => normalizeSetName(s.setName || s.name) === norm);
      let matchedSet = candidates[0] || null;
      if (candidates.length > 1 && bossObj && bossObj.name) {
        const bLow = String(bossObj.name).trim().toLowerCase();
        const byBoss = candidates.find(s => String(s.sourceText || s.description || "").toLowerCase().includes(bLow));
        if (byBoss) matchedSet = byBoss;
      }
      if (matchedSet && Array.isArray(matchedSet.parts)) {
        for (const p of matchedSet.parts) {
          pushPart(p.zone, p.imageUrl || p.cardPreviewUrl || "", p.imageBackUrl || p.backImageUrl || "");
        }
      }
    }
  } else if (partsOut.length === 0 && itm.kind === "clothing") {
    pushPart(itm.zone, itm.imageUrl || itm.previewUrl || "", itm.imageBackUrl || itm.backImageUrl || "");
  }
  return partsOut;
}

let fittingRenderToken = 0;
let fittingViewSide = "front"; // "front" | "back"

async function prepareFittingRoomLayers(currentToken = null) {
  let charLayers = (wardrobeData && wardrobeData.characterLayers && Object.keys(wardrobeData.characterLayers.clothingZones || {}).length > 0)
    ? wardrobeData.characterLayers
    : (window.characterLayers || (playerProfile && playerProfile.characterLayers) || {});

  if (!charLayers || !charLayers.clothingZones || Object.keys(charLayers.clothingZones).length === 0) {
    try {
      const res = await apiFetch("/wardrobe/overview");
      if (res && res.characterLayers) {
        window.wardrobeData = res;
        charLayers = res.characterLayers;
      } else {
        const prof = await apiFetch("/live/profile");
        if (prof && prof.characterLayers) {
          charLayers = prof.characterLayers;
          window.characterLayers = prof.characterLayers;
        }
      }
    } catch (e) {
      console.warn("Could not preload character layers:", e);
    }
  }

  // 1. Camera Room (Хата) — извлекаем реальный ID папки RoomCameraUrl (например 27 для Бугра, 30 для Гризли, 54 для Торта Люськи)
  let cameraUrl = charLayers.roomCameraUrl || "assets/PrisonV3/RoomCameraUrl/1/1.png";
  let roomFolderId = extractRoomFolderId(charLayers.roomCameraRaw || cameraUrl, "1");
  let cameraId = Number(roomFolderId) || 1;
  if (fittingRoomPreview) {
    if (fittingRoomPreview.type === "camera") {
      cameraUrl = fittingRoomPreview.camera.imageUrl || cameraUrl;
      cameraId = fittingRoomPreview.camera.id || cameraId;
      roomFolderId = String(
        extractRoomFolderId(
          fittingRoomPreview.camera.rawImageUrl || cameraUrl,
          fittingRoomPreview.camera.folderId || fittingRoomPreview.camera.id
        )
      );
    } else if (fittingRoomPreview.type === "loot" && fittingRoomPreview.item.kind === "camera") {
      cameraUrl = fittingRoomPreview.item.previewUrl || cameraUrl;
      cameraId = fittingRoomPreview.item.id || cameraId;
      roomFolderId = extractRoomFolderId(cameraUrl, fittingRoomPreview.item.id);
    }
  }

  const roomImg = await getCanvasImage(cameraUrl);
  if (currentToken && currentToken !== fittingRenderToken) return;

  let resolvedRoomImg = roomImg;
  if (!resolvedRoomImg || resolvedRoomImg.naturalWidth <= 1) {
    resolvedRoomImg = await getCanvasImage(charLayers.roomCameraUrl || "assets/PrisonV3/RoomCameraUrl/default/1.png");
    if (currentToken && currentToken !== fittingRenderToken) return;
  }

  fittingRoomRoomData = { id: roomFolderId, cameraId, img: resolvedRoomImg, url: cameraUrl };

  const layers = [];

  // Tattoos merge from preview
  const tattooZones = { ...(charLayers.tattooZones || {}) };
  if (fittingRoomPreview) {
    if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "tattoos" || fittingRoomPreview.item.kind === "tattoo")) {
      tattooZones[String(fittingRoomPreview.item.zone || 1)] = {
        imageUrl: fittingRoomPreview.item.imageUrl || fittingRoomPreview.item.previewUrl || fittingRoomPreview.item.cardPreviewUrl
      };
    } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "tattoos" || fittingRoomPreview.set.kind === "tattoo_set")) {
      (fittingRoomPreview.set.parts || []).forEach(p => {
        tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl || p.previewUrl || p.cardPreviewUrl };
      });
    } else if (fittingRoomPreview.type === "loot") {
      const itm = fittingRoomPreview.item;
      if (itm.previewParts && Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
        itm.previewParts.forEach(p => {
          if (p.kind === "tattoo") {
            tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl };
          }
        });
      } else if (itm.kind === "tattoo_set") {
        const norm = normalizeSetName(itm.name);
        if (wardrobeData && wardrobeData.sets) {
          const allTattooSets = [
            ...(wardrobeData.sets.regular?.tattoos || []),
            ...(wardrobeData.sets.blind_kolsik?.tattoos || []),
          ];
          const matchedSet = allTattooSets.find(s => normalizeSetName(s.setName) === norm);
          if (matchedSet && Array.isArray(matchedSet.parts)) {
            matchedSet.parts.forEach(p => {
              tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl || p.cardPreviewUrl };
            });
          }
        }
      } else if (itm.kind === "tattoo") {
        tattooZones[String(itm.zone || 1)] = { imageUrl: itm.previewUrl };
      }
    }
  }

  // Parallel pre-warm of all static image layers for current side (zero sequential round-trips)
  try {
    const parallelUrls = new Set();
    if (fittingViewSide === "back") {
      parallelUrls.add(FITTING_CONFIG.playerSpriteBack);
      for (const [zStr, tObj] of Object.entries(tattooZones)) {
        const zNum = Number(zStr);
        if (zNum >= 23 && zNum <= 42) {
          const u = typeof tObj === "object" ? (tObj.imageUrl || tObj.url) : String(tObj);
          if (u) parallelUrls.add(u);
        }
      }
      for (const cVal of Object.values(charLayers.clothingBackZones || {})) {
        const u = typeof cVal === "object" ? (cVal.imageUrl || cVal.url) : String(cVal);
        if (u) parallelUrls.add(u);
      }
    } else {
      parallelUrls.add(FITTING_CONFIG.playerSprite);
      for (const [zStr, tObj] of Object.entries(tattooZones)) {
        const zNum = Number(zStr);
        if (zNum < 23) {
          const u = typeof tObj === "object" ? (tObj.imageUrl || tObj.url) : String(tObj);
          if (u) parallelUrls.add(u);
        }
      }
      const face = charLayers.face || {};
      parallelUrls.add(face.nose || face.noseUrl || "assets/PrisonV3/Face/Nose/Nose1.png");
      parallelUrls.add(face.mouth || face.mouthUrl || "assets/PrisonV3/Face/Mouth/Mouth1.png");
      const _addPreloadImageUrl = (rawU) => {
        if (!rawU) return;
        const s = String(rawU);
        if (/(^|\/)Clotch\/(Zone3|BrushAnim)\//i.test(s) || (!/\.(?:png|webp|jpg|jpeg)(?:\?|$)/i.test(s) && s.includes("/"))) return;
        parallelUrls.add(s);
      };
      for (const cVal of Object.values(charLayers.clothingZones || {})) {
        const u = typeof cVal === "object" ? (cVal.imageUrl || cVal.url) : String(cVal);
        _addPreloadImageUrl(u);
      }
      if (fittingRoomPreview?.type === "set" && Array.isArray(fittingRoomPreview.set?.parts)) {
        for (const p of fittingRoomPreview.set.parts) {
          _addPreloadImageUrl(p.imageUrl || p.previewUrl || p.cardPreviewUrl);
        }
      } else if (fittingRoomPreview?.type === "item") {
        _addPreloadImageUrl(fittingRoomPreview.item?.imageUrl || fittingRoomPreview.item?.previewUrl || fittingRoomPreview.item?.cardPreviewUrl);
      }
    }
    if (parallelUrls.size > 0) {
      await Promise.allSettled([...parallelUrls].map(u => getCanvasImage(u)));
      if (currentToken && currentToken !== fittingRenderToken) return;
    }
  } catch (e) { }

  // Правила перекрытия зон одежды из bundle.js (капюшоны «Буйство», «Отшельник», «Шаман» скрывают головной убор и очки/маску)
  const CLOTHING_SUPPRESS_RULES = {
    83: ["1", "2"],
    274: ["1", "2"],
    323: ["1", "2"],
  };
  const CLOTHING_SUPPRESS_URLS = [
    { match: "clotch/dubil1/", hideZones: ["1", "2"] },
    { match: "clotch/newboss/2/", hideZones: ["1", "2"] },
    { match: "clotch/newclothmain/13/", hideZones: ["1", "2"] },
  ];
  function applyClothingSuppressionRules(zonesMap, previewedZones = null) {
    if (!zonesMap || typeof zonesMap !== "object") return zonesMap;
    const hidden = new Set();
    for (const val of Object.values(zonesMap)) {
      if (!val) continue;
      const cid = typeof val === "object" ? Number(val.clothingId || val.id || 0) : 0;
      const rawUrl = (typeof val === "object" ? (val.imageUrl || val.url || val.imageBackUrl || "") : String(val)).toLowerCase();
      if (cid && CLOTHING_SUPPRESS_RULES[cid]) {
        CLOTHING_SUPPRESS_RULES[cid].forEach(z => hidden.add(String(z)));
      }
      if (typeof val === "object" && Array.isArray(val.hideZones)) {
        val.hideZones.forEach(z => hidden.add(String(z)));
      }
      if (rawUrl) {
        for (const rule of CLOTHING_SUPPRESS_URLS) {
          if (rawUrl.includes(rule.match)) {
            rule.hideZones.forEach(z => hidden.add(String(z)));
          }
        }
      }
    }
    hidden.forEach(z => {
      if (previewedZones && previewedZones.has(String(z))) return;
      delete zonesMap[z];
    });
    return zonesMap;
  }

  // ========================================================================
  // RENDER BACK VIEW (Вид со спины: PlayerSpriteBack + зоны 23..42 + back clothing)
  // ========================================================================
  if (fittingViewSide === "back") {
    // 2a. PlayerSpriteBack Base Body (410 x 574 normalized, density: 880 / 410)
    const backBodyImg = await getCanvasImage(FITTING_CONFIG.playerSpriteBack);
    if (currentToken && currentToken !== fittingRenderToken) return;
    if (backBodyImg) {
      layers.push({
        x: 0,
        y: 0,
        scale: 1.192,
        img: backBodyImg,
        origin: [1, 1],
        resolution: FITTING_CONFIG.density.bodyBack || { legacyWidth: 410, density: 880 / 410 },
      });
    }

    // 2b. Back Tattoos (strictly zones 23..42, identical 410x574 geometry)
    for (const [zStr, tObj] of Object.entries(tattooZones)) {
      const zNum = Number(zStr);
      if (zNum < 23 || zNum > 42) continue;
      const tUrl = typeof tObj === "object" ? tObj.imageUrl || tObj.url : String(tObj);
      if (!tUrl) continue;
      const tImg = await getCanvasImage(tUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (tImg) {
        layers.push({
          x: -205 * 1.192,
          y: -287 * 1.192,
          scale: 1.192,
          origin: [0.5, 0.5],
          img: tImg,
          resolution: { legacyWidth: 410, density: 1 },
        });
      }
    }

    // 2c. Beard / back hair (drawn strictly BEFORE clothingBackZones as in PlayerSpriteBack; beardPhase=0 -> лысая голова)
    const beardPhase = Number(charLayers.beardPhase) || 0;
    if (beardPhase > 0) {
      let beardImg = await getCanvasImage(`assets/Beard/BardDayBack/${beardPhase}.png`);
      if (!beardImg) {
        beardImg = await getCanvasImage(`assets/PrisonV3/Beard/BardDayBack/${beardPhase}.png`);
      }
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (beardImg) {
        layers.push(buildBackBeardLayer(beardImg, beardPhase));
      }
    }

    // 2d. Back Clothing (clothingBackZones - only clothing with confirmed back image)
    const clothingBackZones = { ...(charLayers.clothingBackZones || {}) };
    if (fittingRoomPreview) {
      if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.item?.kind === "clothing")) {
        const itm = fittingRoomPreview.item;
        if (itm.imageBackUrl || itm.backImageUrl) {
          clothingBackZones[String(itm.zone || 1)] = itm.imageBackUrl || itm.backImageUrl;
        }
      } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.set?.kind === "clothing_set")) {
        (fittingRoomPreview.set.parts || []).forEach(p => {
          if (p.imageBackUrl || p.backImageUrl) {
            clothingBackZones[String(p.zone || 1)] = p.imageBackUrl || p.backImageUrl;
          }
        });
      } else if (fittingRoomPreview.type === "loot") {
        const parts = resolveLootClothingParts(fittingRoomPreview.item, fittingRoomPreview.boss);
        for (const p of parts) {
          if (p.imageBackUrl) {
            clothingBackZones[String(p.zone)] = p.imageBackUrl;
          }
        }
      }
    }
    applyClothingSuppressionRules(clothingBackZones);
    for (const [z, cVal] of sortClothingZoneEntries(clothingBackZones)) {
      if (!cVal) continue;
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (!cUrl) continue;
      const cImg = await getCanvasImage(cUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (cImg) {
        layers.push({
          x: 0,
          y: 0,
          scale: 1.192,
          origin: [1, 1],
          img: cImg,
          zIndex: getClothingZoneZIndex(z),
          resolution: { legacyWidth: 410, density: 1 },
        });
      }
    }

  } else {
    // ========================================================================
    // RENDER FRONT VIEW (Вид спереди: PlayerSprite + зоны 1..22 + лицо + одежда)
    // ========================================================================

    // 2a. Base Player Body Sprite
    const bodyImg = await getCanvasImage(FITTING_CONFIG.playerSprite);
    if (currentToken && currentToken !== fittingRenderToken) return;
    if (bodyImg) {
      layers.push({
        x: 0,
        y: 0,
        scale: 1,
        img: bodyImg,
        origin: [1, 1],
        resolution: FITTING_CONFIG.density.body,
      });
    }

    // 2b. Front Tattoos: zones 1..13, 15..22
    for (const [zStr, tObj] of Object.entries(tattooZones)) {
      const zNum = Number(zStr);
      if (zNum === 14) continue;
      if (zNum >= 23) continue; // CRITICAL: zones 23..42 are strictly for PlayerSpriteBack, not front view!
      const tUrl = typeof tObj === "object" ? tObj.imageUrl || tObj.url : String(tObj);
      if (!tUrl) continue;
      const tImg = await getCanvasImage(tUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (tImg) {
        layers.push({ ...FITTING_CONFIG.f, img: tImg });
      }
    }

    // 2c. Face (Eyes atlas, Nose, Mouth) - Drawn strictly ABOVE tattoos so chest/neck tattoos never occlude face!
    const face = charLayers.face || {};
    const eyesUrl = face.eyes || face.eyesUrl || "assets/PrisonV3/Face/EyesAnim/Eyes3/Eyes3.png";
    const rawEyesFolder = extractRawAssetPath(eyesUrl).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
    const eyesName = rawEyesFolder.split("/").filter(Boolean).pop() || "Eyes3";
    if (eyesUrl.includes("/EyesAnim/")) {
      const atlas = await loadAtlas(rawEyesFolder, eyesName, "png");
      const offset = FITTING_CONFIG.eyesOffsets[eyesName] || { x: -202, y: -602, scale: 1 };
      if (atlas) {
        layers.push({ ...offset, atlas, resolution: FITTING_CONFIG.density.eyes });
      }
    } else {
      const eyesImg = await getCanvasImage(eyesUrl);
      if (eyesImg) {
        layers.push({ ...FITTING_CONFIG.eyesOffsets.Eyes3, img: eyesImg, resolution: FITTING_CONFIG.density.eyes });
      }
    }

    const noseUrl = face.nose || face.noseUrl || "assets/PrisonV3/Face/Nose/Nose1.png";
    const noseImg = await getCanvasImage(noseUrl);
    if (noseImg) {
      layers.push({ ...FITTING_CONFIG.faceOffsets.nose, img: noseImg, resolution: FITTING_CONFIG.density.nose });
    }

    const mouthUrl = face.mouth || face.mouthUrl || "assets/PrisonV3/Face/Mouth/Mouth1.png";
    const mouthInsertIdx = layers.length;

    // 2d. Clothing & Beard
    const clothingZones = { ...(charLayers.clothingZones || {}) };
    const previewedClothingZones = new Set();
    const _normZoneKey = (zVal) => String(zVal ?? "1").replace(/\D+/g, "") || "1";
    if (fittingRoomPreview) {
      if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.item.kind === "clothing")) {
        const zk = _normZoneKey(fittingRoomPreview.item.zone);
        clothingZones[zk] = fittingRoomPreview.item.imageUrl || fittingRoomPreview.item.previewUrl || fittingRoomPreview.item.cardPreviewUrl;
        previewedClothingZones.add(zk);
      } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.set.kind === "clothing_set")) {
        (fittingRoomPreview.set.parts || []).forEach(p => {
          const zk = _normZoneKey(p.zone);
          clothingZones[zk] = p.imageUrl || p.previewUrl || p.cardPreviewUrl;
          previewedClothingZones.add(zk);
        });
      } else if (fittingRoomPreview.type === "loot") {
        const parts = resolveLootClothingParts(fittingRoomPreview.item, fittingRoomPreview.boss);
        for (const p of parts) {
          if (p.imageUrl) {
            const zk = _normZoneKey(p.zone);
            clothingZones[zk] = p.imageUrl;
            previewedClothingZones.add(zk);
          }
        }
      }
    }

    if (!clothingZones["6"]) {
      clothingZones["6"] = FITTING_CONFIG.defaultKist;
    }

    // Применяем игровое правило перекрытия зон (капюшон скрывает головной убор и очки/маску, но не скрывает явно примеряемый предмет)
    applyClothingSuppressionRules(clothingZones, previewedClothingZones);

    // Если в Zone 3 нет активной вещи для рта - рисуем стандартный face.mouth в своем Z-слое
    let zone3Rendered = false;
    let zone3Layer = null;
    if (clothingZones["3"]) {
      const cVal = clothingZones["3"];
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (cUrl) {
        const isZone3Atlas = /(^|\/)Clotch\/Zone3\//i.test(cUrl) || (!/\.(?:png|webp|jpg|jpeg)$/i.test(cUrl) && cUrl.includes("/"));
        if (isZone3Atlas) {
          const mMatch = cUrl.match(/Zone3\/(\d+)(?:\/|$)/i) || cUrl.match(/(\d+)(?:_config)?\.(?:png|webp|json)$/i);
          const mouthId = mMatch ? Number(mMatch[1]) : 1;
          const rawFolder = extractRawAssetPath(cUrl).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
          const atlas = await loadAtlas(rawFolder, String(mouthId), "clothing");
          const offset = FITTING_CONFIG.mouthOffsets[mouthId] || FITTING_CONFIG.staticClothingOffsets[3] || { x: -208, y: -544, scale: 1.2 };
          if (atlas) {
            zone3Layer = { ...offset, atlas, overEyes: true };
            zone3Rendered = true;
          }
        } else {
          const cImg = await getCanvasImage(cUrl);
          if (cImg) {
            const offset = FITTING_CONFIG.staticClothingOffsets[3] || { x: 0, y: 0, scale: 1 };
            zone3Layer = { ...offset, img: cImg, overEyes: true };
            zone3Rendered = true;
          }
        }
      }
    }
    if (!zone3Rendered) {
      const mouthImg = await getCanvasImage(mouthUrl);
      if (mouthImg) {
        layers.splice(mouthInsertIdx, 0, { ...FITTING_CONFIG.faceOffsets.mouth, img: mouthImg, resolution: FITTING_CONFIG.density.mouth });
      }
    }

    // Footwear / lower clothing: Zone 7 (shoes/socks) first, then Zone 5 (pants) on top
    for (const z of ["7", "5"]) {
      if (clothingZones[z]) {
        const cVal = clothingZones[z];
        const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
        if (cUrl) {
          const cImg = await getCanvasImage(cUrl);
          if (cImg) {
            const offset = FITTING_CONFIG.staticClothingOffsets[Number(z)] || { x: 0, y: 0, scale: 1 };
            layers.push({ ...offset, img: cImg, zIndex: getClothingZoneZIndex(z) });
          }
        }
      }
    }

    // Beard
    const beardPhase = Number(charLayers.beardPhase) || 0;
    if (beardPhase > 0) {
      const beardUrl = `assets/PrisonV3/Beard/BeardDay/${beardPhase}.png`;
      const beardImg = await getCanvasImage(beardUrl);
      if (beardImg) {
        layers.push({ ...FITTING_CONFIG.h, img: beardImg, resolution: FITTING_CONFIG.density.beard });
      }
    }

    // Front clothing: Zone 4 (jacket/shirt), Zone 8 (raven), Zone 2 (mask/glasses), Zone 1 (hat/cap/hood)
    for (const z of ["4", "8", "2", "1"]) {
      if (clothingZones[z]) {
        const cVal = clothingZones[z];
        const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
        if (cUrl) {
          const cImg = await getCanvasImage(cUrl);
          if (cImg) {
            const offset = FITTING_CONFIG.staticClothingOffsets[Number(z)] || { x: 0, y: 0, scale: 1 };
            layers.push({ ...offset, img: cImg, zIndex: getClothingZoneZIndex(z), overEyes: (z === "1" || z === "2") });
          }
        }
      }
    }

    // Zone 6: Brush hand / item
    if (clothingZones["6"]) {
      const cVal = clothingZones["6"];
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (cUrl) {
        const isBrushAnim = cUrl.includes("BrushAnim");
        if (isBrushAnim) {
          const match = cUrl.match(/BrushAnim\/(\d+)\//i);
          const brushId = match ? Number(match[1]) : 12;
          const rawFolder = extractRawAssetPath(cUrl).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
          const atlas = await loadAtlas(rawFolder, `Brush${brushId}`, "clothing");
          const offset = FITTING_CONFIG.brushOffsets[brushId] || FITTING_CONFIG.b;
          if (atlas) {
            layers.push({ ...offset, atlas });
          }
        } else {
          const kistImg = await getCanvasImage(cUrl);
          if (kistImg) {
            layers.push({ ...FITTING_CONFIG.b, img: kistImg });
          }
        }
      }
    }

    // Zone 3: Face mask / mouth accessory (animated atlas Clotch/Zone3/N/ or static)
    if (zone3Layer) {
      layers.push(zone3Layer);
    }

    // Zone 14 tattoo (drawn over hand)
    if (tattooZones["14"]) {
      const t14Url = typeof tattooZones["14"] === "object" ? tattooZones["14"].imageUrl : String(tattooZones["14"]);
      if (t14Url) {
        const t14Img = await getCanvasImage(t14Url);
        if (t14Img) {
          layers.push({ ...FITTING_CONFIG.f, img: t14Img, overEyes: true });
        }
      }
    }
  }

  if (currentToken && currentToken !== fittingRenderToken) return;

  fittingRoomActiveLayers = layers;
  fittingRoomLayersReady = true;

  // Render static layers (room + body + tattoos + static clothing) to offscreen composite buffer ONCE
  if (!fittingRoomStaticCanvas) {
    fittingRoomStaticCanvas = document.createElement("canvas");
    fittingRoomStaticCanvas.width = 1510;
    fittingRoomStaticCanvas.height = 1124;
    fittingRoomStaticCtx = fittingRoomStaticCanvas.getContext("2d");
  }
  if (!fittingRoomTopStaticCanvas) {
    fittingRoomTopStaticCanvas = document.createElement("canvas");
    fittingRoomTopStaticCanvas.width = 1510;
    fittingRoomTopStaticCanvas.height = 1124;
    fittingRoomTopStaticCtx = fittingRoomTopStaticCanvas.getContext("2d");
  }

  const staticLayers = [];
  const topStaticLayers = [];
  const animLayers = [];
  for (const l of layers) {
    if (l.atlas) {
      animLayers.push(l);
    } else if (l.overEyes) {
      topStaticLayers.push(l);
    } else {
      staticLayers.push(l);
    }
  }
  fittingRoomAnimLayers = animLayers;

  const drawStaticBucket = (targetCtx, bucket) => {
    targetCtx.save();
    try {
      targetCtx.setTransform(2, 0, 0, 2, 0, 0);
      targetCtx.clearRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      targetCtx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
      targetCtx.save();
      targetCtx.translate(FITTING_CONFIG.o.x, FITTING_CONFIG.o.y);
      targetCtx.scale(FITTING_CONFIG.o.scale, FITTING_CONFIG.o.scale);

      for (const layer of bucket) {
        if (layer.angle) {
          targetCtx.save();
          targetCtx.translate(layer.x, layer.y);
          targetCtx.rotate((layer.angle * Math.PI) / 180);
          drawLayer(targetCtx, { ...layer, x: 0, y: 0 }, 0);
          targetCtx.restore();
        } else {
          drawLayer(targetCtx, layer, 0);
        }
      }
      targetCtx.restore();
    } finally {
      targetCtx.restore();
    }
  };

  drawStaticBucket(fittingRoomStaticCtx, staticLayers);
  drawStaticBucket(fittingRoomTopStaticCtx, topStaticLayers);
}

function openFittingRoom(previewData = null) {
  if (
    typeof isWardrobePreviewableReward === "function" &&
    previewData &&
    previewData.item &&
    !isWardrobePreviewableReward(previewData.item, previewData.kind || previewData.type || "")
  ) {
    return;
  }
  fittingRoomPreview = previewData;
  const currentToken = ++fittingRenderToken;

  // 1. Immediately cancel running animation loop
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }

  // 2. Clear out active layers immediately so previous preview item never lingers
  fittingRoomActiveLayers = [];
  fittingRoomLayersReady = false;
  if (fittingRoomStaticCtx) {
    fittingRoomStaticCtx.save();
    fittingRoomStaticCtx.setTransform(1, 0, 0, 1, 0, 0);
    fittingRoomStaticCtx.clearRect(0, 0, fittingRoomStaticCanvas.width, fittingRoomStaticCanvas.height);
    fittingRoomStaticCtx.restore();
  }
  if (fittingRoomTopStaticCtx) {
    fittingRoomTopStaticCtx.save();
    fittingRoomTopStaticCtx.setTransform(1, 0, 0, 1, 0, 0);
    fittingRoomTopStaticCtx.clearRect(0, 0, fittingRoomTopStaticCanvas.width, fittingRoomTopStaticCanvas.height);
    fittingRoomTopStaticCtx.restore();
  }

  // Smart side selection:
  // If preview item/set contains ONLY back zones (zone >= 23 or side === "back"), open in "back" view!
  // If front or mixed (front + back), start in "front" view with rotate button to toggle!
  let hasFront = false;
  let hasBack = false;

  if (previewData) {
    if (previewData.type === "item") {
      const itm = previewData.item || {};
      const z = Number(itm.zone || 1);
      if (z >= 23 || itm.side === "back" || itm.isBackZone) {
        hasBack = true;
      } else {
        hasFront = true;
      }
    } else if (previewData.type === "set") {
      const parts = previewData.set?.parts || [];
      parts.forEach(p => {
        const z = Number(p.zone || 1);
        if (z >= 23 || p.side === "back" || p.isBackZone) {
          hasBack = true;
        } else {
          hasFront = true;
        }
      });
    } else if (previewData.type === "loot") {
      const itm = previewData.item || {};
      if (itm.previewParts && Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
        itm.previewParts.forEach(p => {
          const z = Number(p.zone || 1);
          if (z >= 23 || p.side === "back" || p.isBackZone) {
            hasBack = true;
          } else {
            hasFront = true;
          }
        });
      } else {
        const z = Number(itm.zone || 1);
        if (z >= 23 || itm.side === "back" || itm.isBackZone) {
          hasBack = true;
        } else {
          hasFront = true;
        }
      }
    }
  }

  if (hasBack && !hasFront) {
    fittingViewSide = "back";
  } else if (!canRotateFittingPreview(previewData)) {
    fittingViewSide = "front";
  } else {
    fittingViewSide = "front";
  }

  const overlay = document.getElementById("fitting-loading-overlay");
  if (overlay) overlay.style.display = "flex";

  const modal = document.getElementById("modal-fitting-room");
  const badgeEl = document.getElementById("fitting-item-badge");
  const descEl = document.getElementById("fitting-item-desc");
  const applyBtn = document.getElementById("btn-apply-fitting");
  const toggleSetBtn = document.getElementById("btn-toggle-fitting-set");
  if (toggleSetBtn) {
    toggleSetBtn.style.display = "none";
  }

  if (previewData) {
    if (previewData.type === "item") {
      const itm = previewData.item || {};
      const isSingleDrop = previewData.mode === "single_drop";
      const parentSet = previewData.parentSet || null;
      const dropMeta = previewData.dropMeta || {};
      const bonusHtml = formatFittingBonusesHtml(itm.bonuses || (parentSet ? (parentSet.maxBonus || parentSet.bonuses) : null));
      function _escFr(v) {
        if (typeof escapeHtml === "function") return escapeHtml(v);
        return String(v ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }
      if (isSingleDrop) {
        const isTattooKind = String(previewData.kind || "").includes("tattoo");
        const prefix = isTattooKind ? "Выпавшая наколка" : "Выпавшая вещь";
        const setLabel = parentSet?.setName || dropMeta.setName || "";
        const partLabel = dropMeta.zoneLabel || itm.name || `Зона ${itm.zone || 1}`;
        const cleanTitle = setLabel && (!itm.name || normalizeSetName(itm.name) === normalizeSetName(setLabel))
          ? `${setLabel} - ${partLabel}`
          : (setLabel && !String(itm.name || "").toLowerCase().includes(setLabel.toLowerCase()) ? `${setLabel} - ${itm.name}` : (itm.name || partLabel));
        badgeEl.textContent = `${prefix}: ${cleanTitle}`;
        if (parentSet) {
          const ownedCount = (parentSet.parts || []).filter(p => p.owned).length;
          const totalCount = parentSet.totalParts || (parentSet.parts || []).length;
          descEl.innerHTML = `Собрано: ${_escFr(ownedCount)}/${_escFr(totalCount)}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
          if (toggleSetBtn) {
            toggleSetBtn.style.display = "block";
            toggleSetBtn.textContent = `Весь комплект (${ownedCount}/${totalCount})`;
          }
        } else {
          descEl.innerHTML = `Зона: ${_escFr(partLabel)}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
        }
      } else {
        badgeEl.textContent = `Примерка: ${itm.name}`;
        descEl.innerHTML = `Зона: ${_escFr(itm.zone)} ${bonusHtml ? `| ${bonusHtml}` : `| ${_escFr(itm.description || 'Часть сета')}`}`;
      }
      if (applyBtn) {
        applyBtn.disabled = false;
        if (itm.owned || isSingleDrop) {
          applyBtn.style.display = "block";
          applyBtn.textContent = isSingleDrop
            ? (String(previewData.kind || "").includes("tattoo") ? "Надеть наколку в игре" : "Надеть эту вещь в игре")
            : "Надеть в игре";
        } else if (itm.price && Number(itm.price) > 0) {
          applyBtn.style.display = "block";
          const curRu = formatShopCurrencyRu(itm.currency, itm.price);
          applyBtn.textContent = `Купить в игре (${formatNum(itm.price)}${curRu ? ' ' + curRu : ''})`;
        } else {
          applyBtn.style.display = "none";
        }
      }
    } else if (previewData.type === "set") {
      badgeEl.textContent = `Примерка сета: ${previewData.set.setName}`;
      const bonusHtml = formatFittingBonusesHtml(previewData.set.maxBonus || previewData.set.bonuses);
      const ownedCount = (previewData.set.parts || []).filter(p => p.owned).length;
      const totalCount = previewData.set.totalParts || (previewData.set.parts || []).length;
      descEl.innerHTML = `Всего частей: ${totalCount} | Собрано: ${ownedCount}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
      if (toggleSetBtn && previewData.singleDropContext) {
        toggleSetBtn.style.display = "block";
        toggleSetBtn.textContent = "Только выпавшая вещь";
      }
      if (applyBtn) {
        applyBtn.style.display = "block";
        if (ownedCount === 0) {
          applyBtn.disabled = true;
          applyBtn.textContent = "Нет собранных частей";
        } else {
          applyBtn.disabled = false;
          applyBtn.textContent = ownedCount < totalCount
            ? `Надеть сет в игре (${ownedCount}/${totalCount})`
            : "Надеть сет в игре";
        }
      }
    } else if (previewData.type === "camera") {
      const isSingleDrop = previewData.mode === "single_drop";
      badgeEl.textContent = `${isSingleDrop ? 'Выпавшая хата' : 'Примерка хаты'}: ${previewData.camera.name}`;
      const bonusHtml = formatFittingBonusesHtml(previewData.camera.bonuses);
      const curCamRu = formatShopCurrencyRu(previewData.camera.currency, previewData.camera.price);
      const statusTxt = (previewData.camera.owned || isSingleDrop) ? "В наличии" : `Цена: ${formatNum(previewData.camera.price)}${curCamRu ? ' ' + curCamRu : ''}`;
      descEl.innerHTML = `${statusTxt}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
      if (applyBtn) {
        applyBtn.disabled = false;
        applyBtn.style.display = "block";
        applyBtn.textContent = (previewData.camera.owned || isSingleDrop) ? "Выбрать хату" : "Купить хату";
      }
    } else if (previewData.type === "loot") {
      const itm = previewData.item;
      badgeEl.textContent = `Примерка лута: ${itm.name}`;
      descEl.textContent = `${itm.bonusText || 'Дроп'} | Награда за босса ${previewData.boss?.name || ''}`;
      if (applyBtn) {
        applyBtn.style.display = "none";
      }
    }
  } else {
    if (badgeEl) badgeEl.textContent = "Мой персонаж";
    if (descEl) descEl.textContent = "Текущий образ арестанта";
    if (applyBtn) applyBtn.style.display = "none";
  }

  if (badgeEl) badgeEl.title = badgeEl.textContent;
  if (modal) modal.style.display = "flex";
  drawFittingRoomStage(currentToken);
}

function closeFittingRoom() {
  const modal = document.getElementById("modal-fitting-room");
  if (modal) modal.style.display = "none";
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }
  const staleSpineCanvas = document.getElementById("spine-room-canvas");
  if (staleSpineCanvas) staleSpineCanvas.remove();
  if (window.SpineRoomPlayer) {
    window.SpineRoomPlayer.stop();
  }
  fittingRoomPreview = null;
}

/**
 * Единый метод открытия модального окна Примерочной с предпросмотром вещи/сета/хаты.
 * Используется и в разделе "Тату и Шмот", и при клике на дроп в Уведомлениях.
 */
function isDropItemPreviewable(item) {
  if (!item || typeof item !== "object") return false;
  if (item.previewable === false) return false;
  const kind = String(item.kind || item.type || "").toLowerCase().trim();
  const icon = String(item.icon || item.imageUrl || "").toLowerCase();
  const title = String(item.title || item.name || "").toLowerCase();
  if (
    [
      "stashed_gear", "stash_gear", "stashgear", "stashgear_reward",
      "stash", "nycka", "hides", "currency", "baul", "keys", "resource", "weapon", "other"
    ].includes(kind) ||
    icon.includes("stashed_gear.webp") ||
    icon.includes("stash.webp") ||
    title.includes("заныкан")
  ) {
    return false;
  }
  const allowedCosmetic = ["clothing", "clothing_set", "complect", "tattoo", "tattoos", "tattoo_set", "tattoo_pool", "room", "camera"].includes(kind);
  if (!allowedCosmetic) return false;
  return Boolean(item.itemId || item.id || item.clothingId || item.tattooId || item.cameraId || item.roomId || item.setId || item.setName || item.set_name);
}
window.isDropItemPreviewable = isDropItemPreviewable;

function openNotificationDropPreview(drop = {}) {
  if (typeof isDropItemPreviewable === "function") {
    if (!isDropItemPreviewable(drop)) return Promise.resolve();
  } else if (!drop || typeof drop !== "object" || drop.previewable === false || ["stashed_gear", "stash_gear", "stashgear", "stashgear_reward", "stash", "nycka"].includes(String(drop.kind || drop.type || "").toLowerCase())) {
    return Promise.resolve();
  }
  return openItemPreviewModal({
    mode: "single_drop",
    type: drop.type || drop.kind || "tattoo",
    kind: drop.kind || drop.type || "",
    itemId: drop.itemId ?? drop.id ?? drop.clothingId ?? drop.tattooId ?? drop.cameraId ?? null,
    clothingId: drop.clothingId ?? null,
    tattooId: drop.tattooId ?? null,
    cameraId: drop.cameraId ?? drop.roomId ?? null,
    setId: drop.setId || drop.setName || drop.set_name || null,
    setName: drop.setName || drop.set_name || "",
    name: drop.name || drop.title || "",
    imageUrl: drop.imageUrl || drop.previewUrl || "",
    imageBackUrl: drop.imageBackUrl || "",
    zone: drop.zone ?? null,
    zoneLabel: drop.zoneLabel || "",
    isBackZone: drop.isBackZone ?? null,
  });
}
window.openNotificationDropPreview = openNotificationDropPreview;

async function openItemPreviewModal(opts = {}) {
  const {
    mode = "auto",
    type = "tattoo",
    itemId = null,
    clothingId = null,
    tattooId = null,
    cameraId = null,
    setId = null,
    setName = "",
    name = "",
    imageUrl = "",
    imageBackUrl = "",
    kind = "",
    zone = 1,
    zoneLabel = "",
    isBackZone = null,
    set = null,
  } = opts || {};
  if (!wardrobeData) {
    try {
      const ov = await apiFetch("/wardrobe/overview");
      if (ov && ov.success) {
        wardrobeData = ov;
        window.wardrobeData = ov;
      }
    } catch (e) {
      console.debug("Could not preload wardrobe overview for preview modal:", e);
    }
  }

  const resolvedId = itemId ?? clothingId ?? tattooId ?? cameraId ?? null;
  const normType = String(type || kind || "").toLowerCase();
  const isSingleDrop = mode === "single_drop";

  if (normType === "room" || normType === "camera") {
    const cams = wardrobeData?.cameras || [];
    const matchedCam = cams.find(c => (resolvedId != null && String(c.id) === String(resolvedId)) || (name && c.name === name));
    openFittingRoom({
      type: "camera",
      mode: isSingleDrop ? "single_drop" : "auto",
      camera: matchedCam || {
        id: resolvedId || 1,
        name: name || "Камера",
        imageUrl: proxyAssetUrl(imageUrl),
        owned: isSingleDrop,
        price: 0,
        currency: "",
      },
    });
    return;
  }

  const subKind = normType.includes("cloth") ? "clothing" : "tattoos";
  const allSets = [
    ...(wardrobeData?.sets?.regular?.[subKind] || []),
    ...(wardrobeData?.sets?.blind_kolsik?.[subKind] || []),
    ...(wardrobeData?.sets?.regular?.tattoos || []),
    ...(wardrobeData?.sets?.regular?.clothing || []),
    ...(wardrobeData?.sets?.blind_kolsik?.tattoos || []),
    ...(wardrobeData?.sets?.blind_kolsik?.clothing || []),
  ];

  // Explicit full-set preview (only when NOT in single_drop mode and no specific itemId unless mode==="set")
  if (set && Array.isArray(set.parts) && !isSingleDrop) {
    openFittingRoom({ type: "set", set, kind: subKind });
    return;
  }
  if (!isSingleDrop && resolvedId == null && (setId || name)) {
    const normTarget = normalizeSetName(name || String(setId || ""));
    const matchedSet = allSets.find(s =>
      (setId != null && (String(s.id) === String(setId) || String(s.setName) === String(setId)))
      || (normTarget && normalizeSetName(s.setName) === normTarget)
    );
    if (matchedSet) {
      const resolvedKind = (wardrobeData?.sets?.regular?.clothing || []).includes(matchedSet) || (wardrobeData?.sets?.blind_kolsik?.clothing || []).includes(matchedSet)
        ? "clothing"
        : "tattoos";
      openFittingRoom({ type: "set", set: matchedSet, kind: resolvedKind });
      return;
    }
  }

  // Match individual part across sets (always prioritized when resolvedId is present or in single_drop mode)
  let matchedPart = null;
  let matchedParentSet = null;
  let matchedKind = subKind;
  for (const s of allSets) {
    const found = (s.parts || []).find(p =>
      (resolvedId != null && String(p.id) === String(resolvedId))
      || (resolvedId == null && name && String(p.name || "").toLowerCase() === String(name).toLowerCase())
    );
    if (found) {
      matchedPart = found;
      matchedParentSet = s;
      matchedKind = ((wardrobeData?.sets?.regular?.clothing || []).includes(s) || (wardrobeData?.sets?.blind_kolsik?.clothing || []).includes(s))
        ? "clothing"
        : "tattoos";
      break;
    }
  }

  if (matchedPart) {
    const partItem = isSingleDrop ? { ...matchedPart, owned: true } : { ...matchedPart };
    if (!partItem.kind && !partItem.type) {
      partItem.kind = matchedKind === "clothing" ? "clothing" : "tattoo";
    }
    openFittingRoom({
      type: "item",
      mode: isSingleDrop ? "single_drop" : "auto",
      item: partItem,
      kind: matchedKind,
      parentSet: matchedParentSet,
      dropMeta: { setName: setName || setId || matchedParentSet?.setName || "", zoneLabel },
    });
    return;
  }

  if (isSingleDrop) {
    const numZone = Number(zone) || 1;
    const isBack = isBackZone != null ? Boolean(isBackZone) : (subKind === "tattoos" && numZone >= 23);
    const fallbackSet = (setId || setName)
      ? allSets.find(s => normalizeSetName(s.setName) === normalizeSetName(setName || String(setId || ""))) || null
      : null;
    openFittingRoom({
      type: "item",
      mode: "single_drop",
      kind: subKind,
      parentSet: fallbackSet,
      dropMeta: { setName: setName || setId || "", zoneLabel },
      item: {
        id: resolvedId,
        kind: subKind === "clothing" ? "clothing" : "tattoo",
        name: name || zoneLabel || "Предмет",
        zone: numZone,
        side: isBack ? "back" : "front",
        isBackZone: isBack,
        imageUrl: proxyAssetUrl(imageUrl),
        rawImageUrl: imageUrl,
        imageBackUrl: proxyAssetUrl(imageBackUrl),
        owned: true,
      },
    });
    return;
  }

  // Fallback direct loot/item preview using provided metadata
  openFittingRoom({
    type: "loot",
    item: {
      id: resolvedId,
      name: name || "Предмет",
      kind: normType.includes("cloth") ? (normType.includes("set") ? "clothing_set" : "clothing") : (normType.includes("set") ? "tattoo_set" : "tattoo"),
      zone: Number(zone) || 1,
      previewUrl: proxyAssetUrl(imageUrl),
      bonusText: "Дроп / награда",
    },
    boss: { name: "" },
  });
}
window.openItemPreviewModal = openItemPreviewModal;

async function drawFittingRoomStage(currentToken = null) {
  const stage = document.getElementById("fitting-stage");
  if (!stage) return;

  const myToken = currentToken || ++fittingRenderToken;

  // Clean up any legacy separate spine canvas so querySelector("#fitting-main-canvas") is unambiguous
  const staleSpine = stage.querySelector("#spine-room-canvas");
  if (staleSpine) staleSpine.remove();

  let canvas = stage.querySelector("#fitting-main-canvas");
  if (!canvas) {
    canvas = document.createElement("canvas");
    canvas.id = "fitting-main-canvas";
    canvas.width = 1510;
    canvas.height = 1124;
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.objectFit = "contain";
    canvas.style.display = "block";
    stage.prepend(canvas);
  }

  // Rotate character button (front <-> back toggle)
  let rotBtn = stage.querySelector("#btn-fitting-rotate");
  if (!rotBtn) {
    rotBtn = document.createElement("button");
    rotBtn.id = "btn-fitting-rotate";
    rotBtn.className = "btn-fitting-rotate";
    rotBtn.title = "Развернуть персонажа (перед / спина)";
    rotBtn.setAttribute("aria-label", "Развернуть персонажа");
    rotBtn.innerHTML = '<img src="/static/assets/icons/back_poworot.webp" alt="Развернуть" draggable="false" />';
    stage.appendChild(rotBtn);
  } else {
    const rotImg = rotBtn.querySelector("img");
    if (!rotImg || (rotImg.complete && rotImg.naturalWidth === 0)) {
      rotBtn.innerHTML = '<img src="/static/assets/icons/back_poworot.webp" alt="Развернуть" draggable="false" />';
    }
  }
  rotBtn.style.display = canRotateFittingPreview(fittingRoomPreview) ? "flex" : "none";
  rotBtn.onclick = (e) => {
    e.stopPropagation();
    fittingViewSide = (fittingViewSide === "front" ? "back" : "front");
    const overlay = document.getElementById("fitting-loading-overlay");
    if (overlay) overlay.style.display = "flex";
    const nextToken = ++fittingRenderToken;
    prepareFittingRoomLayers(nextToken)
      .then(() => {
        if (nextToken !== fittingRenderToken) return;
        startFittingRoomLoop();
      })
      .catch((err) => {
        console.warn("Fitting room rotate error:", err);
      })
      .finally(() => {
        if (nextToken === fittingRenderToken && overlay) overlay.style.display = "none";
      });
  };

  let overlay = stage.querySelector("#fitting-loading-overlay");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.id = "fitting-loading-overlay";
    overlay.className = "fitting-loading-overlay";
    overlay.style.display = "flex";
    overlay.innerHTML = '<div class="spinner-sm"></div><span style="font-size: 11px; color: #fff; margin-top: 6px;">Загрузка спрайтов...</span>';
    stage.appendChild(overlay);
  }

  try {
    await prepareFittingRoomLayers(myToken);
    if (myToken !== fittingRenderToken) return;

    const curRoomId = fittingRoomRoomData
      ? (Number(extractRoomFolderId(fittingRoomRoomData.url || fittingRoomRoomData.img?.src, fittingRoomRoomData.id)) || fittingRoomRoomData.id)
      : null;
    if (curRoomId && window.SpineRoomPlayer && window.SpineRoomPlayer.isAnimatedRoom(curRoomId)) {
      await Promise.race([
        window.SpineRoomPlayer.preload(curRoomId),
        new Promise((res) => setTimeout(res, 8000)),
      ]);
      if (myToken !== fittingRenderToken) return;
    } else if (window.SpineRoomPlayer) {
      window.SpineRoomPlayer.stop();
    }
  } catch (err) {
    console.warn("Fitting room render error:", err);
  } finally {
    if (myToken === fittingRenderToken && overlay) overlay.style.display = "none";
  }

  // Start rendering only after BOTH character layers and room foreground (Spine/bundle) are ready
  startFittingRoomLoop();

  // Background preheat for opposite side
  setTimeout(() => {
    try {
      const charL = wardrobeData?.characterLayers || window.characterLayers || {};
      if (fittingViewSide === "front") {
        const backUrls = [
          FITTING_CONFIG.playerSpriteBack,
          ...Object.entries(charL.tattooZones || {}).filter(([z]) => Number(z) >= 23).map(([, t]) => (typeof t === "object" ? t.imageUrl : t)),
          ...Object.values(charL.clothingBackZones || {}).map(c => (typeof c === "object" ? c.imageUrl : c)),
        ].filter(Boolean);
        if (backUrls.length > 0) batchLoadAssets(backUrls);
      } else {
        const frontUrls = [
          FITTING_CONFIG.playerSprite,
          ...Object.entries(charL.tattooZones || {}).filter(([z]) => Number(z) < 23).map(([, t]) => (typeof t === "object" ? t.imageUrl : t)),
          ...Object.values(charL.clothingZones || {}).map(c => (typeof c === "object" ? c.imageUrl : c)),
        ].filter(Boolean);
        if (frontUrls.length > 0) batchLoadAssets(frontUrls);
      }
    } catch (e) { }
  }, 100);
}

// Wardrobe Tab switching
document.querySelectorAll(".wardrobe-nav-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".wardrobe-nav-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    wardrobeTab = tab.getAttribute("data-wtab");
    renderWardrobe();
  });
});

// Wardrobe Subtabs switching
document.querySelectorAll(".wardrobe-subtab").forEach(subtab => {
  subtab.addEventListener("click", () => {
    document.querySelectorAll(".wardrobe-subtab").forEach(s => s.classList.remove("active"));
    subtab.classList.add("active");
    wardrobeSubtab = subtab.getAttribute("data-wsub");
    renderWardrobe();
  });
});

// Show Character Button
document.getElementById("btn-show-character")?.addEventListener("click", () => {
  openFittingRoom(null);
});

// Wardrobe Search Input
document.getElementById("wardrobe-search")?.addEventListener("input", (e) => {
  wardrobeSearchQuery = e.target.value.trim();
  renderWardrobeSets();
});

// Wardrobe Status Pills
document.querySelectorAll("#wardrobe-status-pills .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#wardrobe-status-pills .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    wardrobeFilterStatus = pill.getAttribute("data-wstatus");
    renderWardrobeSets();
  });
});

// Can Buy Toggle
document.getElementById("filter-can-buy")?.addEventListener("change", (e) => {
  wardrobeFilterCanBuy = e.target.checked;
  renderWardrobeSets();
});

// Bonus Filter Buttons
document.querySelectorAll(".bonus-filter-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".bonus-filter-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    wardrobeFilterBonus = btn.getAttribute("data-wbonus");
    renderWardrobeSets();
  });
});

// Source Filter Pills
document.querySelectorAll("#wardrobe-source-pills .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#wardrobe-source-pills .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    wardrobeFilterSource = pill.getAttribute("data-wsource");
    renderWardrobeSets();
  });
});

// Summary Details Toggle
document.getElementById("btn-toggle-summary-details")?.addEventListener("click", () => {
  const det = document.getElementById("wardrobe-summary-details");
  const btn = document.getElementById("btn-toggle-summary-details");
  if (!det) return;
  const isHidden = det.style.display === "none";
  det.style.display = isHidden ? "block" : "none";
  if (btn) btn.textContent = isHidden ? "Подробности ▲" : "Подробности ▼";
});

// Filters Collapsible Toggle
document.getElementById("btn-toggle-filters")?.addEventListener("click", () => {
  const cont = document.getElementById("wardrobe-filters-content");
  const btn = document.getElementById("btn-toggle-filters");
  if (!cont) return;
  const isHidden = cont.style.display === "none";
  cont.style.display = isHidden ? "block" : "none";
  if (btn) btn.textContent = isHidden ? "Развернуть" : "Свернуть";
});

// Fitting Room Controls
document.getElementById("btn-close-fitting")?.addEventListener("click", closeFittingRoom);
document.getElementById("modal-fitting-room")?.addEventListener("click", (e) => {
  if (e.target.id === "modal-fitting-room") closeFittingRoom();
});
document.getElementById("btn-reset-fitting")?.addEventListener("click", () => {
  openFittingRoom(null);
});
document.getElementById("btn-toggle-fitting-set")?.addEventListener("click", () => {
  if (!fittingRoomPreview) return;
  if (fittingRoomPreview.type === "item" && fittingRoomPreview.parentSet) {
    openFittingRoom({
      type: "set",
      set: fittingRoomPreview.parentSet,
      kind: fittingRoomPreview.kind,
      singleDropContext: fittingRoomPreview,
    });
  } else if (fittingRoomPreview.type === "set" && fittingRoomPreview.singleDropContext) {
    openFittingRoom(fittingRoomPreview.singleDropContext);
  }
});
document.getElementById("btn-apply-fitting")?.addEventListener("click", async (ev) => {
  if (!fittingRoomPreview) return;
  const applyBtn = ev.currentTarget;
  if (applyBtn && applyBtn.disabled) return;
  const prevText = applyBtn ? applyBtn.textContent : "";
  if (applyBtn) {
    applyBtn.disabled = true;
    applyBtn.textContent = "Применяем...";
  }
  try {
    let opSuccess = true;
    if (fittingRoomPreview.type === "item") {
      const itm = fittingRoomPreview.item;
      const kind = fittingRoomPreview.kind === "tattoos" ? "tattoo" : "clothing";
      if (itm.owned) {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({
            kind,
            action: "equip",
            id: itm.id,
            zone: itm.zone,
            imageUrl: itm.rawImageUrl || itm.imageUrl,
          }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(res?.message || (opSuccess ? "Предмет успешно надет!" : "Не удалось надеть предмет"), opSuccess ? "success" : "error");
      } else {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind, id: itm.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(opSuccess ? "Предмет успешно куплен!" : (res?.message || "Ошибка покупки"), opSuccess ? "success" : "error");
      }
    } else if (fittingRoomPreview.type === "set") {
      const s = fittingRoomPreview.set;
      const isTattoos = fittingRoomPreview.kind === "tattoos";
      const kind = isTattoos ? "tattoo_set" : "clothing_set";
      const idKey = isTattoos ? "tattooId" : "clothingId";
      const zonesMap = {};
      (s.parts || []).filter(p => p.owned).forEach(p => {
        zonesMap[String(p.zone)] = {
          [idKey]: p.id,
          imageUrl: p.rawImageUrl || p.imageUrl,
        };
      });
      if (Object.keys(zonesMap).length === 0) {
        showToast("В сете нет собранных частей для надевания", "error");
        return;
      }
      const res = await apiFetch("/actions/wardrobe/equip", {
        method: "POST",
        body: JSON.stringify({ kind, setName: s.setName, zonesMap }),
      });
      opSuccess = Boolean(res && res.ok !== false && res.success !== false);
      showToast(
        res?.message || (opSuccess ? `Сет «${s.setName}» надет!` : `Не удалось надеть сет «${s.setName}»`),
        opSuccess ? "success" : "error"
      );
    } else if (fittingRoomPreview.type === "camera") {
      const cam = fittingRoomPreview.camera;
      if (cam.owned) {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(res?.message || (opSuccess ? `Хата «${cam.name}» выбрана!` : "Не удалось выбрать хату"), opSuccess ? "success" : "error");
      } else {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(opSuccess ? `Хата «${cam.name}» куплена!` : (res?.message || "Ошибка покупки хаты"), opSuccess ? "success" : "error");
      }
    }
    await loadWardrobe();
    loadProfile();
    if (opSuccess) {
      closeFittingRoom();
    } else {
      drawFittingRoomStage(fittingRoomRenderToken);
    }
  } catch (e) {
    showToast(`Ошибка: ${e.message}`, "error");
  } finally {
    if (applyBtn) {
      applyBtn.disabled = false;
      applyBtn.textContent = prevText;
    }
  }
});

// Open Baul button
document.getElementById("btn-open-baul")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  if (btn && btn.disabled) return;
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch("/actions/bauls/buy", {
      method: "POST",
      body: JSON.stringify({ baulId: 1 }),
    });
    if (res.success) {
      showToast("Баул успешно открыт!", "success");
      loadBauls();
      loadProfile();
    } else if (res.error || res.stopped_reason) {
      showToast(`Ошибка открытия баула: ${res.error || res.stopped_reason}`, "warning");
    }
  } catch (err) {
    showToast(`Ошибка открытия баула: ${err.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

// Refresh buttons
document.getElementById("btn-refresh-talents")?.addEventListener("click", () => {
  loadTalents();
  showToast("Таланты обновляются...", "info");
});
document.getElementById("btn-refresh-collections")?.addEventListener("click", () => {
  loadCollections();
  showToast("Коллекции обновляются...", "info");
});
document.getElementById("btn-refresh-bauls")?.addEventListener("click", () => {
  loadBauls();
  showToast("Баулы обновляются...", "info");
});


const state = {
  tab: "alerts",
  categoryGroup: "",
  browserSound: true,
  stores: [],
  storesSig: "",
  runtime: {},
  fx: { active_rate: 1665, active_source: "bolsa", mep: 1665, blue: 1680, oficial: 1655 },
  settings: {},
  settingsLoaded: false,
  explorerTimer: null,
  explorerOffset: 0,
  explorerLimit: 120,
  explorerTotal: 0,
  modalReqId: 0,
  sseRetryMs: 2000,
  sseReloadTimer: null,
  controllers: {},
};

let _sharedAudioCtx = null;
const SECRET_KEYS = [
  "telegram_bot_token",
  "discord_webhook_url",
  "mp_access_token",
  "ml_client_secret",
  "ml_access_token",
  "ml_refresh_token",
];

function getCsrfToken() {
  const m = document.cookie.match(/(?:^|;\s*)monitor_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

const ALERT_LABELS = {
  spec_outlier: "Error fuera de escala",
  digit_error: "Posible falta de ceros",
  price_error: "Posible error de precio",
  market_outlier: "Anomalía de mercado",
  csi_deal: "Cuotas sin interés ganadoras",
  historical_drop: "Caída histórica fuerte",
  watchlist_hit: "Objetivo alcanzado",
  list_discount: "Descuento extremo vs. lista",
};

const WATCH_PRESETS = {
  ps5: {
    name: "Consolas PS5 / Switch",
    keyword: "consola playstation 5, ps5 slim, nintendo switch oled",
    exclude: "juego, game, control, joystick, dualsense, funda, cover, cubierta, soporte, base, cargador, cable, auricular, estuche",
    max_price: "",
    max_price_usd: 550,
  },
  gpu: {
    name: "Placas RTX / RX",
    keyword: "rtx 4060, rtx 4070, rtx 5060, rtx 5070, rx 7700, rx 7800, rx 9070",
    exclude: "notebook, pc armada, soporte, riser, cable, waterblock",
    max_price: "",
    max_price_usd: 480,
  },
  tv: {
    name: "Smart TV 55+ OLED o QLED",
    keyword: "tv 55 oled, tv 55 qled, tv 65 oled, tv 65 qled, smart tv 55, smart tv 65",
    exclude: "soporte, control, remoto, cable, tira led",
    max_price: "",
    max_price_usd: 420,
  },
  notebook: {
    name: "Notebooks en oferta fuerte",
    keyword: "notebook ryzen, notebook core i5, notebook core i7, macbook air",
    exclude: "funda, mochila, maletin, base, cooler, soporte, cargador, bateria, caddy, cobertor, hardshell, armado",
    max_price: "",
    max_price_usd: 380,
  },
  phone: {
    name: "Samsung Galaxy S / iPhone",
    keyword: "galaxy s25, galaxy s26, iphone 15, iphone 16, iphone 17, motorola edge",
    exclude: "funda, vidrio, templado, film, cargador, cable, auricular, soporte, protector, silicone, silicona, case",
    max_price: "",
    max_price_usd: 480,
  },
  monitor: {
    name: "Monitores Gamer 144Hz+",
    keyword: "monitor 144hz, monitor 165hz, monitor 180hz, monitor 240hz, monitor oled",
    exclude: "soporte, brazo, cable, adaptador, limpiador",
    max_price: "",
    max_price_usd: 180,
  },
  synth: {
    name: "Sintetizadores y Modular",
    keyword: "sintetizador, minilogue, monologue, microfreak, minifreak, minibrute, behringer td-3, behringer crave, behringer neutron, behringer pro-800, behringer deepmind, moog, sequential, prophet, hydrasynth, eurorack",
    exclude: "funda, estuche, cable, soporte, atril, software, licencia, vsti, manual",
    max_price: "",
    max_price_usd: 450,
  },
  drums: {
    name: "Máquinas de Ritmo y Samplers",
    keyword: "caja de ritmo, maquina de ritmo, drum machine, groovebox, sampler, tr-8s, tr-6s, sp-404, volca drum, volca beats, volca sample, digitakt, syntakt, drumbrute, rd-8, rd-9, mpc one, mpc live, circuit rhythm, electribe",
    exclude: "funda, estuche, cable, soporte, parche, palillo, baqueta, bombo",
    max_price: "",
    max_price_usd: 420,
  },
  midi: {
    name: "Controladores MIDI, DJ y Estudio",
    keyword: "controlador midi, keystep, beatstep, minilab, keylab, launchpad, launchkey, mpk mini, ableton push, scarlett, volt, audient, ddj-flx, monitor de estudio",
    exclude: "cable, funda, estuche, soporte, atril, software, licencia",
    max_price: "",
    max_price_usd: 220,
  },
  pedal: {
    name: "Pedales de Guitarra y Multiefectos",
    keyword: "strymon, boss dd, boss rv, boss rc, boss ds-1, boss bd-2, boss ce-2, big muff, carbon copy, hx stomp, helix, pod go, valeton gp-200, nux mg-30, walrus, eventide, ehx, mxr, cry baby, tubescreamer, looper, reverb, delay, overdrive, fuzz",
    exclude: "bombo, sustain, hi-hat, hi hat, cable, fuente, funda, estuche, atril, soporte",
    max_price: "",
    max_price_usd: 180,
  },
};

function fmtARS(val) {
  if (val === null || val === undefined || isNaN(val)) return "-";
  return "$" + Math.round(Number(val)).toLocaleString("es-AR");
}

function fmtUSD(val) {
  const rate = Number(state.fx?.active_rate || 0);
  if (!rate || !val || isNaN(val)) return "";
  return "US$ " + Math.round(Number(val) / rate).toLocaleString("es-AR");
}

function fmtCSI(maxCsi, csiVal, effPrice = 0, fullPrice = 0) {
  const n = Number(maxCsi || 0);
  const v = Number(csiVal || 0);
  if (n < 2 || v <= 0) return "";
  const base = `${n} cuotas sin interés de ${fmtARS(v)}`;
  if (effPrice > 0 && fullPrice > 0 && effPrice < fullPrice * 0.96) {
    return `${base} (equiv. contado ${fmtARS(effPrice)})`;
  }
  return base;
}

function fmtRelative(iso) {
  if (!iso) return "Sin datos";
  const dt = new Date(iso);
  if (isNaN(dt.getTime())) return esc(iso);
  const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
  if (diffSec < 60) return "hace segundos";
  const min = Math.floor(diffSec / 60);
  if (min < 60) return `hace ${min} min`;
  const hrs = Math.floor(min / 60);
  if (hrs < 24) return `hace ${hrs} h`;
  return dt.toLocaleString("es-AR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeUrl(raw, { blockLocalhost = false } = {}) {
  const s = String(raw || "").trim();
  if (!s) return "";
  try {
    const u = new URL(s, window.location.origin);
    if (u.protocol !== "http:" && u.protocol !== "https:") return "";
    if (blockLocalhost) {
      const h = (u.hostname || "").toLowerCase();
      if (h === "127.0.0.1" || h === "localhost" || h === "::1" || h.endsWith(".local")) return "";
    }
    return u.href;
  } catch (_) {
    return "";
  }
}

function mlSearchUrl(title) {
  const clean = String(title || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-zA-Z0-9\s]/g, " ")
    .trim()
    .split(/\s+/)
    .slice(0, 7)
    .join("-");
  return `https://listado.mercadolibre.com.ar/${encodeURIComponent(clean)}`;
}

function playBrowserChime(urgent) {
  if (!state.browserSound) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    if (!_sharedAudioCtx || _sharedAudioCtx.state === "closed") {
      _sharedAudioCtx = new AC();
    }
    if (_sharedAudioCtx.state === "suspended") {
      _sharedAudioCtx.resume().catch(() => {});
    }
    const ctx = _sharedAudioCtx;
    const notes = urgent ? [880, 1174, 1568] : [740, 987];
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.08, ctx.currentTime + i * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + i * 0.11 + 0.18);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + i * 0.11);
      osc.stop(ctx.currentTime + i * 0.11 + 0.19);
    });
  } catch (_) {}
}

function showCornerToast(title, body, url, critical = false) {
  const stack = document.getElementById("toastStack");
  if (!stack) return;
  while (stack.children.length >= 5) {
    stack.lastElementChild.remove();
  }
  const safe = safeUrl(url);
  const el = document.createElement("div");
  el.className = "toast-item" + (critical ? " critical" : "");
  el.innerHTML = `
    <div class="toast-title">${esc(title)}</div>
    <div class="toast-body">${esc(body)}${safe ? ` <a href="${esc(safe)}" target="_blank" rel="noopener">Abrir</a>` : ""}</div>
  `;
  stack.prepend(el);
  setTimeout(() => el.remove(), 9000);
}

function nextAbortSignal(key) {
  if (state.controllers[key]) {
    state.controllers[key].abort();
  }
  const ctrl = new AbortController();
  state.controllers[key] = ctrl;
  return ctrl.signal;
}

async function api(path, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (method !== "GET" && method !== "HEAD") {
    const tok = getCsrfToken();
    if (tok) headers["X-Monitor-Token"] = tok;
  }
  const res = await fetch(path, { ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Error HTTP ${res.status}`);
  }
  return data;
}

// ---------- Tabs ----------
function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${tab}`));
  if (tab === "alerts") loadAlerts();
  if (tab === "opportunities") loadOpportunities();
  if (tab === "changes") loadChanges();
  if (tab === "explorer") loadExplorer();
  if (tab === "watchlist") loadWatchRules();
  if (tab === "telegram") loadTelegramPanel();
  if (tab === "settings") {
    loadStatus();
    loadSettings();
    loadSniperRadar();
    loadIgnoredProducts();
  }
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Global keyboard shortcuts
document.addEventListener("keydown", (e) => {
  const tag = (e.target.tagName || "").toLowerCase();
  const inField = tag === "input" || tag === "textarea" || tag === "select";
  if (e.key === "Escape") {
    document.getElementById("historyModal").hidden = true;
    return;
  }
  if (inField) return;
  if (e.key === "/") {
    e.preventDefault();
    switchTab("explorer");
    document.getElementById("expSearch").focus();
  } else if (e.key === "r" || e.key === "R") {
    e.preventDefault();
    api("/api/scan/now", { method: "POST", body: JSON.stringify({}) });
  }
});

// ---------- Status & Stores ----------
function renderRuntime(rt) {
  state.runtime = rt || {};
  const dot = document.getElementById("statusDot");
  const txt = document.getElementById("statusText");
  const rail = document.getElementById("progressRail");
  const bar = document.getElementById("progressBar");
  const btnPause = document.getElementById("btnPauseResume");

  dot.className = "status-dot";
  if (rt.scanning) {
    dot.classList.add("scanning");
    const done = rt.cycle_progress?.done ?? 0;
    const total = Math.max(1, rt.cycle_progress?.total ?? 1);
    const pct = Math.round((done / total) * 100);
    txt.textContent = rt.current_store
      ? `${rt.current_store} (${done} de ${total})`
      : `Escaneando tiendas (${done} de ${total})`;
    rail.hidden = false;
    bar.style.width = `${Math.max(8, pct)}%`;
  } else if (rt.paused) {
    dot.classList.add("paused");
    txt.textContent = "Monitor en pausa";
    rail.hidden = true;
  } else {
    const turboTag = rt.turbo_active ? " en Modo Turbo (30 s)" : "";
    txt.textContent = rt.next_cycle_at
      ? `Activo${turboTag}, próximo ciclo a las ${new Date(rt.next_cycle_at).toLocaleTimeString("es-AR", { hour: "2-digit", minute: "2-digit" })}`
      : `Activo${turboTag}`;
    rail.hidden = true;
  }
  btnPause.textContent = rt.paused ? "Reanudar" : "Pausar";
  if (rt.hunting_profile) {
    const ps = document.getElementById("profileSelect");
    if (ps) ps.value = rt.hunting_profile;
  }
  if (rt.shield) {
    const sh = document.getElementById("shieldReadout");
    if (sh) {
      sh.textContent = `Escudo CP: ${rt.shield.ghosts_blocked || 0} fantasmas y ${rt.shield.stale_prices_blocked || 0} cachés viejas bloqueadas`;
    }
  }
  if (rt.opportunities_count !== undefined) {
    const totalOpps = Number(rt.opportunities_count || 0) + Number(rt.csi_deals_count || 0);
    document.getElementById("statOpps").textContent = totalOpps.toLocaleString("es-AR");
    document.getElementById("tabOppsCount").textContent = totalOpps.toLocaleString("es-AR");
  }
}

function populateStoreDropdowns(stores) {
  const sig = stores.map((s) => `${s.id}:${s.name}`).join("|");
  if (sig === state.storesSig) return;
  state.storesSig = sig;
  const targets = ["alertStoreFilter", "oppStore", "chgStore", "expStore", "ruleStore"];
  targets.forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    const firstText = sel.options[0]?.textContent || "Todas las tiendas";
    sel.innerHTML = `<option value="">${esc(firstText)}</option>` +
      stores.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("");
    sel.value = prev;
  });
}

function renderStoresTable(stores) {
  const tbody = document.getElementById("storesTableBody");
  if (!tbody) return;
  if (state.tab !== "settings" && tbody.children.length > 0) return;
  const activeEl = document.activeElement;
  if (activeEl && tbody.contains(activeEl) && activeEl.classList.contains("store-toggle")) return;
  tbody.innerHTML = stores
    .map((s) => {
      const last = s.last_scan;
      let statusHtml = `<span class="muted">Sin escanear</span>`;
      let latencyText = "-";
      if (last) {
        if (last.duration_ms) {
          latencyText = last.duration_ms >= 1000 ? `${(last.duration_ms / 1000).toFixed(1)} s` : `${last.duration_ms} ms`;
        }
        if (last.status === "ok") {
          statusHtml = `${fmtRelative(last.finished_at || last.started_at)}, ${last.products_seen} vistos`;
        } else if (last.status === "running") {
          statusHtml = `<span class="text-amber">Escaneando</span>`;
        } else {
          statusHtml = `<span class="text-red" title="${esc(last.error_message)}">Error: ${esc((last.error_message || "").slice(0, 65))}</span>`;
        }
      } else if (s.requires_auth) {
        statusHtml = `<span class="muted">Requiere token OAuth abajo</span>`;
      }

      const tierLabel = s.fulfillment_tier === "alta"
        ? `<span class="text-green">Alto</span>`
        : s.fulfillment_tier === "baja"
          ? `<span class="text-amber">Bajo</span>`
          : `<span class="muted">Medio</span>`;

      return `
        <tr>
          <td>
            <input type="checkbox" class="store-toggle" data-store="${esc(s.id)}" ${s.enabled ? "checked" : ""}>
          </td>
          <td><strong>${esc(s.name)}</strong></td>
          <td>${tierLabel}</td>
          <td class="muted">${esc(s.adapter.toUpperCase())}</td>
          <td class="num">${Number(s.products_count).toLocaleString("es-AR")}</td>
          <td class="num muted">${esc(latencyText)}</td>
          <td>${statusHtml}</td>
          <td class="actions-col">
            <button class="btn btn-sm" data-scan-store="${esc(s.id)}">Escanear</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".store-toggle").forEach((chk) => {
    chk.addEventListener("change", async () => {
      const sid = chk.dataset.store;
      const desired = chk.checked;
      try {
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({ enabled_stores: { [sid]: desired } }),
        });
        loadStatus();
      } catch (err) {
        chk.checked = !desired;
        showCornerToast("No se pudo actualizar tienda", err.message, "", true);
      }
    });
  });

  tbody.querySelectorAll("[data-scan-store]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.scanStore;
      try {
        const res = await api("/api/scan/now", {
          method: "POST",
          body: JSON.stringify({ store_id: sid }),
        });
        if (res.status === "already_running") {
          showCornerToast("Escaneo ocupado", "Ya hay un escaneo en curso. Intentá en unos segundos.");
        } else if (res.status === "paused") {
          showCornerToast("Monitor en pausa", "Reanudá el monitor para escanear.");
        } else {
          showCornerToast("Escaneo iniciado", `Consultando ${sid}...`);
        }
      } catch (err) {
        showCornerToast("No se pudo escanear", err.message, "", true);
      }
    });
  });
}

async function loadStatus() {
  const data = await api("/api/status");
  state.stores = data.stores || [];
  if (data.fx) {
    state.fx = data.fx;
    const srcLabel = data.fx.active_source === "blue" ? "Blue" : data.fx.active_source === "oficial" ? "Oficial" : "MEP";
    document.getElementById("fxReadout").textContent = `Dólar ${srcLabel} ${fmtARS(data.fx.active_rate)}`;
  }
  renderRuntime(data.runtime);

  document.getElementById("statProducts").textContent = Number(data.stats.total_products).toLocaleString("es-AR");
  document.getElementById("statInStock").textContent = Number(data.stats.in_stock_products).toLocaleString("es-AR");
  document.getElementById("statAlerts").textContent = Number(data.stats.unacked_alerts).toLocaleString("es-AR");
  document.getElementById("tabAlertsCount").textContent = Number(data.stats.unacked_alerts).toLocaleString("es-AR");
  document.getElementById("tabChangesCount").textContent = Number(data.stats.recent_drops || 0).toLocaleString("es-AR");
  document.getElementById("statStores").textContent = String(data.stats.enabled_stores);
  document.getElementById("statLastCycle").textContent = data.runtime.last_cycle_at
    ? fmtRelative(data.runtime.last_cycle_at)
    : "Primer ciclo";

  populateStoreDropdowns(state.stores);
  renderStoresTable(state.stores);
}

// ---------- Alerts ----------
async function loadAlerts() {
  const signal = nextAbortSignal("alerts");
  const type = document.getElementById("alertTypeFilter").value;
  const store = document.getElementById("alertStoreFilter").value;
  const sort = document.getElementById("alertSortFilter").value;
  const unacked = document.getElementById("alertOnlyUnacked").checked;
  const qs = new URLSearchParams({
    alert_type: type,
    store_id: store,
    sort_by: sort,
    only_unacked: String(unacked),
    limit: "120",
  });
  let data;
  try {
    data = await api(`/api/alerts?${qs}`, { signal });
  } catch (err) {
    if (err.name === "AbortError") return;
    showCornerToast("Error al cargar alertas", err.message, "", true);
    return;
  }
  const box = document.getElementById("alertsList");

  if (!data.items.length) {
    box.innerHTML = `<div class="empty-state">Sin errores brutos en este momento. El monitor está cazando desplomes reales de 55%+ o precios muy por debajo del resto de las tiendas en electrónica de $200.000+ (con envío verificado a tu Código Postal). Apenas aparezca un precio bug real, salta acá y te avisa al instante.</div>`;
    return;
  }

  box.innerHTML = data.items
    .map((a) => {
      const kickerClass = a.severity === "critical" ? "kicker-critical" : a.severity === "high" ? "kicker-high" : "kicker-medium";
      const label = ALERT_LABELS[a.alert_type] || "Alerta de precio";
      const scoreText = a.score ? `, puntaje ${a.score}` : "";
      const diagPart = a.error_tag ? `, ${a.error_tag}` : "";
      const marginPart = a.margin_ars > 0 ? `Ahorro estimado ${fmtARS(a.margin_ars)} (${fmtUSD(a.margin_ars)})` : "";
      const liqPart = a.liquidity ? `liquidez ${a.liquidity}` : "";
      const tierPart = a.fulfillment_tier === "alta"
        ? "cumplimiento alto"
        : a.fulfillment_tier === "baja"
          ? "riesgo de cancelación alto"
          : a.fulfillment_tier === "media"
            ? "cumplimiento medio"
            : "";
      const quantLine = [marginPart, liqPart, tierPart].filter(Boolean).join(", ");
      const sellerPart = a.seller_name && a.seller_name.toLowerCase() !== a.store_name.toLowerCase()
        ? `, vendido por ${a.seller_name}`
        : "";
      const csiText = fmtCSI(a.max_csi, a.csi_value);
      const imgSrc = safeUrl(a.image_url, { blockLocalhost: true });
      const imgHtml = imgSrc
        ? `<img class="thumb" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
        : `<div class="thumb-placeholder"></div>`;
      const prodUrl = safeUrl(a.url) || "#";
      const cartUrl = safeUrl(a.cart_url);
      const cartBtn = cartUrl
        ? `<a class="btn btn-sm" href="${esc(cartUrl)}" target="_blank" rel="noopener">Al carrito</a>`
        : "";
      return `
        <article class="alert-row ${a.acknowledged ? "acked" : ""}">
          ${imgHtml}
          <div class="alert-body">
            <span class="alert-kicker ${kickerClass}">${esc(label)}${esc(diagPart)}${esc(scoreText)}</span>
            <a class="alert-title" title="${esc(a.title)}" href="${esc(prodUrl)}" target="_blank" rel="noopener">${esc(a.title)}</a>
            <div class="alert-meta">En ${esc(a.store_name)}${esc(sellerPart)}, ${fmtRelative(a.created_at)}</div>
            ${quantLine ? `<div class="alert-meta text-green">${esc(quantLine)}</div>` : ""}
            ${csiText ? `<span class="csi-text">${esc(csiText)}</span>` : ""}
            <div class="alert-meta">${esc(a.reason)}</div>
          </div>
          <div class="alert-right">
            <div class="price-block">
              <div class="price-now">${fmtARS(a.price)}</div>
              <span class="price-usd">${fmtUSD(a.price)}</span>
              <div class="price-ref">${fmtARS(a.reference_price)}</div>
              <div class="drop-value">-${Number(a.drop_pct).toFixed(1)}%</div>
            </div>
            <div class="row-actions">
              <a class="btn btn-primary btn-sm" href="${esc(prodUrl)}" target="_blank" rel="noopener">Abrir</a>
              ${cartBtn}
              <button class="btn btn-sm" data-compare="${esc(a.product_key)}">Comparar</button>
              <button class="btn btn-sm" data-broadcast-vip="${a.id}">Difundir a VIP</button>
              <button class="btn btn-sm btn-danger" data-ignore-key="${esc(a.product_key)}" data-ignore-title="${esc(a.title)}" data-ignore-store="${esc(a.store_name)}">Ignorar</button>
              ${a.acknowledged ? "" : `<button class="btn btn-sm" data-ack="${a.id}">Vista</button>`}
            </div>
          </div>
        </article>
      `;
    })
    .join("");

  box.querySelectorAll("[data-ack]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/alerts/${btn.dataset.ack}/ack`, { method: "POST" });
      loadAlerts();
      loadStatus();
    });
  });

  box.querySelectorAll("[data-compare]").forEach((btn) => {
    btn.addEventListener("click", () => openProductModal(btn.dataset.compare));
  });

  box.querySelectorAll("[data-broadcast-vip]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const res = await api(`/api/telegram/broadcast/${btn.dataset.broadcastVip}`, {
          method: "POST",
          body: JSON.stringify({ channel_kind: "vip" }),
        });
        if (res.enqueued?.vip) {
          showCornerToast("Encolada en VIP", "Se publicará en el canal VIP en segundos.");
        } else {
          showCornerToast("Sin encolar", "Revisá que el canal VIP esté activo y la alerta no haya sido enviada ya.");
        }
      } catch (err) {
        showCornerToast("Error al difundir", err.message, "", true);
      } finally {
        btn.disabled = false;
      }
    });
  });

  bindIgnoreButtons(box, () => {
    loadAlerts();
    loadStatus();
  });
}

async function ignoreProductSku(productKey, title = "", storeName = "", onDone = null) {
  await api("/api/ignored", {
    method: "POST",
    body: JSON.stringify({
      product_key: productKey,
      title,
      store_name: storeName,
      reason: "Ignorado manualmente",
    }),
  });
  showCornerToast("Producto ignorado", "No volverá a alertar ni aparecer en Oportunidades.");
  if (onDone) onDone();
}

function bindIgnoreButtons(root, onDone) {
  root.querySelectorAll("[data-ignore-key]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await ignoreProductSku(
          btn.dataset.ignoreKey,
          btn.dataset.ignoreTitle || "",
          btn.dataset.ignoreStore || "",
          onDone
        );
      } catch (err) {
        showCornerToast("No se pudo ignorar", err.message, "", true);
      }
    });
  });
}

// ---------- Opportunities Radar ----------
async function loadOpportunities() {
  const signal = nextAbortSignal("opportunities");
  const qs = new URLSearchParams({
    min_savings: document.getElementById("oppMinSavings").value,
    min_csi: document.getElementById("oppMinCsi").value,
    store_id: document.getElementById("oppStore").value,
    category_class: document.getElementById("oppCategory").value,
    sort_by: document.getElementById("oppSort").value,
    limit: "60",
  });
  let data;
  try {
    data = await api(`/api/opportunities?${qs}`, { signal });
  } catch (err) {
    if (err.name === "AbortError") return;
    showCornerToast("Error al cargar oportunidades", err.message, "", true);
    return;
  }
  const deals = data.market_deals || [];
  const csiDeals = data.csi_deals || [];
  const atls = data.all_time_lows || [];

  const dealsBody = document.getElementById("oppDealsBody");
  if (!deals.length) {
    dealsBody.innerHTML = `<tr><td colspan="6" class="empty-state">No hay oportunidades debajo del consenso con este filtro por ahora. Probá bajando el mínimo de ahorro o cuotas.</td></tr>`;
  } else {
    dealsBody.innerHTML = deals
      .map((d) => {
        const imgSrc = safeUrl(d.image_url, { blockLocalhost: true });
        const img = imgSrc ? `<img class="thumb-sm" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
        const csi = fmtCSI(d.max_csi, d.csi_value, d.effective_price, d.current_price);
        const sellerBase = d.seller_name && d.seller_name.toLowerCase() !== d.store_name.toLowerCase()
          ? `${d.store_name}, ${d.seller_name}`
          : d.store_name;
        const tierNote = d.fulfillment_tier === "alta" ? " (cumpl. alto)" : d.fulfillment_tier === "baja" ? " (riesgo cancel.)" : "";
        const seller = `${sellerBase}${tierNote}`;
        const dUrl = safeUrl(d.url) || "#";
        const cUrl = safeUrl(d.cart_url);
        const cartBtn = cUrl
          ? `<a class="btn btn-sm" href="${esc(cUrl)}" target="_blank" rel="noopener">Al carrito</a>`
          : "";
        const peerNote = d.match_kind === "ean"
          ? `Cruce exacto por EAN contra ${d.peer_count} tienda${d.peer_count === 1 ? "" : "s"}`
          : `Comparado contra ${d.peer_count} tiendas`;
        return `
          <tr>
            <td>
              <div class="prod-cell">
                ${img}
                <div>
                  <a class="prod-title" href="${esc(dUrl)}" target="_blank" rel="noopener">${esc(d.title)}</a>
                  <span class="prod-sub">${esc(peerNote)}</span>
                </div>
              </div>
            </td>
            <td>
              <span class="muted">${esc(seller)}</span>
              ${csi ? `<span class="csi-text">${esc(csi)}</span>` : ""}
            </td>
            <td class="num">
              <strong>${fmtARS(d.current_price)}</strong>
              <span class="price-usd">${fmtUSD(d.current_price)}</span>
            </td>
            <td class="num muted">${fmtARS(d.market_median)}</td>
            <td class="num">
              <span class="text-green">-${Number(d.savings_pct).toFixed(1)}%</span>
              <span class="price-usd">ahorro ${fmtARS(d.savings_ars)}</span>
            </td>
            <td class="actions-col">
              <button class="btn btn-sm" data-compare="${esc(d.product_key)}">Comparar</button>
              ${cartBtn}
              <a class="btn btn-primary btn-sm" href="${esc(dUrl)}" target="_blank" rel="noopener">Abrir</a>
              <button class="btn btn-sm btn-danger" data-ignore-key="${esc(d.product_key)}" data-ignore-title="${esc(d.title)}" data-ignore-store="${esc(d.store_name)}">Ignorar</button>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  const csiBody = document.getElementById("oppCsiBody");
  if (csiBody) {
    if (!csiDeals.length) {
      csiBody.innerHTML = `<tr><td colspan="7" class="empty-state">Todavía no hay compras ganadoras por cuotas sin interés con este filtro.</td></tr>`;
    } else {
      csiBody.innerHTML = csiDeals
        .map((d) => {
          const imgSrc = safeUrl(d.image_url, { blockLocalhost: true });
          const img = imgSrc ? `<img class="thumb-sm" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
          const csi = `${d.max_csi} CSI de ${fmtARS(d.csi_value)}`;
          const dUrl = safeUrl(d.url) || "#";
          const cUrl = safeUrl(d.cart_url);
          const cartBtn = cUrl
            ? `<a class="btn btn-sm" href="${esc(cUrl)}" target="_blank" rel="noopener">Al carrito</a>`
            : "";
          const peerNote = d.match_kind === "ean"
            ? `EAN exacto vs. ${d.peer_count} tienda${d.peer_count === 1 ? "" : "s"}`
            : `Vs. ${d.peer_count} tiendas`;
          return `
            <tr>
              <td>
                <div class="prod-cell">
                  ${img}
                  <div>
                    <a class="prod-title" href="${esc(dUrl)}" target="_blank" rel="noopener">${esc(d.title)}</a>
                    <span class="prod-sub">${esc(peerNote)}</span>
                  </div>
                </div>
              </td>
              <td>
                <span class="muted">${esc(d.store_name)}</span>
                <span class="csi-text">${esc(csi)}</span>
              </td>
              <td class="num muted">${fmtARS(d.current_price)}</td>
              <td class="num">
                <strong>${fmtARS(d.effective_price)}</strong>
                <span class="price-usd">${fmtUSD(d.effective_price)}</span>
              </td>
              <td class="num muted">${fmtARS(d.market_median)}</td>
              <td class="num">
                <span class="text-green">-${Number(d.effective_savings_pct).toFixed(1)}%</span>
                <span class="price-usd">ahorro ${fmtARS(d.effective_savings_ars)}</span>
              </td>
              <td class="actions-col">
                <button class="btn btn-sm" data-compare="${esc(d.product_key)}">Comparar</button>
                ${cartBtn}
                <a class="btn btn-primary btn-sm" href="${esc(dUrl)}" target="_blank" rel="noopener">Abrir</a>
                <button class="btn btn-sm btn-danger" data-ignore-key="${esc(d.product_key)}" data-ignore-title="${esc(d.title)}" data-ignore-store="${esc(d.store_name)}">Ignorar</button>
              </td>
            </tr>
          `;
        })
        .join("");
    }
  }

  const atlBody = document.getElementById("oppAtlBody");
  if (!atls.length) {
    atlBody.innerHTML = `<tr><td colspan="6" class="empty-state">Los mínimos históricos se van completando a medida que el monitor acumula 3 o más ciclos de historial sobre cada producto.</td></tr>`;
  } else {
    atlBody.innerHTML = atls
      .map((p) => {
        const imgSrc = safeUrl(p.image_url, { blockLocalhost: true });
        const img = imgSrc ? `<img class="thumb-sm" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
        const csi = fmtCSI(p.max_csi, p.csi_value);
        const pUrl = safeUrl(p.url) || "#";
        return `
          <tr>
            <td>
              <div class="prod-cell">
                ${img}
                <div>
                  <a class="prod-title" href="${esc(pUrl)}" target="_blank" rel="noopener">${esc(p.title)}</a>
                  <span class="prod-sub">${p.observations} mediciones registradas</span>
                </div>
              </div>
            </td>
            <td>
              <span class="muted">${esc(p.store_name)}</span>
              ${csi ? `<span class="csi-text">${esc(csi)}</span>` : ""}
            </td>
            <td class="num">
              <strong>${fmtARS(p.current_price)}</strong>
              <span class="price-usd">${fmtUSD(p.current_price)}</span>
            </td>
            <td class="num muted">${fmtARS(p.median_price)}</td>
            <td class="num"><span class="text-green">-${Number(p.drop_from_median_pct).toFixed(1)}%</span></td>
            <td class="actions-col">
              <button class="btn btn-sm" data-compare="${esc(p.product_key)}">Comparar</button>
              <a class="btn btn-sm" href="${esc(pUrl)}" target="_blank" rel="noopener">Abrir</a>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  document.querySelectorAll("#panel-opportunities [data-compare]").forEach((btn) => {
    btn.addEventListener("click", () => openProductModal(btn.dataset.compare));
  });
  bindIgnoreButtons(document.getElementById("panel-opportunities"), () => {
    loadOpportunities();
    loadStatus();
  });
}

// ---------- Live Changes Radar ----------
async function loadChanges() {
  const signal = nextAbortSignal("changes");
  const qs = new URLSearchParams({
    direction: document.getElementById("chgDirection").value,
    min_pct: document.getElementById("chgMinPct").value,
    store_id: document.getElementById("chgStore").value,
    limit: "100",
  });
  let data;
  try {
    data = await api(`/api/changes?${qs}`, { signal });
  } catch (err) {
    if (err.name === "AbortError") return;
    showCornerToast("Error al cargar cambios", err.message, "", true);
    return;
  }
  const tbody = document.getElementById("changesBody");

  if (!data.items.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-state">Todavía no se registraron movimientos de precio con este filtro. En cuanto alguna tienda modifique un precio entre ciclos, aparecerá acá en vivo.</td></tr>`;
    return;
  }

  tbody.innerHTML = data.items
    .map((c) => {
      const isDrop = Number(c.change_pct) < 0;
      const pctCls = isDrop ? "text-green" : "text-red";
      const sign = isDrop ? "" : "+";
      const imgSrc = safeUrl(c.image_url, { blockLocalhost: true });
      const img = imgSrc ? `<img class="thumb-sm" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
      const cUrl = safeUrl(c.url) || "#";
      const seller = c.seller_name && c.seller_name.toLowerCase() !== c.store_name.toLowerCase()
        ? `${c.store_name}, ${c.seller_name}`
        : c.store_name;
      return `
        <tr>
          <td>
            <div class="prod-cell">
              ${img}
              <a class="prod-title" href="${esc(cUrl)}" target="_blank" rel="noopener">${esc(c.title)}</a>
            </div>
          </td>
          <td class="muted">${esc(seller)}, ${fmtRelative(c.recorded_at)}</td>
          <td class="num muted">${fmtARS(c.old_price)}</td>
          <td class="num"><strong>${fmtARS(c.new_price)}</strong><span class="price-usd">${fmtUSD(c.new_price)}</span></td>
          <td class="num"><span class="${pctCls}">${sign}${Number(c.change_pct).toFixed(1)}%</span></td>
          <td class="actions-col">
            <button class="btn btn-sm" data-compare="${esc(c.product_key)}">Comparar</button>
            <a class="btn btn-sm" href="${esc(cUrl)}" target="_blank" rel="noopener">Abrir</a>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("[data-compare]").forEach((btn) => {
    btn.addEventListener("click", () => openProductModal(btn.dataset.compare));
  });
}

// ---------- Explorer ----------
function buildExplorerQuery() {
  return new URLSearchParams({
    search: document.getElementById("expSearch").value.trim(),
    store_id: document.getElementById("expStore").value,
    category_group: state.categoryGroup,
    min_csi: document.getElementById("expMinCsi").value,
    min_discount: document.getElementById("expMinDiscount").value,
    sort_by: document.getElementById("expSort").value,
    only_in_stock: String(document.getElementById("expInStock").checked),
    official_only: String(document.getElementById("expOfficialOnly").checked),
    only_all_time_low: String(document.getElementById("expAtlOnly").checked),
    limit: String(state.explorerLimit),
    offset: String(state.explorerOffset),
  });
}

document.querySelectorAll("#categoryBar .cat-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.categoryGroup = btn.dataset.cat;
    state.explorerOffset = 0;
    document.querySelectorAll("#categoryBar .cat-btn").forEach((b) => b.classList.toggle("active", b === btn));
    loadExplorer();
  });
});

async function loadExplorer() {
  const signal = nextAbortSignal("explorer");
  const qs = buildExplorerQuery();
  let data;
  try {
    data = await api(`/api/products?${qs}`, { signal });
  } catch (err) {
    if (err.name === "AbortError") return;
    showCornerToast("Error al explorar productos", err.message, "", true);
    return;
  }
  state.explorerTotal = Number(data.total || 0);
  const start = state.explorerTotal === 0 ? 0 : state.explorerOffset + 1;
  const end = state.explorerOffset + data.items.length;
  document.getElementById("explorerMeta").textContent =
    `Mostrando ${start.toLocaleString("es-AR")}–${end.toLocaleString("es-AR")} de ${state.explorerTotal.toLocaleString("es-AR")} productos`;

  const pager = document.getElementById("explorerPager");
  if (pager) {
    const pages = Math.max(1, Math.ceil(state.explorerTotal / state.explorerLimit));
    const curPage = Math.floor(state.explorerOffset / state.explorerLimit) + 1;
    pager.hidden = pages <= 1;
    document.getElementById("expPageInfo").textContent = `Página ${curPage} de ${pages}`;
    document.getElementById("expPrevPage").disabled = state.explorerOffset <= 0;
    document.getElementById("expNextPage").disabled = end >= state.explorerTotal || state.explorerOffset + state.explorerLimit > 10000;
  }

  const tbody = document.getElementById("explorerBody");
  if (!data.items.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-state">No hay productos que coincidan con esos filtros.</td></tr>`;
    return;
  }

  tbody.innerHTML = data.items
    .map((p) => {
      const refPrice = p.drop_from_median_pct > 0 ? p.median_price : p.list_price;
      const pct = p.drop_from_median_pct > 0
        ? `<span class="text-green">-${Number(p.drop_from_median_pct).toFixed(1)}% hist.</span>`
        : p.list_discount_pct > 0
          ? `<span class="text-green">-${Number(p.list_discount_pct).toFixed(1)}% lista</span>`
          : `<span class="muted">Sin baja</span>`;
      const imgSrc = safeUrl(p.image_url, { blockLocalhost: true });
      const img = imgSrc
        ? `<img class="thumb-sm" src="${esc(imgSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
        : "";
      const pUrl = safeUrl(p.url) || "#";
      const sellerInfo = p.seller_name && p.seller_name.toLowerCase() !== p.store_name.toLowerCase()
        ? `${p.store_name}, ${p.seller_name}`
        : p.store_name;
      const csiText = fmtCSI(p.max_csi, p.csi_value, p.effective_price, p.current_price);
      const catText = [p.brand, p.category].filter(Boolean).join(", ");
      const atlTag = p.is_all_time_low ? `<span class="atl-note">Mínimo histórico</span>` : "";
      return `
        <tr>
          <td>
            <div class="prod-cell">
              ${img}
              <div>
                ${atlTag}
                <a class="prod-title" href="${esc(pUrl)}" target="_blank" rel="noopener">${esc(p.title)}</a>
                <span class="prod-sub">${esc(catText)}</span>
              </div>
            </div>
          </td>
          <td>
            <span class="muted">${esc(sellerInfo)}</span>
            ${csiText ? `<span class="csi-text">${esc(csiText)}</span>` : ""}
          </td>
          <td class="num">
            <strong>${fmtARS(p.current_price)}</strong>
            <span class="price-usd">${fmtUSD(p.current_price)}</span>
          </td>
          <td class="num muted">${refPrice ? fmtARS(refPrice) : "-"}</td>
          <td class="num">${pct}</td>
          <td class="actions-col">
            <button class="btn btn-sm" data-follow="${esc(p.product_key)}">Seguir</button>
            <button class="btn btn-sm" data-compare="${esc(p.product_key)}">Comparar</button>
            <a class="btn btn-sm" href="${esc(pUrl)}" target="_blank" rel="noopener">Ver</a>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("[data-compare]").forEach((btn) => {
    btn.addEventListener("click", () => openProductModal(btn.dataset.compare));
  });

  tbody.querySelectorAll("[data-follow]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api("/api/watch-rules/quick-follow", {
          method: "POST",
          body: JSON.stringify({ product_key: btn.dataset.follow, min_drop_pct: 15 }),
        });
        btn.textContent = "Siguiendo";
        btn.disabled = true;
        showCornerToast("Agregado a Seguimiento", `Te avisaremos si "${res.item.name}" baja 15% o más.`);
      } catch (err) {
        showCornerToast("No se pudo seguir", err.message, "", true);
      }
    });
  });
}

document.getElementById("btnExportCsv").addEventListener("click", () => {
  const qs = buildExplorerQuery();
  window.location.href = `/api/export/products.csv?${qs}`;
});

// ---------- Watch Rules & Backup ----------
async function loadWatchRules() {
  let data;
  try {
    data = await api("/api/watch-rules");
  } catch (err) {
    showCornerToast("Error al cargar reglas", err.message, "", true);
    return;
  }
  const list = document.getElementById("rulesList");
  if (!data.items.length) {
    list.innerHTML = `<div class="empty-state">Todavía no creaste reglas. Usá una plantilla rápida arriba, agregá palabras clave o pegá una URL exacta para que te avise al instante cuando baje.</div>`;
    return;
  }
  list.innerHTML = data.items
    .map((r) => {
      const targetPart = r.rule_type === "url"
        ? `URL directa (${r.target_url.slice(0, 60)})`
        : `Buscar "${r.keyword}"${r.exclude_keywords ? `, excluir "${r.exclude_keywords}"` : ""}`;
      const priceParts = [];
      if (r.max_price) priceParts.push(`máximo ${fmtARS(r.max_price)}`);
      if (r.max_price_usd) priceParts.push(`máximo US$ ${Number(r.max_price_usd).toLocaleString("es-AR")} (autoajustable)`);
      const pricePart = priceParts.length ? priceParts.join(" o ") : `caída mínima ${r.min_drop_pct}%`;
      const storePart = r.store_id ? `en ${r.store_id}` : "en todas las tiendas";
      return `
        <div class="rule-item">
          <div>
            <div class="rule-name">${esc(r.name)}</div>
            <div class="rule-desc">${esc(targetPart)}, ${esc(pricePart)}, ${esc(storePart)}</div>
          </div>
          <div class="row-actions">
            <label class="checkbox-label">
              <input type="checkbox" data-toggle-rule="${r.id}" ${r.enabled ? "checked" : ""}> Activa
            </label>
            <button class="btn btn-sm btn-danger" data-del-rule="${r.id}">Borrar</button>
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll("[data-toggle-rule]").forEach((chk) => {
    chk.addEventListener("change", async () => {
      const desired = chk.checked;
      chk.disabled = true;
      try {
        await api(`/api/watch-rules/${chk.dataset.toggleRule}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: desired }),
        });
        loadStatus();
      } catch (err) {
        chk.checked = !desired;
        showCornerToast("No se pudo actualizar la regla", err.message, "", true);
      } finally {
        chk.disabled = false;
      }
    });
  });

  list.querySelectorAll("[data-del-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api(`/api/watch-rules/${btn.dataset.delRule}`, { method: "DELETE" });
        loadWatchRules();
        loadStatus();
      } catch (err) {
        btn.disabled = false;
        showCornerToast("No se pudo borrar la regla", err.message, "", true);
      }
    });
  });
}

document.getElementById("btnExportRules").addEventListener("click", () => {
  window.location.href = "/api/backup/rules.json";
});

document.getElementById("btnImportRules").addEventListener("click", () => {
  document.getElementById("importRulesFile").click();
});

document.getElementById("importRulesFile").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    const res = await api("/api/backup/rules.json", { method: "POST", body: JSON.stringify(parsed) });
    loadWatchRules();
    showCornerToast("Reglas importadas", `Se sumaron ${res.imported} reglas nuevas (total ${res.total}).`);
  } catch (err) {
    showCornerToast("Error al importar", err.message, "", true);
  } finally {
    e.target.value = "";
  }
});

document.querySelectorAll("[data-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = WATCH_PRESETS[btn.dataset.preset];
    if (!preset) return;
    document.getElementById("ruleType").value = "keyword";
    document.getElementById("keywordFields").hidden = false;
    document.getElementById("urlFields").hidden = true;
    document.getElementById("ruleName").value = preset.name;
    document.getElementById("ruleKeyword").value = preset.keyword;
    document.getElementById("ruleExclude").value = preset.exclude;
    document.getElementById("ruleMaxPrice").value = preset.max_price ?? "";
    document.getElementById("ruleMaxPriceUsd").value = preset.max_price_usd ?? "";
    document.getElementById("ruleMaxPriceUsd").focus();
  });
});

document.getElementById("ruleType").addEventListener("change", (e) => {
  const isUrl = e.target.value === "url";
  document.getElementById("keywordFields").hidden = isUrl;
  document.getElementById("urlFields").hidden = !isUrl;
});

document.getElementById("btnProbeUrl").addEventListener("click", async () => {
  const url = document.getElementById("ruleUrl").value.trim();
  const resEl = document.getElementById("probeResult");
  if (!url) return;
  resEl.className = "probe-result";
  resEl.textContent = "Consultando URL...";
  try {
    const info = await api("/api/probe-url", { method: "POST", body: JSON.stringify({ url }) });
    resEl.textContent = `Encontrado en ${info.store_name}: ${info.title} (${fmtARS(info.price)}, ${fmtUSD(info.price)}, ${info.in_stock ? "con stock" : "sin stock"})`;
    const nameInput = document.getElementById("ruleName");
    if (!nameInput.value.trim()) nameInput.value = info.title.slice(0, 80);
  } catch (err) {
    resEl.className = "probe-result error";
    resEl.textContent = err.message;
  }
});

document.getElementById("ruleForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const maxVal = document.getElementById("ruleMaxPrice").value;
  const maxUsdVal = document.getElementById("ruleMaxPriceUsd").value;
  const payload = {
    name: document.getElementById("ruleName").value.trim(),
    rule_type: document.getElementById("ruleType").value,
    keyword: document.getElementById("ruleKeyword").value.trim(),
    exclude_keywords: document.getElementById("ruleExclude").value.trim(),
    target_url: document.getElementById("ruleUrl").value.trim(),
    store_id: document.getElementById("ruleStore").value,
    max_price: maxVal ? Number(maxVal) : null,
    max_price_usd: maxUsdVal ? Number(maxUsdVal) : null,
    min_drop_pct: Number(document.getElementById("ruleMinDrop").value || 25),
    enabled: true,
  };
  try {
    await api("/api/watch-rules", { method: "POST", body: JSON.stringify(payload) });
    e.target.reset();
    document.getElementById("probeResult").textContent = "";
    document.getElementById("keywordFields").hidden = false;
    document.getElementById("urlFields").hidden = true;
    loadWatchRules();
    loadStatus();
    showCornerToast("Regla guardada", "Se evaluará en el próximo escaneo.");
  } catch (err) {
    alert(err.message);
  }
});

async function loadSniperRadar() {
  const tbody = document.getElementById("sniperBenchmarksBody");
  if (!tbody) return;
  try {
    const data = await api("/api/sniper-radar");
    const list = data.benchmarks || [];
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-state">Calculando segmentos...</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map(
        (b) => `
          <tr>
            <td><strong>${esc(b.tier)}</strong></td>
            <td class="num muted">${Number(b.count).toLocaleString("es-AR")}</td>
            <td class="num">${fmtARS(b.p10_price)}<span class="price-usd">${fmtUSD(b.p10_price)}</span></td>
            <td class="num muted">${fmtARS(b.median_price)}</td>
            <td class="num"><span class="text-green">&lt;= ${fmtARS(b.tripwire_price)}</span><span class="price-usd">${fmtUSD(b.tripwire_price)}</span></td>
          </tr>
        `
      )
      .join("");
  } catch (_) {}
}

async function loadIgnoredProducts() {
  const tbody = document.getElementById("ignoredTableBody");
  if (!tbody) return;
  try {
    const data = await api("/api/ignored");
    const list = data.items || [];
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-state">No tenés productos ignorados todavía.</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map(
        (item) => `
          <tr>
            <td><strong>${esc(item.title || item.product_key)}</strong></td>
            <td class="muted">${esc(item.store_name || "-")}</td>
            <td class="muted">${esc(item.reason || "Falso positivo")}</td>
            <td class="muted">${fmtRelative(item.created_at)}</td>
            <td class="actions-col">
              <button type="button" class="btn btn-sm" data-unignore="${esc(item.product_key)}">Restaurar</button>
            </td>
          </tr>
        `
      )
      .join("");
    tbody.querySelectorAll("[data-unignore]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/ignored/${encodeURIComponent(btn.dataset.unignore)}`, { method: "DELETE" });
        loadIgnoredProducts();
        loadStatus();
        showCornerToast("Producto restaurado", "Volverá a evaluarse en el próximo escaneo.");
      });
    });
  } catch (_) {}
}

// ---------- Telegram VIP Monetization Panel ----------
function fmtRevenueSummary(rev) {
  const parts = [];
  const ars = Number(rev?.ARS || 0);
  const usd = Number(rev?.USD || 0);
  const xtr = Number(rev?.XTR || 0);
  if (ars > 0) parts.push(fmtARS(ars));
  if (usd > 0) parts.push(`US$ ${Math.round(usd).toLocaleString("es-AR")}`);
  if (xtr > 0) parts.push(`${Math.round(xtr)} Stars`);
  return parts.length ? parts.join(", ") : "$0";
}

function fmtShortDate(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("es-AR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

async function loadTelegramPanel() {
  let settingsRes, overview;
  try {
    [settingsRes, overview] = await Promise.all([
      api("/api/settings"),
      api("/api/telegram/overview"),
    ]);
  } catch (err) {
    showCornerToast("Error al cargar Telegram VIP", err.message, "", true);
    return;
  }

  const s = settingsRes.settings || {};
  document.getElementById("tgBizBrand").value = s.broadcast_brand_name || "Cazador de Precios AR";
  document.getElementById("tgBizRegion").value = s.broadcast_region || "AR";
  document.getElementById("tgBizCurrency").value = s.broadcast_currency || "ARS";
  document.getElementById("tgVipEnabled").checked = !!s.tg_vip_enabled;
  document.getElementById("tgVipChannelId").value = s.tg_vip_channel_id || "";
  document.getElementById("tgVipMinScore").value = s.tg_vip_min_score ?? 75;
  document.getElementById("tgFreeEnabled").checked = !!s.tg_free_enabled;
  document.getElementById("tgFreeChannelId").value = s.tg_free_channel_id || "";
  document.getElementById("tgFreeDelay").value = s.tg_free_delay_minutes ?? 20;
  document.getElementById("tgFreeMinScore").value = s.tg_free_min_score ?? 78;
  document.getElementById("tgFreeMaxPerHour").value = s.tg_free_max_per_hour ?? 6;
  document.getElementById("tgVipCtaUrl").value = s.tg_vip_cta_url || "";
  document.getElementById("tgPublicBotEnabled").checked = !!s.tg_public_bot_enabled;
  document.getElementById("tgBotUsername").value = s.tg_bot_username || "";
  document.getElementById("tgVipPriceArs").value = s.tg_vip_price_ars ?? 9900;
  document.getElementById("tgVipPriceStars").value = s.tg_vip_price_stars ?? 450;
  document.getElementById("tgVipDurationDays").value = s.tg_vip_duration_days ?? 30;
  document.getElementById("tgMpLink").value = s.mp_payment_link || "";
  document.getElementById("tgWhopUrl").value = s.whop_checkout_url || "";
  setSecretFieldState("tgMpAccessToken", !!s.has_mp_access_token, s.mp_access_token_preview, "APP_USR-...");

  const st = overview.stats || {};
  document.getElementById("tgStatActive").textContent = String(st.active_subscribers || 0);
  document.getElementById("tgStatExpiring").textContent = String(st.expiring_48h || 0);
  document.getElementById("tgStatRevenue").textContent = fmtRevenueSummary(st.revenue_30d);
  document.getElementById("tgStatPendingFree").textContent = String(st.pending_free || 0);
  document.getElementById("tgStatSentVip").textContent = String(st.sent_vip_today || 0);
  document.getElementById("tgStatSentFree").textContent = String(st.sent_free_today || 0);

  const subsBody = document.getElementById("tgSubscribersBody");
  const subs = overview.subscribers || [];
  if (!subs.length) {
    subsBody.innerHTML = `<tr><td colspan="5" class="empty-state">Todavía no hay suscriptores VIP cargados.</td></tr>`;
  } else {
    subsBody.innerHTML = subs
      .map((u) => {
        const who = u.username ? `@${u.username} (${u.telegram_user_id})` : u.telegram_user_id;
        const stCls = u.status === "active" ? "text-green" : u.status === "expired" ? "text-amber" : "text-red";
        return `
          <tr>
            <td><strong>${esc(who)}</strong>${u.notes ? `<div class="prod-sub">${esc(u.notes)}</div>` : ""}</td>
            <td><span class="${stCls}">${esc(u.status)}</span></td>
            <td class="muted">${esc(u.payment_provider)}</td>
            <td>${esc(fmtShortDate(u.expires_at))}</td>
            <td class="actions-col">
              <button type="button" class="btn btn-sm" data-sub-add="${esc(u.telegram_user_id)}">+30 días</button>
              <button type="button" class="btn btn-sm" data-sub-invite="${esc(u.telegram_user_id)}">Reenviar link</button>
              ${u.status === "active" ? `<button type="button" class="btn btn-sm btn-danger" data-sub-revoke="${esc(u.telegram_user_id)}">Dar de baja</button>` : ""}
            </td>
          </tr>
        `;
      })
      .join("");

    subsBody.querySelectorAll("[data-sub-add]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api("/api/telegram/subscribers", {
            method: "POST",
            body: JSON.stringify({
              telegram_user_id: btn.dataset.subAdd,
              days: 30,
              payment_provider: "manual",
              amount_paid: 0,
              currency: "ARS",
              notes: "Renovación +30 días desde panel",
              send_dm: true,
            }),
          });
          loadTelegramPanel();
          showCornerToast("VIP renovado", `Se sumaron 30 días a ${btn.dataset.subAdd}.`);
        } catch (err) {
          showCornerToast("Error al renovar", err.message, "", true);
          btn.disabled = false;
        }
      });
    });

    subsBody.querySelectorAll("[data-sub-invite]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const res = await api(`/api/telegram/subscribers/${encodeURIComponent(btn.dataset.subInvite)}/resend-invite`, {
            method: "POST",
          });
          if (res.ok) {
            showCornerToast("Enlace reenviado", res.dm_sent ? "Enviado por DM al suscriptor." : `Enlace: ${res.invite_link}`);
          } else {
            showCornerToast("No se pudo generar", res.error || "Revisá permisos del bot", "", true);
          }
        } catch (err) {
          showCornerToast("Error al reenviar", err.message, "", true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    subsBody.querySelectorAll("[data-sub-revoke]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const res = await api(`/api/telegram/subscribers/${encodeURIComponent(btn.dataset.subRevoke)}/revoke`, {
            method: "POST",
          });
          loadTelegramPanel();
          showCornerToast("Baja aplicada", res.kicked ? "Usuario expulsado del canal VIP." : "Marcado como baja.");
        } catch (err) {
          showCornerToast("Error al dar de baja", err.message, "", true);
          btn.disabled = false;
        }
      });
    });
  }

  const qBody = document.getElementById("tgQueueBody");
  const queue = overview.queue || [];
  if (!queue.length) {
    qBody.innerHTML = `<tr><td colspan="6" class="empty-state">La cola de difusión está vacía. Cuando entren alertas con puntaje suficiente o difundas una manualmente, aparecerán acá.</td></tr>`;
  } else {
    qBody.innerHTML = queue
      .map((q) => {
        const when = q.status === "sent" ? fmtShortDate(q.sent_at) : fmtShortDate(q.scheduled_at);
        const stCls = q.status === "sent" ? "text-green" : q.status === "failed" ? "text-red" : q.status === "pending" ? "text-amber" : "muted";
        return `
          <tr>
            <td><strong>${esc(q.channel_kind.toUpperCase())}</strong></td>
            <td>
              <div>${esc(q.title || q.product_key)}</div>
              <div class="prod-sub">${esc(q.store_name || "")}${q.error_message ? `, ${esc(q.error_message)}` : ""}</div>
            </td>
            <td class="num">${q.score || "-"}</td>
            <td class="muted">${esc(when)}</td>
            <td><span class="${stCls}">${esc(q.status)}</span></td>
            <td class="actions-col">
              ${q.status === "pending" ? `<button type="button" class="btn btn-sm" data-q-send="${q.id}">Enviar ahora</button><button type="button" class="btn btn-sm btn-danger" data-q-cancel="${q.id}">Cancelar</button>` : ""}
            </td>
          </tr>
        `;
      })
      .join("");

    qBody.querySelectorAll("[data-q-send]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/telegram/queue/${btn.dataset.qSend}/send-now`, { method: "POST" });
          showCornerToast("Envío adelantado", "Se publicará en el próximo ciclo de difusión.");
          setTimeout(loadTelegramPanel, 1500);
        } catch (err) {
          showCornerToast("Error al adelantar", err.message, "", true);
          btn.disabled = false;
        }
      });
    });

    qBody.querySelectorAll("[data-q-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/telegram/queue/${btn.dataset.qCancel}/cancel`, { method: "POST" });
          loadTelegramPanel();
        } catch (err) {
          showCornerToast("Error al cancelar", err.message, "", true);
          btn.disabled = false;
        }
      });
    });
  }
}

document.getElementById("tgBizForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    broadcast_brand_name: document.getElementById("tgBizBrand").value.trim(),
    broadcast_region: document.getElementById("tgBizRegion").value,
    broadcast_currency: document.getElementById("tgBizCurrency").value,
    tg_vip_enabled: document.getElementById("tgVipEnabled").checked,
    tg_vip_channel_id: document.getElementById("tgVipChannelId").value.trim(),
    tg_vip_min_score: Number(document.getElementById("tgVipMinScore").value || 75),
    tg_free_enabled: document.getElementById("tgFreeEnabled").checked,
    tg_free_channel_id: document.getElementById("tgFreeChannelId").value.trim(),
    tg_free_delay_minutes: Number(document.getElementById("tgFreeDelay").value || 20),
    tg_free_min_score: Number(document.getElementById("tgFreeMinScore").value || 78),
    tg_free_max_per_hour: Number(document.getElementById("tgFreeMaxPerHour").value || 6),
    tg_vip_cta_url: document.getElementById("tgVipCtaUrl").value.trim(),
    tg_public_bot_enabled: document.getElementById("tgPublicBotEnabled").checked,
    tg_bot_username: document.getElementById("tgBotUsername").value.trim().replace(/^@/, ""),
    tg_vip_price_ars: Number(document.getElementById("tgVipPriceArs").value || 9900),
    tg_vip_price_stars: Number(document.getElementById("tgVipPriceStars").value || 0),
    tg_vip_duration_days: Number(document.getElementById("tgVipDurationDays").value || 30),
    mp_payment_link: document.getElementById("tgMpLink").value.trim(),
    whop_checkout_url: document.getElementById("tgWhopUrl").value.trim(),
  };
  const mpTok = document.getElementById("tgMpAccessToken").value.trim();
  if (mpTok) payload.mp_access_token = mpTok;

  const note = document.getElementById("tgBizSavedNote");
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    note.textContent = "Configuración guardada";
    setTimeout(() => (note.textContent = ""), 3500);
    await loadTelegramPanel();
  } catch (err) {
    note.textContent = "";
    showCornerToast("Error al guardar Telegram VIP", err.message, "", true);
  }
});

document.getElementById("tgGrantForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    telegram_user_id: document.getElementById("grantUserId").value.trim(),
    days: Number(document.getElementById("grantDays").value || 30),
    payment_provider: document.getElementById("grantProvider").value,
    amount_paid: Number(document.getElementById("grantAmount").value || 0),
    currency: document.getElementById("grantCurrency").value,
    notes: document.getElementById("grantNotes").value.trim(),
    send_dm: document.getElementById("grantSendDm").checked,
  };
  try {
    const res = await api("/api/telegram/subscribers", { method: "POST", body: JSON.stringify(payload) });
    e.target.reset();
    document.getElementById("grantDays").value = "30";
    document.getElementById("grantAmount").value = "9900";
    document.getElementById("grantSendDm").checked = true;
    loadTelegramPanel();
    const extra = res.invite_link
      ? (res.dm_sent ? "Enlace único enviado por DM." : `Enlace único: ${res.invite_link}`)
      : "Alta guardada (configurá el canal VIP para generar enlace).";
    showCornerToast("Suscriptor VIP actualizado", extra);
  } catch (err) {
    showCornerToast("Error en alta VIP", err.message, "", true);
  }
});

document.getElementById("btnCheckTgSetup").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const out = document.getElementById("tgSetupResult");
  btn.disabled = true;
  out.className = "probe-result";
  out.textContent = "Verificando bot y permisos...";
  try {
    const res = await api("/api/telegram/check-setup", { method: "POST" });
    if (!res.ok) {
      out.className = "probe-result error";
      out.textContent = res.error || "No se pudo verificar";
      return;
    }
    const parts = [`Bot @${res.bot?.username || "?"} OK`];
    for (const kind of ["vip", "free"]) {
      const ch = res.channels?.[kind];
      if (!ch?.configured) {
        parts.push(`${kind.toUpperCase()}: sin configurar`);
      } else if (!ch.ok) {
        parts.push(`${kind.toUpperCase()}: error (${ch.error || ch.status || "sin permisos"})`);
      } else {
        const perms = [
          ch.can_post_messages ? "publica" : "NO publica",
          ch.can_invite_users ? "invita" : "NO invita",
          ch.can_restrict_members ? "expulsa" : "NO expulsa",
        ].join(", ");
        parts.push(`${kind.toUpperCase()} "${ch.title}": OK (${perms})`);
      }
    }
    out.textContent = parts.join(". ");
  } catch (err) {
    out.className = "probe-result error";
    out.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

["btnTestVipChannel", "btnTestFreeChannel"].forEach((id) => {
  const kind = id.includes("Vip") ? "vip" : "free";
  document.getElementById(id).addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const out = document.getElementById("tgSetupResult");
    btn.disabled = true;
    out.className = "probe-result";
    out.textContent = `Enviando prueba al canal ${kind.toUpperCase()}...`;
    try {
      const res = await api("/api/telegram/test-channel", {
        method: "POST",
        body: JSON.stringify({ channel_kind: kind }),
      });
      if (res.ok) {
        out.textContent = `Prueba enviada al canal ${kind.toUpperCase()} (mensaje #${res.message_id || "?"}).`;
      } else {
        out.className = "probe-result error";
        out.textContent = res.error || "Falló el envío de prueba";
      }
    } catch (err) {
      out.className = "probe-result error";
      out.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
});

// ---------- Settings ----------
function setSecretFieldState(id, hasKey, preview, fallbackPlaceholder) {
  const el = document.getElementById(id);
  if (!el) return;
  el.value = "";
  el.dataset.hasSecret = hasKey ? "1" : "0";
  if (hasKey) {
    el.placeholder = preview
      ? `Guardado (${preview}). Dejar vacío para conservar.`
      : "Guardado (dejar vacío para conservar)";
  } else {
    el.placeholder = fallbackPlaceholder || "";
  }
}

async function loadSettings() {
  state.settingsLoaded = false;
  const submitBtn = document.querySelector("#settingsForm button[type='submit']");
  if (submitBtn) submitBtn.disabled = true;
  let s;
  try {
    const res = await api("/api/settings");
    s = res.settings || {};
  } catch (err) {
    showCornerToast("Error al cargar configuración", err.message, "", true);
    return;
  }
  state.settings = s;
  document.getElementById("setPostalCode").value = s.postal_code || "1425";
  document.getElementById("setInterval").value = s.scan_interval_minutes;
  document.getElementById("setFastLaneSec").value = s.fast_lane_seconds ?? 60;
  document.getElementById("setCsiRate").value = s.csi_monthly_rate_pct ?? 2.5;
  document.getElementById("setUsdSource").value = s.usd_rate_source || "bolsa";
  document.getElementById("setMinRefPrice").value = s.min_reference_price_ars ?? 200000;
  document.getElementById("setHistDrop").value = s.historical_drop_pct;
  document.getElementById("setBugDrop").value = s.bug_drop_pct;
  document.getElementById("setMarketOutlierPct").value = s.market_outlier_pct ?? 55;
  document.getElementById("setListDisc").value = s.list_discount_pct;
  document.getElementById("setMinListPrice").value = s.list_discount_min_list_price;
  document.getElementById("setCooldown").value = s.alert_cooldown_hours;
  document.getElementById("setFastLaneEnabled").checked = s.fast_lane_enabled !== false;
  document.getElementById("setTurboHours").checked = s.turbo_hours_enabled !== false;
  document.getElementById("setVerifyDelivery").checked = s.verify_delivery_before_alert !== false;
  document.getElementById("setMarketOutlierEnabled").checked = s.market_outlier_enabled !== false;
  document.getElementById("setSpecOutlierEnabled").checked = s.spec_outlier_enabled !== false;
  document.getElementById("setCsiDealAlert").checked = !!s.csi_deal_alert_enabled;
  document.getElementById("setListDiscEnabled").checked = !!s.list_discount_enabled;
  document.getElementById("setDigitErrorEnabled").checked = !!s.digit_error_enabled;
  document.getElementById("setOfficialOnly").checked = !!s.list_discount_official_only;
  document.getElementById("setExcludeAcc").checked = !!s.exclude_accessories;
  document.getElementById("setWinToast").checked = !!s.windows_toast_enabled;
  document.getElementById("setWinSound").checked = !!s.windows_sound_enabled;
  document.getElementById("setAutoOpen").checked = !!s.auto_open_critical_url;
  document.getElementById("setTgEnabled").checked = !!s.telegram_enabled;
  document.getElementById("setTgCommands").checked = s.telegram_bot_commands !== false;
  setSecretFieldState("setTgToken", !!s.has_telegram_bot_token, s.telegram_bot_token_preview, "123456:ABC-DEF...");
  document.getElementById("setTgChat").value = s.telegram_chat_id || "";
  document.getElementById("setDiscordEnabled").checked = !!s.discord_enabled;
  setSecretFieldState("setDiscordUrl", !!s.has_discord_webhook_url, s.discord_webhook_url_preview, "https://discord.com/api/webhooks/...");
  setSecretFieldState("setMlToken", !!s.has_ml_access_token, s.ml_access_token_preview, "APP_USR-...");
  setSecretFieldState("setMlRefresh", !!s.has_ml_refresh_token, s.ml_refresh_token_preview, "TG-...");
  document.getElementById("setMlClientId").value = s.ml_client_id || "";
  setSecretFieldState("setMlClientSecret", !!s.has_ml_client_secret, s.ml_client_secret_preview, "Client secret");
  document.getElementById("setMlRedirectUri").value = s.ml_redirect_uri || "https://127.0.0.1:8765/ml-callback";
  document.getElementById("setMlUsePkce").checked = s.ml_use_pkce !== false;
  state.settingsLoaded = true;
  if (submitBtn) submitBtn.disabled = false;
}

document.getElementById("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.settingsLoaded) {
    showCornerToast("Esperá un instante", "La configuración todavía se está cargando.", "", true);
    return;
  }
  const submitBtn = e.target.querySelector("button[type='submit']");
  const payload = {
    postal_code: document.getElementById("setPostalCode").value.trim(),
    scan_interval_minutes: Number(document.getElementById("setInterval").value || 5),
    fast_lane_seconds: Number(document.getElementById("setFastLaneSec").value || 60),
    fast_lane_enabled: document.getElementById("setFastLaneEnabled").checked,
    turbo_hours_enabled: document.getElementById("setTurboHours").checked,
    csi_monthly_rate_pct: Number(document.getElementById("setCsiRate").value || 2.5),
    verify_delivery_before_alert: document.getElementById("setVerifyDelivery").checked,
    usd_rate_source: document.getElementById("setUsdSource").value,
    min_reference_price_ars: Number(document.getElementById("setMinRefPrice").value || 200000),
    historical_drop_pct: Number(document.getElementById("setHistDrop").value || 55),
    bug_drop_pct: Number(document.getElementById("setBugDrop").value || 65),
    market_outlier_pct: Number(document.getElementById("setMarketOutlierPct").value || 55),
    list_discount_enabled: document.getElementById("setListDiscEnabled").checked,
    list_discount_pct: Number(document.getElementById("setListDisc").value || 80),
    list_discount_min_list_price: Number(document.getElementById("setMinListPrice").value || 50000),
    alert_cooldown_hours: Number(document.getElementById("setCooldown").value || 6),
    market_outlier_enabled: document.getElementById("setMarketOutlierEnabled").checked,
    spec_outlier_enabled: document.getElementById("setSpecOutlierEnabled").checked,
    csi_deal_alert_enabled: document.getElementById("setCsiDealAlert").checked,
    digit_error_enabled: document.getElementById("setDigitErrorEnabled").checked,
    list_discount_official_only: document.getElementById("setOfficialOnly").checked,
    exclude_accessories: document.getElementById("setExcludeAcc").checked,
    windows_toast_enabled: document.getElementById("setWinToast").checked,
    windows_sound_enabled: document.getElementById("setWinSound").checked,
    auto_open_critical_url: document.getElementById("setAutoOpen").checked,
    telegram_enabled: document.getElementById("setTgEnabled").checked,
    telegram_bot_commands: document.getElementById("setTgCommands").checked,
    telegram_chat_id: document.getElementById("setTgChat").value.trim(),
    discord_enabled: document.getElementById("setDiscordEnabled").checked,
    ml_client_id: document.getElementById("setMlClientId").value.trim(),
    ml_redirect_uri: document.getElementById("setMlRedirectUri").value.trim(),
    ml_use_pkce: document.getElementById("setMlUsePkce").checked,
  };
  const secretMap = {
    telegram_bot_token: "setTgToken",
    discord_webhook_url: "setDiscordUrl",
    ml_access_token: "setMlToken",
    ml_refresh_token: "setMlRefresh",
    ml_client_secret: "setMlClientSecret",
  };
  for (const [key, id] of Object.entries(secretMap)) {
    const val = document.getElementById(id).value.trim();
    if (val) payload[key] = val;
  }
  const note = document.getElementById("settingsSavedNote");
  if (submitBtn) submitBtn.disabled = true;
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    await loadSettings();
    await loadStatus();
    note.textContent = "Configuración guardada";
    setTimeout(() => (note.textContent = ""), 3500);
  } catch (err) {
    note.textContent = "";
    showCornerToast("Error al guardar configuración", err.message, "", true);
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
});

document.getElementById("btnTestNotif").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const out = document.getElementById("testNotifResult");
  btn.disabled = true;
  out.textContent = "Enviando...";
  try {
    const res = await api("/api/test-notification", { method: "POST" });
    const summary = Object.entries(res.results || {})
      .map(([k, v]) => `${k}: ${v}`)
      .join(", ");
    out.textContent = summary || "Enviada";
  } catch (err) {
    out.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btnSimBug").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const out = document.getElementById("testNotifResult");
  btn.disabled = true;
  out.textContent = "Simulando error ÷10...";
  try {
    const res = await api("/api/simulate-bug", { method: "POST" });
    const summary = Object.entries(res.results || {})
      .map(([k, v]) => `${k}: ${v}`)
      .join(", ");
    out.textContent = `Simulación enviada (${summary || "ok"})`;
  } catch (err) {
    out.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

function formatMlDiag(diag) {
  if (!diag) return "";
  const parts = [];
  if (diag.users_me?.ok) parts.push(`Usuario OK (${diag.users_me.nickname || diag.users_me.user_id})`);
  else if (diag.users_me) parts.push(`Usuario HTTP ${diag.users_me.status}`);
  if (diag.site_search?.ok) parts.push(`Búsqueda /search OK`);
  else if (diag.site_search) parts.push(`/search HTTP ${diag.site_search.status}`);
  if (diag.highlights?.ok) parts.push(`Highlights OK (${diag.highlights.count})`);
  else if (diag.highlights) parts.push(`/highlights HTTP ${diag.highlights.status}`);
  if (diag.catalog_products?.ok) parts.push(`Catálogo OK`);
  return parts.join(", ");
}

document.getElementById("btnMlStartAuth").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const st = document.getElementById("mlOauthStatus");
  const cid = document.getElementById("setMlClientId").value.trim();
  const csec = document.getElementById("setMlClientSecret").value.trim();
  const ruri = document.getElementById("setMlRedirectUri").value.trim();
  const pkce = document.getElementById("setMlUsePkce").checked;
  if (!cid || !ruri) {
    st.className = "probe-result error";
    st.textContent = "Completá Client ID y Redirect URI primero.";
    return;
  }
  btn.disabled = true;
  st.className = "probe-result";
  st.textContent = "Generando enlace seguro OAuth...";
  try {
    const res = await api("/api/ml/oauth/start", {
      method: "POST",
      body: JSON.stringify({ client_id: cid, client_secret: csec, redirect_uri: ruri, use_pkce: pkce }),
    });
    const authUrl = safeUrl(res.auth_url);
    if (authUrl) window.open(authUrl, "_blank", "noopener");
    st.textContent = "Se abrió Mercado Libre. Aceptá los permisos, copiá la URL completa a la que te redirige (con ?code=TG-...) aunque la página muestre error de conexión, pegala en el Paso 2 y tocá Canjear.";
  } catch (err) {
    st.className = "probe-result error";
    st.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btnMlExchange").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const st = document.getElementById("mlOauthStatus");
  const codeOrUrl = document.getElementById("mlAuthCodeInput").value.trim();
  const cid = document.getElementById("setMlClientId").value.trim();
  const csec = document.getElementById("setMlClientSecret").value.trim();
  const ruri = document.getElementById("setMlRedirectUri").value.trim();
  const pkce = document.getElementById("setMlUsePkce").checked;
  if (!codeOrUrl) {
    st.className = "probe-result error";
    st.textContent = "Pegá primero la URL de retorno o el código TG-... en el Paso 2.";
    return;
  }
  btn.disabled = true;
  st.className = "probe-result";
  st.textContent = "Canjeando código con Mercado Libre y probando endpoints...";
  try {
    const res = await api("/api/ml/oauth/exchange", {
      method: "POST",
      body: JSON.stringify({ code_or_url: codeOrUrl, client_id: cid, client_secret: csec, redirect_uri: ruri, use_pkce: pkce }),
    });
    document.getElementById("mlAuthCodeInput").value = "";
    await loadSettings();
    await loadStatus();
    st.className = "probe-result";
    st.textContent = `Conectado y activado (${res.has_refresh_token ? "con renovación automática" : "sin refresh token"}). Diagnóstico: ${formatMlDiag(res.diagnostics)}`;
  } catch (err) {
    st.className = "probe-result error";
    st.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btnMlTestToken").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const st = document.getElementById("mlOauthStatus");
  btn.disabled = true;
  st.className = "probe-result";
  st.textContent = "Probando token contra Mercado Libre...";
  try {
    const res = await api("/api/ml/oauth/test", { method: "POST" });
    st.textContent = `Resultado: ${formatMlDiag(res.diagnostics)}`;
  } catch (err) {
    st.className = "probe-result error";
    st.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("profileSelect").addEventListener("change", async (e) => {
  const pid = e.target.value;
  try {
    await api(`/api/profiles/${encodeURIComponent(pid)}`, { method: "POST" });
    showCornerToast("Perfil aplicado", e.target.options[e.target.selectedIndex].textContent);
    if (state.tab === "settings") loadSettings();
  } catch (err) {
    showCornerToast("Error al cambiar perfil", err.message, "", true);
  }
});

// ---------- Product Detail, History & Cross-Store Comparator Modal ----------
async function openProductModal(productKey) {
  const reqId = ++state.modalReqId;
  const modal = document.getElementById("historyModal");
  const delEl = document.getElementById("modalDelivery");
  const modalLink = document.getElementById("modalLink");
  const cartLink = document.getElementById("modalCartLink");
  const ignoreBtn = document.getElementById("modalIgnoreBtn");
  const statsEl = document.getElementById("modalStats");
  const chartBox = document.getElementById("modalChart");
  const compBox = document.getElementById("modalCompare");

  modal.hidden = false;
  document.getElementById("modalTitle").textContent = "Cargando...";
  document.getElementById("modalSub").textContent = "";
  delEl.className = "modal-sub";
  delEl.textContent = "Verificando disponibilidad real para tu Código Postal...";
  modalLink.href = "#";
  modalLink.hidden = true;
  cartLink.href = "#";
  cartLink.hidden = true;
  if (ignoreBtn) ignoreBtn.onclick = null;
  statsEl.textContent = "";
  chartBox.innerHTML = "";
  compBox.innerHTML = `<div class="muted">Buscando modelos equivalentes en las demás tiendas...</div>`;

  let histData, compData, delData;
  try {
    [histData, compData, delData] = await Promise.all([
      api(`/api/products/${encodeURIComponent(productKey)}/history`),
      api(`/api/products/${encodeURIComponent(productKey)}/compare`),
      api(`/api/products/${encodeURIComponent(productKey)}/check-delivery`).catch(() => null),
    ]);
  } catch (err) {
    if (reqId !== state.modalReqId) return;
    document.getElementById("modalTitle").textContent = "Error al cargar producto";
    delEl.className = "modal-sub text-red";
    delEl.textContent = err.message;
    compBox.innerHTML = "";
    return;
  }
  if (reqId !== state.modalReqId) return;

  if (delData && delData.supported && delData.message) {
    delEl.textContent = delData.message;
    delEl.className = "modal-sub " + (delData.deliverable ? "text-green" : "text-red");
  } else {
    delEl.textContent = "";
  }

  const p = histData.product;
  const hist = histData.history || [];
  const matches = compData.matches || [];
  const csi = fmtCSI(p.max_csi, p.csi_value);

  document.getElementById("modalTitle").textContent = p.title;
  const eanNote = p.ean ? `, EAN ${p.ean}` : "";
  document.getElementById("modalSub").textContent =
    `En ${p.store_name}, ${p.observations} registros observados${eanNote}` + (csi ? `, ${csi}` : "");
  const pSafeUrl = safeUrl(p.url);
  if (pSafeUrl) {
    modalLink.href = pSafeUrl;
    modalLink.hidden = false;
  } else {
    modalLink.href = "#";
    modalLink.hidden = true;
  }
  document.getElementById("modalMlLink").href = mlSearchUrl(p.title);

  if (ignoreBtn) {
    ignoreBtn.onclick = async () => {
      await ignoreProductSku(p.product_key, p.title, p.store_name, () => {
        modal.hidden = true;
        if (state.tab === "alerts") loadAlerts();
        if (state.tab === "opportunities") loadOpportunities();
        loadStatus();
      });
    };
  }

  const cSafeUrl = safeUrl(p.cart_url);
  if (cSafeUrl) {
    cartLink.href = cSafeUrl;
    cartLink.hidden = false;
  } else {
    cartLink.href = "#";
    cartLink.hidden = true;
  }

  statsEl.textContent =
    `Actual ${fmtARS(p.current_price)} (${fmtUSD(p.current_price)}), mínimo ${fmtARS(p.min_price)}, mediana ${fmtARS(p.median_price)}, máximo ${fmtARS(p.max_price)}`;

  if (hist.length < 2) {
    chartBox.innerHTML = `<div class="empty-state">Este producto tiene ${hist.length} registro hasta ahora. Cuando se acumulen más cambios de precio, acá verás la curva evolutiva.</div>`;
  } else {
    const w = 680;
    const h = 165;
    const pad = 26;
    const prices = hist.map((x) => Number(x.price));
    const minP = Math.min(...prices) * 0.95;
    const maxP = Math.max(...prices) * 1.05 || 1;
    const span = Math.max(1, maxP - minP);
    const pts = hist.map((x, idx) => {
      const cx = pad + (idx / Math.max(1, hist.length - 1)) * (w - pad * 2);
      const cy = h - pad - ((Number(x.price) - minP) / span) * (h - pad * 2);
      return [cx, cy, x];
    });
    const pathD = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const circles = pts
      .map(([x, y, item]) => `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.5" fill="#38bdf8"><title>${fmtARS(item.price)} (${new Date(item.recorded_at).toLocaleString("es-AR")})</title></circle>`)
      .join("");
    chartBox.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" width="100%" height="165">
        <line x1="${pad}" y1="${pad}" x2="${w - pad}" y2="${pad}" stroke="#252f3f" stroke-dasharray="3 3" />
        <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="#252f3f" />
        <path d="${pathD}" fill="none" stroke="#38bdf8" stroke-width="2.5" />
        ${circles}
        <text x="${pad}" y="16" fill="#93a1b5" font-size="11">${fmtARS(Math.max(...prices))}</text>
        <text x="${pad}" y="${h - 6}" fill="#93a1b5" font-size="11">${fmtARS(Math.min(...prices))}</text>
      </svg>
    `;
  }

  if (!matches.length) {
    compBox.innerHTML = `<div class="muted">No se encontraron modelos equivalentes en las demás tiendas por ahora. Usá "Buscar en Mercado Libre" para referencia rápida.</div>`;
  } else {
    compBox.innerHTML = matches
      .map((m) => {
        const diff = Number(m.diff_pct);
        const diffHtml = diff < 0
          ? `<span class="text-green">${diff.toFixed(1)}% más barato</span>`
          : diff > 0
            ? `<span class="muted">+${diff.toFixed(1)}% más caro</span>`
            : `<span class="muted">Igual precio</span>`;
        const sellerTxt = m.seller_name && m.seller_name.toLowerCase() !== m.store_name.toLowerCase()
          ? `${m.store_name}, ${m.seller_name}`
          : m.store_name;
        const matchTxt = m.match_kind === "ean" ? `${sellerTxt}, cruce exacto por EAN` : sellerTxt;
        const csiRow = fmtCSI(m.max_csi, m.csi_value, m.effective_price, m.current_price);
        const mUrl = safeUrl(m.url) || "#";
        return `
          <div class="compare-row">
            <div>
              <a href="${esc(mUrl)}" target="_blank" rel="noopener">${esc(m.title)}</a>
              <div class="prod-sub">${esc(matchTxt)}</div>
              ${csiRow ? `<span class="csi-text">${esc(csiRow)}</span>` : ""}
            </div>
            <div class="price-block">
              <strong>${fmtARS(m.current_price)}</strong>
              <span class="price-usd">${fmtUSD(m.current_price)}</span>
            </div>
            <div class="price-block">${diffHtml}</div>
          </div>
        `;
      })
      .join("");
  }
}

document.getElementById("modalClose").addEventListener("click", () => {
  state.modalReqId++;
  document.getElementById("historyModal").hidden = true;
});
document.getElementById("historyModal").addEventListener("click", (e) => {
  if (e.target.id === "historyModal") {
    state.modalReqId++;
    e.target.hidden = true;
  }
});

// ---------- Top Controls & Filter Listeners ----------
document.getElementById("btnScanNow").addEventListener("click", async () => {
  try {
    await api("/api/scan/now", { method: "POST", body: JSON.stringify({}) });
  } catch (err) {
    showCornerToast("No se pudo iniciar escaneo", err.message, "", true);
  }
});

document.getElementById("btnPauseResume").addEventListener("click", async () => {
  try {
    const endpoint = state.runtime.paused ? "/api/monitor/resume" : "/api/monitor/pause";
    const res = await api(endpoint, { method: "POST" });
    renderRuntime(res.runtime);
  } catch (err) {
    showCornerToast("Error al pausar/reanudar", err.message, "", true);
  }
});

document.getElementById("btnSoundToggle").addEventListener("click", (e) => {
  state.browserSound = !state.browserSound;
  e.target.textContent = state.browserSound ? "Sonido activo" : "Sonido silenciado";
});

document.getElementById("btnAckAll").addEventListener("click", async () => {
  try {
    await api("/api/alerts/ack-all", { method: "POST" });
    loadAlerts();
    loadStatus();
  } catch (err) {
    showCornerToast("Error al marcar alertas", err.message, "", true);
  }
});

["alertTypeFilter", "alertStoreFilter", "alertSortFilter", "alertOnlyUnacked"].forEach((id) => {
  document.getElementById(id).addEventListener("change", loadAlerts);
});

["oppMinSavings", "oppCategory", "oppSort", "oppMinCsi", "oppStore"].forEach((id) => {
  document.getElementById(id).addEventListener("change", loadOpportunities);
});

["chgDirection", "chgMinPct", "chgStore"].forEach((id) => {
  document.getElementById(id).addEventListener("change", loadChanges);
});

["expStore", "expMinCsi", "expMinDiscount", "expSort", "expInStock", "expOfficialOnly", "expAtlOnly"].forEach((id) => {
  document.getElementById(id).addEventListener("change", () => {
    state.explorerOffset = 0;
    loadExplorer();
  });
});
document.getElementById("expSearch").addEventListener("input", () => {
  clearTimeout(state.explorerTimer);
  state.explorerTimer = setTimeout(() => {
    state.explorerOffset = 0;
    loadExplorer();
  }, 240);
});

const expPrevBtn = document.getElementById("expPrevPage");
if (expPrevBtn) {
  expPrevBtn.addEventListener("click", () => {
    state.explorerOffset = Math.max(0, state.explorerOffset - state.explorerLimit);
    loadExplorer();
  });
}
const expNextBtn = document.getElementById("expNextPage");
if (expNextBtn) {
  expNextBtn.addEventListener("click", () => {
    if (state.explorerOffset + state.explorerLimit < state.explorerTotal) {
      state.explorerOffset += state.explorerLimit;
      loadExplorer();
    }
  });
}

// ---------- Live SSE Stream ----------
function scheduleSseReload(includeAllTabs = false) {
  clearTimeout(state.sseReloadTimer);
  state.sseReloadTimer = setTimeout(() => {
    loadStatus().catch(() => {});
    if (state.tab === "alerts") loadAlerts();
    if (includeAllTabs) {
      if (state.tab === "opportunities") loadOpportunities();
      if (state.tab === "changes") loadChanges();
      if (state.tab === "explorer") loadExplorer();
    }
  }, 500);
}

function connectSSE() {
  const es = new EventSource("/api/events");
  es.onopen = () => {
    state.sseRetryMs = 2000;
  };
  es.addEventListener("status", (ev) => {
    try {
      renderRuntime(JSON.parse(ev.data));
    } catch (_) {}
  });
  es.addEventListener("alert", (ev) => {
    try {
      const a = JSON.parse(ev.data);
      const label = ALERT_LABELS[a.alert_type] || "Alerta de precio";
      playBrowserChime(a.severity === "critical");
      showCornerToast(
        `${label} (-${Number(a.drop_pct).toFixed(0)}%) en ${a.store_name}`,
        `${fmtARS(a.price)} (${fmtUSD(a.price)}), ${a.title}`,
        a.url,
        a.severity === "critical"
      );
      scheduleSseReload(false);
    } catch (_) {}
  });
  es.addEventListener("cycle_complete", () => {
    scheduleSseReload(true);
  });
  es.onerror = () => {
    es.close();
    const dot = document.getElementById("statusDot");
    const txt = document.getElementById("statusText");
    if (dot) dot.className = "status-dot offline";
    if (txt) txt.textContent = "Desconectado — reconectando...";
    const wait = state.sseRetryMs || 2000;
    state.sseRetryMs = Math.min(30000, Math.round(wait * 1.6));
    setTimeout(connectSSE, wait);
  };
}

// Initial boot
(async () => {
  try {
    await loadStatus();
  } catch (err) {
    showCornerToast("No se pudo conectar al estado inicial", err.message, "", true);
  }
  try {
    await loadAlerts();
  } catch (err) {
    showCornerToast("No se pudieron cargar alertas", err.message, "", true);
  }
  connectSSE();
  setInterval(() => {
    loadStatus().catch(() => {});
  }, 30000);
})();

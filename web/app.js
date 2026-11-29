import * as THREE from "three";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

/* ───────────────────────── state ───────────────────────── */
const SLIDERS = [
  { key: "flat", label: "Tile size", unit: "mm", min: 60, max: 180, step: 1, def: 100, sub: "flat to flat" },
  { key: "logo", label: "Logo size", unit: "mm", min: 20, max: 140, step: 1, def: 58, sub: "largest side" },
  { key: "base", label: "Bridge height", unit: "mm", min: 1.6, max: 10, step: 0.2, def: 4, sub: "colour 1" },
  { key: "relief", label: "Rim + logo rise", unit: "mm", min: 0.4, max: 6, step: 0.2, def: 2, sub: "colour 2, above bridges" },
  { key: "rim", label: "Rim width", unit: "mm", min: 2.4, max: 10, step: 0.2, def: 4, skeleton: true },
  { key: "bridge", label: "Bridge width", unit: "mm", min: 1.2, max: 6, step: 0.1, def: 2.4, skeleton: true },
  { key: "min_line", label: "Stroke boost", unit: "mm", min: 0, max: 1.2, step: 0.05, def: 0.35, sub: "thickens logo lines" },
  { key: "clearance", label: "Joint clearance", unit: "mm", min: 0, max: 0.6, step: 0.05, def: 0.15, sub: "per side" },
];
const FILAMENTS = [
  ["Squid Ink", "#232f3e"], ["Black", "#17181a"], ["Grey", "#7d8389"], ["White", "#efece6"],
  ["Smile Orange", "#ff9900"], ["Red", "#d13a2f"], ["Teal", "#01a88d"], ["Blue", "#2f6fdb"],
  ["Purple", "#8c4fff"], ["Green", "#7aa116"], ["Gold", "#c9a227"], ["Silver", "#b9bec4"],
];
const DENSITY = 1.24; // PLA, g/cm³

const params = Object.fromEntries(SLIDERS.map(s => [s.key, s.def]));
const state = {
  services: [], byId: {}, category: "All", query: "",
  service: null, style: "skeleton", layout: "single", cam: "angle",
  f1: "#232f3e", f2: null, f3: null, // null → the service's own colour
  lh: 0.2, flh: 0.2,
  custom: false,            // shape unlocked away from the standard tile
  filter: "all",            // all | open | claimed | printed
  board: { services: {}, totals: {} },
};

/* ───────────────────────── url state ───────────────────────── */
function readUrl() {
  const q = new URLSearchParams(location.search);
  for (const s of SLIDERS) if (q.has(s.key)) {
    const v = parseFloat(q.get(s.key));
    if (Number.isFinite(v)) params[s.key] = Math.min(s.max, Math.max(s.min, v));
  }
  if (q.get("style") === "raised") state.style = "raised";
  state.custom = !isStandard();
  for (const k of ["f1", "f2", "f3"]) if (/^#[0-9a-f]{6}$/i.test(q.get(k) || "")) state[k] = q.get(k);
  return q.get("s");
}
function writeUrl() {
  const q = new URLSearchParams();
  if (state.service) q.set("s", state.service.id);
  if (state.style !== "skeleton") q.set("style", state.style);
  for (const s of SLIDERS) if (params[s.key] !== s.def) q.set(s.key, params[s.key]);
  q.set("f1", state.f1);
  if (state.f2) q.set("f2", state.f2);
  if (state.f3) q.set("f3", state.f3);
  history.replaceState(null, "", `${location.pathname}?${q}`);
}

/* ───────────────────────── services panel ───────────────────────── */
const $ = sel => document.querySelector(sel);
const listEl = $("#service-list");

function renderCategories() {
  const count = {};
  for (const s of state.services) count[s.category] = (count[s.category] || 0) + 1;
  const cats = Object.keys(count).sort();
  const sel = $("#categories");
  sel.replaceChildren(
    new Option(`All families (${state.services.length})`, "All"),
    ...cats.map(c => new Option(`${c} (${count[c]})`, c)));
  sel.value = state.category;
  sel.classList.toggle("on", state.category !== "All");
  sel.onchange = () => {
    state.category = sel.value;
    sel.classList.toggle("on", state.category !== "All");
    renderList();
  };
}

/* Short names people search by. Most come from the name's initials
   (Simple Queue Service -> sqs, AWS Key Management Service -> kms / akms);
   these are the ones initials don't produce. */
const ALIASES = {
  "Amazon-Simple-Storage-Service": ["s3"],
  "Amazon-Simple-Storage-Service-Glacier": ["s3 glacier"],
  "AWS-Systems-Manager": ["ssm"],
  "AWS-IAM-Identity-Center": ["sso"],
  "AWS-Certificate-Manager": ["acm"],
  "Amazon-Managed-Streaming-for-Apache-Kafka": ["msk"],
  "AWS-Step-Functions": ["sfn"],
  "AWS-CloudFormation": ["cfn"],
  "Amazon-Route-53": ["r53", "dns"],
  "Amazon-API-Gateway": ["apigw", "apig"],
  "Amazon-CloudFront": ["cf", "cdn"],
  "Amazon-CloudWatch": ["cw"],
  "Amazon-DynamoDB": ["ddb", "dynamo"],
  "Amazon-OpenSearch-Service": ["elasticsearch", "aos"],
};
const FILLER = new Set(["and", "for", "of", "on", "the", "with", "to", "in", "&"]);
const compact = str => str.toLowerCase().replace(/[\s-]+/g, "");
function searchKeys(s) {
  const words = s.name.split(/[\s\-/]+/).filter(Boolean);
  const vendor = /^(Amazon|AWS)$/.test(words[0]);
  const initials = (vendor ? words.slice(1) : words)
    .filter(w => !FILLER.has(w.toLowerCase()) && /^[a-z0-9]/i.test(w)).map(w => w[0]).join("").toLowerCase();
  const prefix = [...(ALIASES[s.id] || []).map(compact), ...(initials.length > 1 ? [initials] : [])];
  // "exact" also accepts the vendor letter: ACM = AWS Certificate Manager.
  return { alias: new Set((ALIASES[s.id] || []).map(compact)), prefix, exact: new Set([...prefix, ...(vendor && initials.length > 1 ? ["a" + initials] : [])]) };
}
// 0 = no match; lower = better.
function searchRank(s, q) {
  const qc = compact(q);
  if (s.keys.alias.has(qc)) return 1;                                   // s3, ddb, acm
  if (s.keys.exact.has(qc)) return 1.5;                                 // sqs, eks, kms
  const name = s.name.toLowerCase();
  if (name.replace(/^(amazon|aws) /, "").startsWith(q)) return 2;       // "lam" -> Lambda
  if (name.includes(q) || s.category.toLowerCase().includes(q)) return 3;
  if (qc.length >= 2 && s.keys.prefix.some(k => k.startsWith(qc))) return 4;   // "sq" -> sqs
  return 0;
}

function renderList() {
  const q = state.query.trim().toLowerCase();
  const items = state.services
    .map(s => [s, q ? searchRank(s, q) : 1])
    .filter(([s, rank]) => rank &&
      (state.category === "All" || s.category === state.category) &&
      matchesFilter(s.id))
    .sort((a, b) => a[1] - b[1])   // stable: keeps catalogue order within a rank
    .map(([s]) => s);
  const nodes = items.map((s, i) => {
    const b = document.createElement("button");
    b.className = "svc" + (s.featured ? " featured" : "") + (state.service?.id === s.id ? " on" : "");
    b.style.setProperty("--svc", s.color);
    b.style.animationDelay = `${Math.min(i, 24) * 12}ms`;
    b.setAttribute("role", "option");
    b.setAttribute("aria-selected", state.service?.id === s.id);
    b.title = s.name;
    b.dataset.id = s.id;
    b.innerHTML = `<img loading="lazy" alt="" src="/api/icons/${encodeURIComponent(s.id)}.svg"><span></span>`;
    b.querySelector("span").textContent = s.featured ? s.name : s.name.replace(/^(Amazon|AWS) /, "");
    if (s.featured) b.insertAdjacentHTML("beforeend",
      `<small class="tag">${s.cells}-cell big tile${s.accent ? " · 3 colours" : ""}</small>`);
    decorate(b, s.id);
    b.onclick = () => selectService(s.id);
    return b;
  });
  if (!nodes.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "No services match.";
    nodes.push(p);
  }
  listEl.replaceChildren(...nodes);
  $("#service-count").textContent = `${items.length} of ${state.services.length} tiles`;
}

function selectService(id) {
  const s = state.byId[id];
  if (!s) return;
  state.service = s;
  for (const el of listEl.querySelectorAll(".svc")) {
    const on = el.dataset.id === s.id;
    el.classList.toggle("on", on);
    el.setAttribute("aria-selected", on);
  }
  $("#stage-name").textContent = s.name;
  $("#stage-category").textContent = s.category;
  $("#stage-icon").src = `/api/icons/${encodeURIComponent(s.id)}.svg`;
  $("#fil3").hidden = !s.accent;
  $("#dl-3mf-parts").textContent = `${s.accent ? 3 : 2} parts · AMS / MMU`;
  // A big tile is already a cluster: the "Cluster ×3" preview only applies to single tiles.
  const multi = (s.cells || 1) > 1;
  for (const b of document.querySelectorAll("[data-layout]")) {
    b.disabled = multi && b.dataset.layout === "cluster";
    b.classList.toggle("on", multi ? b.dataset.layout === "single" : b.dataset.layout === state.layout);
  }
  applyColours();
  renderPause();
  writeUrl();   // keep ?s= so a reload or a shared link opens this service
  renderCrew();
  renderMine();
  rebuild();
}

/* ───────────────────────── settings panel ───────────────────────── */
function renderSliders() {
  $("#sliders").replaceChildren(...SLIDERS.map(s => {
    const wrap = document.createElement("div");
    wrap.className = "slider";
    wrap.dataset.key = s.key;
    wrap.innerHTML = `
      <label for="sl-${s.key}"><span>${s.label}<button class="reset" type="button" title="Reset">reset</button></span>
        <output></output></label>
      <input id="sl-${s.key}" type="range" min="${s.min}" max="${s.max}" step="${s.step}">
      ${s.sub ? `<div class="sub">${s.sub}</div>` : ""}`;
    const input = wrap.querySelector("input");
    const out = wrap.querySelector("output");
    const sync = () => {
      input.value = params[s.key];
      const dp = s.step < 0.1 ? 2 : s.step < 1 ? 1 : 0;
      out.innerHTML = `${(+params[s.key]).toFixed(dp)} <small>${s.unit}</small>`;
      wrap.classList.toggle("changed", params[s.key] !== s.def);
    };
    input.oninput = () => { params[s.key] = +input.value; sync(); onParamsChanged(); };
    wrap.querySelector(".reset").onclick = e => { e.preventDefault(); params[s.key] = s.def; sync(); onParamsChanged(); };
    wrap._sync = sync;
    sync();
    return wrap;
  }));
  updateStyleUi();
}

function updateStyleUi() {
  for (const b of document.querySelectorAll("[data-style]")) b.classList.toggle("on", b.dataset.style === state.style);
  for (const s of SLIDERS) {
    const el = document.querySelector(`.slider[data-key="${s.key}"]`);
    el?.classList.toggle("hidden", !!s.skeleton && state.style !== "skeleton");
  }
  $("#style-hint").textContent = state.style === "skeleton"
    ? "Open-work: only the rim, logo and thin bridges remain — everything else is cut through."
    : "Solid hexagon with the logo standing proud of the surface.";
  document.querySelector('.slider[data-key="base"] label span').firstChild.textContent =
    state.style === "skeleton" ? "Bridge height" : "Base thickness";
}

function swatchRow(el, key) {
  const make = (name, hex, extra = "") => {
    const b = document.createElement("button");
    b.className = `sw ${extra}`;
    b.style.setProperty("--c", hex);
    b.title = name;
    b.setAttribute("role", "radio");
    b.dataset.hex = hex;
    b.onclick = () => { state[key] = extra === "svc-colour" ? null : hex; applyColours(); writeUrl(); };
    return b;
  };
  const nodes = [];
  if (key === "f2" || key === "f3") nodes.push(make("Tile's own colour", `var(--svc-${key})`, "svc-colour"));
  for (const [n, h] of FILAMENTS) nodes.push(make(n, h));
  const custom = document.createElement("label");
  custom.className = "sw custom";
  custom.title = "Custom colour";
  custom.innerHTML = `<input type="color" aria-label="Custom colour">`;
  custom.querySelector("input").oninput = e => { state[key] = e.target.value; applyColours(); writeUrl(); };
  nodes.push(custom);
  el.replaceChildren(...nodes);
}

// Featured tiles bring their own colours; otherwise colour 2 follows the service.
function ownColours() {
  const s = state.service;
  return { c2: s?.colors?.[1] ?? s?.color ?? "#ff9900", c3: s?.colors?.[2] ?? "#ff9900" };
}
function colours() {
  const own = ownColours();
  return { c1: state.f1, c2: state.f2 ?? own.c2, c3: state.f3 ?? own.c3 };
}

function applyColours() {
  const { c1, c2, c3 } = colours(), own = ownColours();
  const root = document.documentElement.style;
  root.setProperty("--f1", c1);
  root.setProperty("--f2", c2);
  root.setProperty("--svc-f2", own.c2);
  root.setProperty("--svc-f3", own.c3);
  root.setProperty("--on-f2", luminance(c2) > 0.45 ? "#111" : "#fff");
  $("#spool1").style.setProperty("--c", c1);
  $("#spool2").style.setProperty("--c", c2);
  $("#spool3").style.setProperty("--c", c3);
  for (const [id, key] of [["#sw1", "f1"], ["#sw2", "f2"], ["#sw3", "f3"]]) {
    for (const b of document.querySelectorAll(`${id} .sw`)) {
      const on = b.classList.contains("svc-colour") ? state[key] === null
        : b.dataset.hex && b.dataset.hex.toLowerCase() === (state[key] || "").toLowerCase();
      b.classList.toggle("on", !!on);
      b.setAttribute("aria-checked", !!on);
    }
  }
  viewer.setColours(c1, c2, c3);
}

function luminance(hex) {
  const n = parseInt(hex.slice(1), 16);
  const [r, g, b] = [n >> 16, (n >> 8) & 255, n & 255].map(v => {
    v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/* ───────────────────────── print guide ───────────────────────── */
function renderPause() {
  const { lh, flh } = state;
  const base = params.base, top = params.base + params.relief;
  const eps = 1e-6;
  const nBase = 1 + (base - flh) / lh; // layers that end exactly at `base`
  const el = $("#pause");
  if (Math.abs(nBase - Math.round(nBase)) > eps * 100 || base < flh - eps) {
    // Find the nearest base height that lands on a layer boundary.
    const k = Math.max(0, Math.round((base - flh) / lh));
    const snap = +(flh + k * lh).toFixed(2);
    const fits = snap >= 1.6;
    el.innerHTML = `<div class="warn">With ${flh.toFixed(2)} mm first layer and ${lh.toFixed(2)} mm layers,
      no layer ends exactly at ${base.toFixed(2)} mm — the colour change would land mid-feature.
      ${fits ? `<button type="button">Set height to ${snap.toFixed(2)} mm</button>` : ""}</div>`;
    el.querySelector("button")?.addEventListener("click", () => {
      params.base = snap;
      document.querySelector('.slider[data-key="base"]')._sync();
      onParamsChanged();
    });
    return;
  }
  const n = Math.round(nBase);
  const accent = state.service?.accent || 0;
  // Third colour: a second change once the rim + logo finish (base + relief, a whole
  // number of layers above the first change, since relief is a multiple of 0.2).
  const n2 = accent ? Math.round(1 + (top - flh) / lh) : 0;
  const second = accent && Math.abs(1 + (top - flh) / lh - n2) < 1e-4;
  const total = Math.ceil(1 + (top + accent - flh) / lh - eps);
  el.innerHTML = `
    <div class="big"><div class="layer">${n + 1}</div>
      <p>Pause / change filament <b>before layer ${n + 1}</b> — after the bridges finish at <b>${base.toFixed(2)} mm</b>.</p></div>
    ${second ? `<div class="big"><div class="layer">${n2 + 1}</div>
      <p>Change again to <b>colour 3</b> before layer ${n2 + 1}, after the rim and logo finish at <b>${top.toFixed(2)} mm</b>.</p></div>` : ""}
    <ul>
      ${second ? `<li>Prusa / Bambu / Orca <b>layers ${n + 1}, ${n2 + 1}</b></li>
      <li>Cura Filament Change <b>Layer = ${n}, ${n2}</b></li>` : `<li>Prusa / Bambu / Orca <b>layer ${n + 1} · ${(base + lh).toFixed(2)} mm</b></li>
      <li>Cura Filament Change <b>Layer = ${n}</b></li>`}
      <li>Total layers <b>${total}</b></li>
    </ul>`;
}

/* ───────────────────────── building ───────────────────────── */
let timer = null, ctrl = null;
function onParamsChanged() {
  // The server rejects logos wider than 80% of the tile; keep the slider inside that.
  const logoMax = Math.floor(params.flat * 0.8);
  const logoEl = document.querySelector('.slider[data-key="logo"]');
  if (logoEl) {
    logoEl.querySelector("input").max = logoMax;
    if (params.logo > logoMax) params.logo = logoMax;
    logoEl._sync();
  }
  renderPause();
  writeUrl();
  clearTimeout(timer);
  timer = setTimeout(rebuild, 320);
}

function query() {
  const q = new URLSearchParams({ style: state.style });
  for (const s of SLIDERS) q.set(s.key, params[s.key]);
  return q.toString();
}

function setStatus_ui(kind, text) {
  const el = $("#status");
  el.className = `status ${kind}`;
  el.querySelector("span").textContent = text;
}

async function rebuild() {
  if (!state.service) return;
  ctrl?.abort();
  ctrl = new AbortController();
  const id = encodeURIComponent(state.service.id), q = query();
  setStatus_ui("busy", "Building…");
  const dl = [["#dl-stl", "tile.stl"], ["#dl-3mf", "tile.3mf"]];
  for (const [sel, part] of dl) { $(sel).href = `/api/tile/${id}/${part}?${q}`; $(sel).setAttribute("aria-disabled", "true"); }
  try {
    const s = state.service, parts = ["base.stl", "top.stl", ...(s.accent ? ["accent.stl"] : [])];
    const [b, t, a] = await Promise.all(parts.map(async part => {
      const r = await fetch(`/api/tile/${id}/${part}?${q}`, { signal: ctrl.signal });
      if (!r.ok) {
        const d = (await r.json().catch(() => ({}))).detail;
        throw new Error(Array.isArray(d) ? d.map(x => x.msg).join("; ") : d || r.statusText);
      }
      return { buf: await r.arrayBuffer(), pieces: +r.headers.get("X-Tile-Pieces") };
    }));
    const stats = viewer.show(b.buf, t.buf, a?.buf, s.cells || 1);
    const g = v => (v / 1000 * DENSITY);
    const grams = stats.v.map(g);
    $("#ro-size").textContent = `${stats.x.toFixed(0)} × ${stats.y.toFixed(0)} mm`;
    $("#ro-height").textContent = `${stats.z.toFixed(1)} mm`;
    $("#ro-grams").textContent = `${grams.reduce((x, y) => x + y).toFixed(0)} g · ${grams.map(x => x.toFixed(0)).join("/")}`;
    $("#ro-pieces").textContent = b.pieces === 1 ? "1 · solid" : `${b.pieces} · loose!`;
    for (const [sel] of dl) $(sel).removeAttribute("aria-disabled");
    setStatus_ui("", state.notice && Date.now() < state.notice.until ? state.notice.text : "Ready");
  } catch (e) {
    if (e.name === "AbortError") return;
    const msg = typeof e.message === "string" ? e.message : "Build failed";
    setStatus_ui("err", msg.length > 70 ? msg.slice(0, 70) + "…" : msg);
  }
}

/* ───────────────────────── 3D viewer ───────────────────────── */
const viewer = (() => {
  const host = $("#viewer");
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  host.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, 1, 1, 5000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.49;
  controls.minDistance = 60;
  controls.maxDistance = 1400;

  // Wheel zoom with a speed limit. Some mice and trackpads (momentum scrolling, free-spin
  // wheels) send huge scroll deltas, and OrbitControls applies all of it, so the lightest
  // touch ran to the zoom limit. Here wheel input is summed per animation frame and spent
  // from a small budget: a single notch zooms in full, but a sustained burst is held to
  // about 2x per second and the excess is dropped, so it can't run away. This listener
  // runs first (capture phase on the parent) and keeps the event from OrbitControls.
  // Touch pinch-zoom is untouched.
  const WHEEL_RATE = 0.0005;     // log-zoom per pixel: one 100 px mouse notch ≈ 5%
  const WHEEL_BUDGET = 0.06;     // most zoom available at once (~6%)
  const WHEEL_REFILL = 0.012;    // budget regained per frame (~2x per second sustained)
  let wheelZoom = 0, wheelBudget = WHEEL_BUDGET;
  host.addEventListener("wheel", e => {
    e.preventDefault();
    e.stopPropagation();
    const px = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1);  // lines / pages -> px
    wheelZoom += px * WHEEL_RATE * (e.ctrlKey ? 4 : 1);   // ctrlKey = trackpad pinch: small deltas
  }, { passive: false, capture: true });
  function applyWheelZoom() {
    wheelBudget = Math.min(WHEEL_BUDGET, wheelBudget + WHEEL_REFILL);
    if (!wheelZoom) return;
    const step = THREE.MathUtils.clamp(wheelZoom, -wheelBudget, wheelBudget);
    wheelBudget -= Math.abs(step);
    wheelZoom = 0;
    const offset = camera.position.clone().sub(controls.target);
    const dist = THREE.MathUtils.clamp(offset.length() * Math.exp(step), controls.minDistance, controls.maxDistance);
    camera.position.copy(controls.target).add(offset.setLength(dist));
  }

  scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x2a2118, 0.9));
  const key = new THREE.DirectionalLight(0xffffff, 2.2);
  key.position.set(-140, 260, 160);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  Object.assign(key.shadow.camera, { left: -260, right: 260, top: 260, bottom: -260, near: 10, far: 900 });
  key.shadow.bias = -0.0004;
  scene.add(key);
  const rimLight = new THREE.DirectionalLight(0xffc98a, 0.7);
  rimLight.position.set(200, 80, -220);
  scene.add(rimLight);

  // Textured PEI build plate.
  const tex = (() => {
    const c = document.createElement("canvas");
    c.width = c.height = 512;
    const x = c.getContext("2d");
    x.fillStyle = "#2a2620"; x.fillRect(0, 0, 512, 512);
    for (let i = 0; i < 60000; i++) {
      const l = 15 + Math.random() * 14;
      x.fillStyle = `hsl(38 ${16 + Math.random() * 14}% ${l}% / .55)`;
      x.fillRect(Math.random() * 512, Math.random() * 512, 1, 1);
    }
    const t = new THREE.CanvasTexture(c);
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(9, 9);
    t.colorSpace = THREE.SRGBColorSpace;
    return t;
  })();
  const bed = new THREE.Mesh(new THREE.CircleGeometry(900, 96),
    new THREE.MeshStandardMaterial({ map: tex, roughness: 0.92, metalness: 0.15 }));
  bed.rotation.x = -Math.PI / 2;
  bed.receiveShadow = true;
  scene.add(bed);
  const grid = new THREE.GridHelper(1200, 48, 0x4a4436, 0x34302a);
  grid.position.y = 0.05;
  grid.material.transparent = true;
  grid.material.opacity = 0.35;
  scene.add(grid);
  scene.fog = new THREE.Fog(0x0e1012, 700, 1700);

  const mat1 = new THREE.MeshStandardMaterial({ color: 0x232f3e, roughness: 0.55, metalness: 0.02 });
  const mat2 = new THREE.MeshStandardMaterial({ color: 0xff9900, roughness: 0.5, metalness: 0.02 });
  const mat3 = new THREE.MeshStandardMaterial({ color: 0xff9900, roughness: 0.5, metalness: 0.02 });
  const group = new THREE.Group();
  group.rotation.x = -Math.PI / 2; // STL is Z-up
  scene.add(group);
  const loader = new STLLoader();
  let geoms = null, layout = "single", flat = 100, cells = 1, span1 = 1.25, first = true;

  function volume(geo) {
    const p = geo.attributes.position.array;
    let v = 0;
    for (let i = 0; i < p.length; i += 9) {
      v += (p[i] * (p[i + 4] * p[i + 8] - p[i + 5] * p[i + 7])
          - p[i + 1] * (p[i + 3] * p[i + 8] - p[i + 5] * p[i + 6])
          + p[i + 2] * (p[i + 3] * p[i + 7] - p[i + 4] * p[i + 6])) / 6;
    }
    return Math.abs(v);
  }

  function place() {
    group.children.slice().forEach(m => group.remove(m));
    if (!geoms) return;
    const offsets = layout === "cluster" && cells === 1
      ? [[0, 0], [flat * Math.cos(Math.PI / 6), flat * Math.sin(Math.PI / 6)], [0, flat]]
      : [[0, 0]];
    const cx = offsets.reduce((a, o) => a + o[0], 0) / offsets.length;
    const cy = offsets.reduce((a, o) => a + o[1], 0) / offsets.length;
    for (const [dx, dy] of offsets) {
      for (const [g, m] of [[geoms[0], mat1], [geoms[1], mat2], [geoms[2], mat3]]) {
        if (!g) continue;
        const mesh = new THREE.Mesh(g, m);
        mesh.position.set(dx - cx, dy - cy, 0);
        mesh.castShadow = mesh.receiveShadow = true;
        group.add(mesh);
      }
    }
  }

  function frame(cam) {
    // span1: the single tile's largest side over its flat size (1.25 for a hexagon + tabs).
    const span = (layout === "cluster" && cells === 1 ? 2.1 : span1) * flat;
    const tv = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    const fit = Math.min(tv, tv * camera.aspect); // the tighter of vertical / horizontal
    const d = span / (2 * fit) * 1.45;
    if (cam === "top") camera.position.set(0, d * 1.05, 0.01);
    else camera.position.set(-d * 0.38, d * 0.72, d * 0.62);
    controls.target.set(0, 0, 0);
    controls.update();
  }

  function resize() {
    const { clientWidth: w, clientHeight: h } = host;
    renderer.setSize(w, h, false);
    camera.aspect = w / Math.max(h, 1);
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(() => { resize(); if (geoms) frame(state.cam); }).observe(host);
  resize();

  let spin = 0;
  renderer.domElement.addEventListener("pointerdown", () => { spin = -1; });
  (function loop() {
    requestAnimationFrame(loop);
    if (spin >= 0 && geoms && state.cam === "angle" && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      group.rotation.z += 0.0018; // gentle turntable until the user grabs it
    }
    applyWheelZoom();
    controls.update();
    renderer.render(scene, camera);
  })();

  return {
    show(buf1, buf2, buf3, nCells = 1) {
      const gs = [buf1, buf2, buf3].filter(Boolean).map(buf => loader.parse(buf));
      geoms?.forEach(g => g.dispose());
      geoms = gs;
      const bb = new THREE.Box3();
      for (const g of gs) { g.computeBoundingBox(); bb.union(g.boundingBox); }
      const x = bb.max.x - bb.min.x, y = bb.max.y - bb.min.y;
      // Big tiles: centre the view on the tile and frame its whole footprint.
      const reframe = first || nCells !== cells;
      flat = params.flat;
      cells = nCells;
      span1 = cells === 1 ? 1.25 : 1.12 * Math.max(x, y) / flat;
      if (cells > 1) for (const g of gs) g.translate(-(bb.max.x + bb.min.x) / 2, -(bb.max.y + bb.min.y) / 2, 0);
      place();
      if (reframe) { frame(state.cam); first = false; }
      return { x, y, z: bb.max.z - bb.min.z, v: gs.map(volume) };
    },
    setColours(c1, c2, c3) { mat1.color.set(c1); mat2.color.set(c2); mat3.color.set(c3); },
    setLayout(l) { layout = l; place(); frame(state.cam); },
    setCam(c) { if (c === "top") group.rotation.z = 0; frame(c); },
  };
})();

/* ───────────────────────── wiring ───────────────────────── */
for (const b of document.querySelectorAll("[data-style]")) b.onclick = () => {
  state.style = b.dataset.style;
  updateStyleUi();
  onParamsChanged();
};
for (const b of document.querySelectorAll("[data-layout]")) b.onclick = () => {
  state.layout = b.dataset.layout;
  document.querySelectorAll("[data-layout]").forEach(x => x.classList.toggle("on", x === b));
  viewer.setLayout(state.layout);
};
for (const b of document.querySelectorAll("[data-cam]")) b.onclick = () => {
  state.cam = b.dataset.cam;
  document.querySelectorAll("[data-cam]").forEach(x => x.classList.toggle("on", x === b));
  viewer.setCam(state.cam);
};
$("#lh").onchange = e => { state.lh = +e.target.value; renderPause(); };
$("#flh").onchange = e => { state.flh = +e.target.value; renderPause(); };
$("#search").oninput = e => { state.query = e.target.value; renderList(); };
addEventListener("keydown", e => {
  if (e.key === "/" && document.activeElement?.tagName !== "INPUT") { e.preventDefault(); $("#search").focus(); }
});

/* ───────────────────────── standard tile lock ───────────────────────── */
function isStandard() {
  return state.style === "skeleton" && SLIDERS.every(s => params[s.key] === s.def);
}

function setCustom(on) {
  state.custom = on;
  if (!on) {
    state.style = "skeleton";
    for (const s of SLIDERS) params[s.key] = s.def;
    document.querySelectorAll(".slider").forEach(el => el._sync?.());
    updateStyleUi();
    onParamsChanged();
  }
  renderLock();
}

function renderLock() {
  $("#shape").disabled = !state.custom;
  const bar = $("#lockbar");
  bar.classList.toggle("custom", state.custom);
  bar.querySelector("b").textContent = state.custom ? "Custom tile" : "Standard tile";
  bar.querySelector("p span").textContent = state.custom
    ? "Not the call-to-builders tile — it won't match the wall."
    : "Locked so every tile on the wall matches.";
  $("#lock-toggle").textContent = state.custom ? "Back to standard" : "Customize";
}

$("#lock-toggle").onclick = () => {
  if (state.custom) return setCustom(false);
  const dlg = $("#custom-dialog");
  dlg.returnValue = "";
  dlg.showModal();
};
$("#custom-dialog").addEventListener("close", e => {
  if (e.target.returnValue === "custom") setCustom(true);
});

/* ───────────────────────── call to builders ───────────────────────── */
const MINE_KEY = "hex-tile-entries";
const ME_KEY = "hex-tile-me";
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};
let mine = store.get(MINE_KEY, []); // [{id, token, service, role}]

// Recovery link from the organiser: /#recover=<id>.<token>[,<id>.<token>...]
// Read once at startup; it's in the fragment so it never reaches the server or its logs.
const recovered = (() => {
  const m = location.hash.match(/recover=([\w.,-]+)/);
  if (!m) return [];
  history.replaceState(null, "", location.pathname + location.search);
  return m[1].split(",").map(p => p.split(".")).filter(p => p.length === 2 && p[0] && p[1]);
})();

// Bind recovered entries to this browser, now that the board says which service each is for.
function adoptRecovered() {
  const adopted = [];
  for (const [id, token] of recovered) {
    for (const [service, b] of Object.entries(state.board.services)) {
      const role = b.owner?.id === id ? "owner" : b.builders.some(x => x.id === id) ? "builder" : null;
      if (!role) continue;
      mine = mine.filter(m => m.id !== id);
      mine.push({ id, token, service, role });
      adopted.push(service);
    }
  }
  if (adopted.length) store.set(MINE_KEY, mine);
  recovered.length = 0;
  return adopted;
}

function info(id) { return state.board.services[id]; }

function matchesFilter(id) {
  const b = info(id);
  switch (state.filter) {
    case "open": return !b?.owner;
    case "claimed": return !!b?.owner;
    case "printed": return !!b?.printed;
    default: return true;
  }
}

function decorate(el, id) {
  el.querySelector(".badge")?.remove();
  el.querySelector(".crowd")?.remove();
  const b = info(id);
  if (!b) return;
  if (b.printed || b.owner) {
    const badge = document.createElement("i");
    const printed = b.printed > 0;
    badge.className = `badge ${printed ? "printed" : "claimed"}`;
    badge.textContent = printed ? "✓" : "●";
    badge.title = printed ? `${b.printed} printed` : `claimed by ${b.owner.name}`;
    el.prepend(badge);
  }
  const people = (b.owner ? 1 : 0) + b.builders.length;
  if (people > 1) {
    const c = document.createElement("i");
    c.className = "crowd";
    c.textContent = `×${people}`;
    el.append(c);
  }
}

function renderDrive() {
  const t = state.board.totals;
  if (!t.services) return;
  $("#drive-count").textContent = `${t.claimed} / ${t.services}`;
  $("#drive-claimed").style.width = `${(t.claimed / t.services) * 100}%`;
  $("#drive-printed").style.width = `${(t.printed_services / t.services) * 100}%`;
  $("#drive-claimed-n").textContent = t.claimed;
  $("#drive-printed-n").textContent = t.printed_services;
  $("#drive-builders").textContent = t.builders ? `${t.builders} builder${t.builders === 1 ? "" : "s"}` : "";
  renderLeaders();
}

const LEADERS_OPEN_KEY = "hex-tile-leaders-open";
function renderLeaders() {
  const box = $("#leaders");
  const leaders = state.board.leaders || [];
  box.hidden = !leaders.length;
  if (!leaders.length) return;
  if (!box.dataset.init) {  // remember whether it was left open
    box.dataset.init = "1";
    box.open = !!store.get(LEADERS_OPEN_KEY, false);
    box.addEventListener("toggle", () => store.set(LEADERS_OPEN_KEY, box.open));
  }
  const myName = (store.get(ME_KEY, {}).name || "").toLocaleLowerCase();
  const most = Math.max(1, ...leaders.map(l => l.printed + l.printing));
  let rank = 0, prev = null;
  $("#leaders-list").innerHTML = leaders.map((l, i) => {
    const key = `${l.printed}/${l.printing}`;
    if (key !== prev) { rank = i + 1; prev = key; }   // ties share a rank
    const me = myName && l.name.toLocaleLowerCase() === myName;
    return `<li class="${rank <= 3 ? `top r${rank}` : ""}${me ? " me" : ""}">
      <span class="rk">${rank}</span>
      <span class="nm">${esc(l.name)}${me ? " <small>you</small>" : ""}</span>
      <span class="ct"><b>${l.printed}</b> printed${l.printing ? ` <em>+${l.printing}</em>` : ""}</span>
      <i class="lb" aria-hidden="true"><i style="width:${(l.printed / most) * 100}%"></i><i class="p" style="width:${((l.printed + l.printing) / most) * 100}%"></i></i>
    </li>`;
  }).join("");
}

function esc(str) {
  const d = document.createElement("span");
  d.textContent = str;
  return d.innerHTML;
}

function myEntriesFor(id) { return mine.filter(m => m.service === id); }

// The board's row for one of my entries (null if the board doesn't list it yet / any more).
function boardRow(entry) {
  const b = info(entry.service);
  if (!b) return null;
  return b.owner?.id === entry.id ? b.owner : b.builders.find(x => x.id === entry.id) || null;
}

/* My prints: every entry this browser holds a token for. */
function renderMine() {
  const box = $("#mine");
  const rows = mine.map(m => ({ m, row: boardRow(m), s: state.byId[m.service] })).filter(x => x.row && x.s);
  box.hidden = !rows.length;
  if (!rows.length) return;
  // Still printing first, then by name.
  rows.sort((a, b) => (a.row.status === "printed") - (b.row.status === "printed") || a.s.name.localeCompare(b.s.name));
  const done = rows.filter(x => x.row.status === "printed").length;
  $("#mine-count").textContent = `${done} / ${rows.length} printed`;
  $("#mine-list").innerHTML = rows.map(({ m, row, s }) => {
    const owner = info(m.service).owner?.id === m.id;
    const on = state.service?.id === s.id ? " on" : "";
    return `<li class="${row.status}${on}">
      <button type="button" class="mine-svc" data-open="${esc(s.id)}" title="Open ${esc(s.name)}">
        <img src="/api/icons/${encodeURIComponent(s.id)}.svg" alt="" width="26" height="26" loading="lazy">
        <span><b>${esc(s.name)}</b><small>${owner ? "your claim" : "joined"}</small></span>
      </button>
      ${row.status === "printed"
        ? `<span class="done" title="Printed">✓ printed</span>`
        : `<button type="button" class="mark" data-mark="${esc(m.id)}">Mark printed</button>`}
    </li>`;
  }).join("");
  for (const b of box.querySelectorAll("[data-open]")) b.onclick = () => selectService(b.dataset.open);
  for (const b of box.querySelectorAll("[data-mark]")) b.onclick = () => {
    b.disabled = true;
    b.textContent = "Saving…";
    setStatus(mine.find(m => m.id === b.dataset.mark), "printed");
  };
}

// A link that hands these entries to another browser, same format as the organiser's
// recovery links. The tokens sit in the fragment, so they never reach the server or logs.
$("#mine-link").onclick = async () => {
  const held = mine.filter(m => boardRow(m));
  const url = `${location.origin}/#recover=${held.map(m => `${m.id}.${m.token}`).join(",")}`;
  const note = $("#mine-note");
  try {
    await navigator.clipboard.writeText(url);
    note.textContent = "Link copied. Open it on your other device. Anyone with it can update these entries, so keep it to yourself.";
  } catch {
    note.innerHTML = `Copy this link to your other device (keep it private):<input readonly value="${esc(url)}">`;
    note.querySelector("input").select();
  }
};

function renderCrew() {
  const el = $("#crew");
  const s = state.service;
  if (!s) { el.hidden = true; return; }
  el.hidden = false;
  const b = info(s.id) || { owner: null, builders: [], printing: 0, printed: 0 };
  const mineHere = myEntriesFor(s.id);
  const myIds = new Set(mineHere.map(m => m.id));
  const row = id => b.owner?.id === id ? b.owner : b.builders.find(x => x.id === id);
  // Prefer your claim, then any entry of yours the board actually lists.
  const me = mineHere.find(m => b.owner?.id === m.id) || mineHere.find(m => row(m.id));
  const meRow = me && row(me.id);

  let head;
  if (!b.owner) {
    head = `<div class="state"><span class="pip"></span><p><b>Up for grabs</b>
      <small>${b.builders.length ? `${b.builders.length} printing it, nobody has claimed it` : "Nobody has claimed this one yet"}</small></p></div>`;
  } else {
    const o = b.owner;
    head = `<div class="state"><span class="pip ${o.status}"></span><p>Claimed by <b>${esc(o.name)}</b>${myIds.has(o.id) ? " (you)" : ""}
      <small>${o.status === "printed" ? "printed ✓" : "printing"}${b.builders.length ? ` · +${b.builders.length} more builder${b.builders.length === 1 ? "" : "s"}` : ""}</small></p></div>`;
  }
  const list = b.builders.length
    ? `<ul>${b.builders.map(x => `<li class="${x.status}${myIds.has(x.id) ? " me" : ""}">${esc(x.name)}${x.status === "printed" ? " ✓" : ""}</li>`).join("")}</ul>`
    : "";

  let actions = "";
  if (meRow) {
    const role = b.owner?.id === me.id ? "claim" : "build";
    actions = `<div class="you">You're ${meRow.status === "printed" ? "done — <b>printed</b>" : `<b>printing</b> this (${role === "claim" ? "your claim" : "joined"})`}.</div>
      <div class="actions">
        ${meRow.status === "printing" ? `<button class="primary" data-act="printed">Mark as printed</button>` : `<button data-act="printing">Not printed yet</button>`}
        <button class="quiet" data-act="withdraw">${role === "claim" ? "Release claim" : "Withdraw"}</button>
      </div>`;
  } else if (!b.owner) {
    actions = `<div class="actions"><button class="primary" data-act="claim">Claim this tile</button>
      <button data-act="build">Just print one</button></div>`;
  } else {
    actions = `<div class="actions"><button class="primary" data-act="build">I'll print one too</button></div>`;
  }
  el.innerHTML = head + list + actions;

  for (const btn of el.querySelectorAll("[data-act]")) {
    const act = btn.dataset.act;
    btn.onclick = () => {
      if (act === "claim") return openClaim("owner");
      if (act === "build") return openClaim("builder");
      if (act === "printed" || act === "printing") return setStatus(me, act);
      if (act === "withdraw") {
        // two-step instead of a browser confirm()
        if (btn.dataset.armed) return withdraw(me);
        btn.dataset.armed = "1";
        btn.textContent = "Tap again to confirm";
        setTimeout(() => { if (btn.isConnected) { delete btn.dataset.armed; renderCrew(); } }, 4000);
      }
    };
  }
}

async function loadBoard(fresh = false) {
  try {
    const r = await fetch(fresh ? `/api/board?fresh=${Date.now()}` : "/api/board", { cache: "no-store" });
    if (!r.ok) return;
    state.board = await r.json();
  } catch { return; }
  // Local entries are never dropped because the board doesn't list them: the board
  // can be a few seconds stale, and dropping the token would lose the entry for good.
  // They're only forgotten when the server says the entry is gone (see forget()).
  renderDrive();
  if (state.filter !== "all") renderList();
  else for (const el of listEl.querySelectorAll(".svc")) decorate(el, el.dataset.id);
  renderCrew();
  renderMine();
}

let claimRole = "owner";
function openClaim(role) {
  claimRole = role;
  const s = state.service;
  const dlg = $("#claim-dialog");
  const form = $("#claim-form");
  const me = store.get(ME_KEY, {});
  form.name.value = me.name || "";
  form.contact.value = me.contact || "";
  form.status.value = "printing";
  $("#cd-error").textContent = "";
  $("#cd-eyebrow").textContent = role === "owner" ? "Claim" : "Join the build";
  $("#cd-title").textContent = role === "owner" ? `Claim ${s.name}` : `Print ${s.name} too`;
  $("#cd-lead").textContent = role === "owner"
    ? "One claim per service — it tells everyone this tile is covered."
    : "Anyone can print a service. You'll be listed as a builder.";
  $("#cd-submit").textContent = role === "owner" ? "Claim it" : "Count me in";
  dlg.showModal();
  (form.name.value ? form.querySelector("[name=status]") : form.name).focus();
}

$("#cd-cancel").onclick = () => $("#claim-dialog").close();
$("#claim-form").addEventListener("submit", async e => {
  e.preventDefault();
  const form = e.target;
  const body = { name: form.name.value.trim(), contact: form.contact.value.trim(), status: form.status.value };
  if (!body.name) { $("#cd-error").textContent = "Add a name so people know who's on it."; return; }
  const btn = $("#cd-submit");
  btn.disabled = true;
  try {
    const id = encodeURIComponent(state.service.id);
    const url = claimRole === "owner" ? `/api/services/${id}/claim` : `/api/services/${id}/builders`;
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await r.json().catch(() => ({}));
    if (r.status === 409) {
      // Someone beat us to the claim: offer to join instead.
      $("#cd-error").textContent = data.detail || "Someone just claimed this one.";
      claimRole = "builder";
      $("#cd-submit").textContent = "Print one too";
      loadBoard(true);
      return;
    }
    if (!r.ok) {
      const d = data.detail;
      $("#cd-error").textContent = Array.isArray(d) ? d.map(x => x.msg).join("; ") : d || "Something went wrong.";
      return;
    }
    mine.push({ id: data.id, token: data.token, service: data.service, role: data.role });
    store.set(MINE_KEY, mine);
    store.set(ME_KEY, { name: body.name, contact: body.contact });
    $("#claim-dialog").close();
    await loadBoard(true);
  } catch {
    $("#cd-error").textContent = "Couldn't reach the server. Try again.";
  } finally {
    btn.disabled = false;
  }
});

async function setStatus(entry, status) {
  const r = await fetch(`/api/entries/${entry.id}`, {
    method: "PATCH", headers: { "Content-Type": "application/json", "X-Entry-Token": entry.token },
    body: JSON.stringify({ status }),
  }).catch(() => null);
  if (r?.status === 404) forget(entry);
  else if (!r?.ok) setStatus_err();
  loadBoard(true);
}
async function withdraw(entry) {
  const r = await fetch(`/api/entries/${entry.id}`, { method: "DELETE", headers: { "X-Entry-Token": entry.token } }).catch(() => null);
  if (r?.ok || r?.status === 404) forget(entry);
  else setStatus_err();
  loadBoard(true);
}
function forget(entry) {
  mine = mine.filter(m => m.id !== entry.id);
  store.set(MINE_KEY, mine);
}
function setStatus_err() { setStatus_ui("err", "Couldn't update — try again"); }

for (const b of document.querySelectorAll("[data-filter]")) b.onclick = () => {
  state.filter = b.dataset.filter;
  document.querySelectorAll("[data-filter]").forEach(x => x.classList.toggle("on", x === b));
  renderList();
};

(async function init() {
  const wanted = readUrl();
  renderSliders();
  renderLock();
  onParamsChanged(); // apply slider limits to values that came from the URL
  swatchRow($("#sw1"), "f1");
  swatchRow($("#sw2"), "f2");
  swatchRow($("#sw3"), "f3");
  renderPause();
  try {
    state.services = await (await fetch("/api/services")).json();
  } catch {
    setStatus_ui("err", "Couldn't load services");
    return;
  }
  for (const s of state.services) s.keys = searchKeys(s);
  state.byId = Object.fromEntries(state.services.map(s => [s.id, s]));
  renderCategories();
  await loadBoard(recovered.length > 0);
  const adopted = adoptRecovered();
  renderList();
  const first = adopted.find(id => state.byId[id]);
  selectService(first || (state.byId[wanted] ? wanted : "Amazon-Bedrock-AgentCore"));
  if (adopted.length) {
    state.notice = { until: Date.now() + 15000,
      text: `Recovered ${adopted.length} entr${adopted.length === 1 ? "y" : "ies"} — you can update ${adopted.length === 1 ? "it" : "them"} again` };
    setStatus_ui("", state.notice.text);
  }
  setInterval(() => { if (!document.hidden) loadBoard(); }, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadBoard(); });
})();

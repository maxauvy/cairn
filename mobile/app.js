/* Cairn mobile : lecteur en lecture seule d'un export Cairn (python3 cairn.py export, ou « Sauvegarde et téléphone » dans le tableau de bord).
   L'export porte sous "view" le tableau de bord déjà calculé par le desktop (build() dans cairn.py) : rien n'est recalculé ici.
   Export chiffré (« Sauvegarde et téléphone » du tableau de bord) : gardé chiffré dans localStorage, déchiffré à l'ouverture avec la
   phrase de passe ; le contenu déchiffré ne vit que dans sessionStorage (effacé à la fermeture de l'onglet ou de l'app).
   Export en clair : gardé tel quel dans localStorage. La page ne fait aucune requête hors de son propre site. */
"use strict";
const STORE = "cairn.mobile.data", STORE_ENC = "cairn.mobile.enc", PREF = "cairn.mobile.";
const $ = s => document.querySelector(s);
const E = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const nf = (d) => new Intl.NumberFormat("fr-FR", {minimumFractionDigits: d, maximumFractionDigits: d});
let HIDE = localStorage.getItem(PREF + "hide") == "1";  // montants masqués (bouton œil)
const DOTS = "•••••";
const eur = (x, d = 0) => x == null ? "—" : (HIDE ? DOTS : nf(d).format(x)) + "\u00a0€";
const seur = (x, d = 0) => x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + (HIDE ? DOTS : nf(d).format(Math.abs(x))) + "\u00a0€";
/* Texte venu de l'export : ses montants sont masqués aussi. */
const txt = s => HIDE ? E(s).replace(/\d[\d\s\u00a0\u202f.,]*(?=\s?€)/g, DOTS + " ") : E(s);
const kfmt = v => HIDE ? DOTS : Math.abs(v) >= 1e6 ? nf(2).format(v / 1e6) + "\u00a0M€" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(v / 1000) + "\u00a0k€";
const pct = x => x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + nf(1).format(Math.abs(x * 100)) + " %";
const pct1 = x => x == null ? "—" : nf(1).format(x) + " %";
const qty = x => x == null ? "—" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 4}).format(x);
const sign = x => x == null ? "" : x > 0 ? "pos" : x < 0 ? "neg" : "";
const D = s => new Date(s + "T12:00");
const fdate = s => s ? D(s).toLocaleDateString("fr-FR", {day: "numeric", month: "short", year: "numeric"}) : "";
const fmonth = s => s ? new Date(s + "-15T12:00").toLocaleDateString("fr-FR", {month: "long", year: "numeric"}) : "";
const pc0 = x => x == null ? "—" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(x * 100) + " %";
const mois = d => d ? D(d).toLocaleDateString("fr-FR", {month: "long", year: "numeric"}) : "";
const pl = (n, w) => n + " " + w + (n > 1 ? "s" : "");
const entries = obj => Object.entries(obj || {}).filter(([, v]) => v > 0.5).sort((a, b) => b[1] - a[1]);
const pref = (k, d) => localStorage.getItem(PREF + k) ?? d;
const setPref = (k, v) => localStorage.setItem(PREF + k, v);
const DOWN = `<svg class="chev" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>`;
const CHEV = `<svg class="chev" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18l6-6-6-6"/></svg>`;

let DATA = null;  // {view, exported, file, loaded}
let O = null;     // DATA.view
let PENDING = null; // export chiffré qui vient d'être ouvert, pas encore déverrouillé : {text, file}

function toast(msg, ms = 3200) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove("on"), ms);
}

/* ---------------------------------------------------------------- chargement d'un export */
const ENC_FORMAT = "cairn-chiffre";
const readJSON = text => { try { return JSON.parse(text) } catch (e) { throw new Error("Ce fichier n'est pas un JSON lisible.") } };
function parseExport(j, name) {
  if (!j || typeof j !== "object" || !("accounts" in j)) throw new Error("Ce fichier n'est pas un export Cairn.");
  if (!["cairn-export", "patrimoine-export"].includes(j.format))
    throw new Error("C'est un fichier de saisie (seed), pas un export : importe-le dans Cairn sur l'ordinateur, puis exporte.");
  if (!j.view || !Array.isArray(j.view.accounts))
    throw new Error("Export créé par une version de Cairn antérieure à la version mobile : mets Cairn à jour sur l'ordinateur, puis exporte de nouveau.");
  return {view: j.view, exported: j.exported || j.view.today, file: name || "", loaded: new Date().toISOString()};
}

/* Même format que encryptExport() dans index.html : PBKDF2-SHA256 puis AES-256-GCM. */
const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
async function decryptExport(j, pass) {
  if (!(window.crypto && crypto.subtle)) throw new Error("Déchiffrement indisponible : ouvre la page en https.");
  if (j.version > 1 || j.kdf != "PBKDF2-SHA256" || j.cipher != "AES-256-GCM" || !(j.iterations > 0 && j.iterations <= 1e7))
    throw new Error("Chiffrement inconnu de cette page : recharge-la pour la mettre à jour.");
  const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(pass.normalize("NFC")), "PBKDF2", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey({name: "PBKDF2", hash: "SHA-256", salt: unb64(j.salt), iterations: j.iterations},
    base, {name: "AES-GCM", length: 256}, false, ["decrypt"]);
  try { return new TextDecoder().decode(await crypto.subtle.decrypt({name: "AES-GCM", iv: unb64(j.iv)}, key, unb64(j.data))) }
  catch (e) { throw new Error("Phrase de passe incorrecte.") }
}
const storedEnc = () => { try { return JSON.parse(localStorage.getItem(STORE_ENC) || "null") } catch (e) { return null } };

function show(d, encrypted) {
  DATA = d; O = d.view; BASE = null; PENDING = null;
  if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
  toast(`Données au ${fdate(O.today)} ${encrypted ? "déverrouillées" : "chargées"}`);
  if (location.hash && location.hash !== "#over") location.hash = "#over"; else route();
}

async function openFile(file) {
  if (!file) return;
  if ($("#menu").open) $("#menu").close();
  try {
    const text = await file.text(), j = readJSON(text);
    if (j && j.format == ENC_FORMAT) { PENDING = {text, file: file.name}; route(); return }
    const d = parseExport(j, file.name);
    try { localStorage.setItem(STORE, JSON.stringify(d)); localStorage.removeItem(STORE_ENC); sessionStorage.removeItem(STORE) }
    catch (e) { toast("Affiché, mais pas gardé : stockage du navigateur plein ou désactivé.") }
    show(d, false);
  } catch (e) { toast(e.message, 7000) }
}

async function unlock(pass) {
  const src = PENDING || storedEnc(); if (!src) return;
  const d = parseExport(readJSON(await decryptExport(readJSON(src.text), pass)), src.file);
  if (PENDING) {
    try { localStorage.setItem(STORE_ENC, JSON.stringify({text: src.text, file: src.file})); localStorage.removeItem(STORE) }
    catch (e) { toast("Affiché, mais pas gardé : stockage du navigateur plein ou désactivé.") }
  }
  try { sessionStorage.setItem(STORE, JSON.stringify(d)) } catch (e) {}
  show(d, true);
}

function lock() {
  sessionStorage.removeItem(STORE); DATA = O = BASE = null; $("#menu").close(); route(); toast("Verrouillé");
}

function restore() {
  for (const st of [sessionStorage, localStorage]) {
    try {
      const d = JSON.parse(st.getItem(STORE) || "null");
      if (d && d.view && Array.isArray(d.view.accounts)) { DATA = d; O = d.view; return }
    } catch (e) { st.removeItem(STORE) }
  }
}

function forget() {
  if (!confirm("Effacer les données Cairn de ce téléphone ? Le fichier d'origine n'est pas touché.")) return;
  localStorage.removeItem(STORE); localStorage.removeItem(STORE_ENC); sessionStorage.removeItem(STORE); PENDING = null;
  Object.keys(localStorage).filter(k => k.startsWith(PREF)).forEach(k => localStorage.removeItem(k));
  DATA = O = BASE = null; HIDE = false; $("#menu").close(); location.hash = ""; route(); toast("Données effacées");
}

/* ---------------------------------------------------------------- navigation
   Écrans : #over, #acc, #obj, #cal. Panneaux par-dessus : #acc/<id>, #obj/alloc, #obj/rep, #obj/tax, #obj/ret, #vers, #perf, #bilan, #alerts.
   Un panneau est une adresse : le geste retour du téléphone le ferme. */
const TABS = ["over", "acc", "obj", "cal"];
const SHEETS = {vers: ["over", versements], perf: ["over", perfSheet], alerts: ["over", alertSheet], "obj/alloc": ["obj", allocation], "obj/rep": ["obj", reperes], "obj/tax": ["obj", tax], "obj/ret": ["obj", retraite], bilan: ["over", bilan]};
let BASE = null;       // écran affiché sous un éventuel panneau
let fromBase = false;  // le panneau a été ouvert depuis un écran : le fermer revient en arrière

function route() {
  const h = decodeURIComponent(location.hash.slice(1)), [tab, arg] = [h.split("/")[0], h.split("/").slice(1).join("/")];
  const locked = !!PENDING || (!O && !!storedEnc()), has = !!O && !PENDING;
  $("#tabs").hidden = $("header").hidden = !has;
  if (!has) { BASE = null; hideSheet(true); $("#main").innerHTML = locked ? unlockScreen() : welcome(); locked ? bindUnlock() : bindWelcome(); return }
  const accId = tab == "acc" && arg ? arg : null, sh = accId != null ? ["acc"] : SHEETS[h];
  if (sh) {
    fromBase = !!BASE && !$("#sheet").open;
    if (!BASE) showBase(sh[0]);
    accId != null ? openSheet(accountPager(accId), "pages", () => bindPager(accId)) : openSheet(sh[1](), "", {vers: evoCharts, perf: indexChart, bilan: bindYear, "obj/ret": retChart}[h]);
  } else {
    hideSheet();
    const t = TABS.includes(tab) ? tab : "over";
    if (t != BASE) { showBase(t); window.scrollTo(0, 0) }
  }
}
function showBase(t) {
  BASE = t; stamp();
  document.querySelectorAll("#tabs a").forEach(a => a.dataset.t == t ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  $("#tabs").style.setProperty("--i", TABS.indexOf(t));
  $("#main").innerHTML = {over: overview, acc: accounts, obj: objectives, cal: calendar}[t]();
  if (t == "over") bindOverview(); else if (t == "obj") bindProjection();
}
/* Redessine tout sans bouger (montants masqués, largeur changée). */
function refresh() {
  if (!BASE) return;
  const y = window.scrollY, b = $("#sheetB"), sy = b.scrollTop;
  showBase(BASE); window.scrollTo(0, y);
  if ($("#sheet").open) { route(); b.scrollTop = sy }
}

function stamp() {
  const days = Math.round((Date.now() - D(O.today)) / 864e5);
  $("#stamp").innerHTML = `Données au ${E(fdate(O.today))}` + (days > 30 ? `<br><span class="warn">il y a ${days} jours</span>` : "");
  $("#bHide").setAttribute("aria-pressed", HIDE);
}

/* ---------------------------------------------------------------- panneaux glissants */
const still = matchMedia("(prefers-reduced-motion: reduce)");
function openSheet(html, cls, bind) {
  const s = $("#sheet"), b = $("#sheetB"), fresh = !s.open;
  clearTimeout(hideSheet.t); s.classList.remove("closing"); s.style.transform = "";
  s.className = cls; b.innerHTML = html; b.scrollTop = 0;
  const t = b.querySelector("h1,h2"); s.setAttribute("aria-label", t ? t.textContent : "Détail");
  if (fresh) { recede(); s.showModal() }
  if (bind) bind();
}
/* L'écran recule derrière le panneau (style.css) : autour du milieu de ce qui est visible, pas du milieu de la page. */
const recede = () => $("#main").style.transformOrigin = `50% ${scrollY + innerHeight * .3}px`;
function hideSheet(now) {
  const s = $("#sheet"); if (!s.open || s.classList.contains("closing")) return;
  const end = () => { s.close(); s.classList.remove("closing"); s.style.transform = ""; $("#sheetB").innerHTML = "" };
  clearTimeout(hideSheet.t);
  if (now || still.matches) return end();
  s.classList.add("closing"); hideSheet.t = setTimeout(end, 200);
}
function leaveSheet() {
  if (fromBase) history.back(); else location.replace("#" + (BASE || "over"));
}
/* Glisser la poignée vers le bas ferme le panneau. */
function dragToClose(el, handle, close) {
  let y0 = null;
  handle.onpointerdown = e => { if (e.target.closest("button")) return; y0 = e.clientY; handle.setPointerCapture(e.pointerId); el.style.transition = "none" };
  handle.onpointermove = e => { if (y0 != null) el.style.transform = `translateY(${Math.max(0, e.clientY - y0)}px)` };
  handle.onpointerup = handle.onpointercancel = e => {
    if (y0 == null) return;
    const far = e.type == "pointerup" && e.clientY - y0 > 90; y0 = null; el.style.transition = "";
    if (far) close(); else el.style.transform = "";
  };
}

/* ---------------------------------------------------------------- déverrouillage d'un export chiffré */
const HINT = "Celle choisie au moment de l'export.";
function unlockScreen() {
  /* Le cairn prend la hauteur laissée libre par le formulaire : il rapetisse sur un petit téléphone. */
  const base = Math.round(Math.min(240, Math.max(84, innerHeight - 590))), H = heights([10, 8.4, 5, 3.6, 2, .8], base, base * 1.08, base * .07); let y = 0;
  const pile = H.map((h, i) => { const w = h * ASP[i], s = stone(i, w, `left:${base / 2 - w / 2}px;bottom:${y}px;transform:rotate(${TILT[i]}deg)`); y += h * .85; return s }).join("");
  return `<div class="gate floor"><div class="top">
  <h1>Cairn</h1>
  <p class="lead">${PENDING ? `Nouvel export à déverrouiller<small class="mut">${E(PENDING.file)}</small>` : "Ton suivi de patrimoine est verrouillé"}</p>
  <form id="fUnlock">
    <input type="text" name="username" value="Cairn" autocomplete="username" hidden>
    <label for="uP">Phrase de passe</label>
    <input type="password" id="uP" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" aria-describedby="uH" required>
    <small class="mut" id="uH" role="status">${HINT}</small>
    <button class="btn p" id="uOk" type="submit">Déverrouiller</button>
  </form>
  ${PENDING ? `<button class="btn quiet" type="button" id="uCancel">Annuler</button>`
    : `<label class="btn quiet file">Ouvrir un autre export<input type="file" accept=".json,application/json" id="fOpen"></label>`}
  <p class="note">Tes données restent sur ce téléphone, chiffrées.</p></div>
  <div class="land"><div class="pile" aria-hidden="true" style="width:${base}px;height:${Math.ceil(y + 6)}px"><i></i>${pile}</div>
  ${PENDING ? "" : `<button class="btn danger" type="button" id="uForget">Effacer les données de ce téléphone</button>`}</div></div>`;
}
function bindUnlock() {
  const f = $("#fUnlock"), b = $("#uOk"), i = $("#uP"), h = $("#uH");
  /* L'erreur prend la place de l'aide, sous le champ : en bas de l'écran, le clavier la cacherait. */
  const say = err => { h.textContent = err || HINT; h.className = err ? "neg" : "mut"; i.setAttribute("aria-invalid", !!err) };
  i.oninput = () => { if (h.className == "neg") say() };
  f.onsubmit = async e => {
    e.preventDefault(); const p = $("#uP").value.trim(); if (!p) return;
    b.disabled = true; b.textContent = "Déchiffrement…";
    try { await unlock(p) }
    catch (err) { say(err.message); b.disabled = false; b.textContent = "Déverrouiller"; $("#uP").select() }
  };
  if ($("#uCancel")) $("#uCancel").onclick = () => { PENDING = null; restore(); route() };
  if ($("#fOpen")) $("#fOpen").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
  if ($("#uForget")) $("#uForget").onclick = forget;
  setTimeout(() => $("#uP") && $("#uP").focus(), 50);
}

/* ---------------------------------------------------------------- accueil (aucune donnée) */
/* L'astuce d'installation vient avant l'ouverture du fichier : sur iPhone, l'app installée ne voit pas les données ouvertes dans Safari. */
const installed = navigator.standalone || matchMedia("(display-mode: standalone)").matches;
function welcome() {
  const lie = [[0, 150, 6, 2, -2], [1, 120, 212, 10, 3], [2, 78, 132, 46, -4], [4, 52, 242, 56, 5], [3, 84, 40, 56, 2], [5, 34, 194, 68, -6]];
  return `<div class="gate floor" id="drop"><div class="top">
  <h1>Cairn</h1>
  <p class="lead">Ton patrimoine, dans la poche</p>
  <ol>
    <li>Sur l'ordinateur, dans Cairn : « Sauvegarde et téléphone ».</li>
    <li>Envoie le fichier ici, par AirDrop ou iCloud Drive.</li>
    <li>Ouvre-le et saisis ta phrase de passe.</li>
  </ol>
  <label class="btn p file">Ouvrir un export Cairn<input type="file" accept=".json,application/json" id="fOpen"></label>
  <p class="note">Le fichier reste sur ce téléphone, il n'est envoyé nulle part.</p>
  ${installed ? "" : `<p class="note">Pour l'avoir comme une app, même hors connexion : d'abord Partager, puis « Sur l'écran d'accueil ».</p>`}</div>
  <div class="land"><div class="lie" aria-hidden="true">${lie.map(([i, w, x, y, r]) => `<i style="left:${x - 4}px;top:${y + w / ASP[i] - 7}px;width:${w + 8}px"></i>${stone(i, w, `left:${x}px;top:${y}px;transform:rotate(${r}deg)`)}`).join("")}</div></div></div>`;
}
function bindWelcome() {
  $("#fOpen").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
  const d = $("#drop");
  d.ondragover = e => { e.preventDefault(); d.classList.add("over") };
  d.ondragleave = () => d.classList.remove("over");
  d.ondrop = e => { e.preventDefault(); d.classList.remove("over"); openFile(e.dataTransfer.files[0]) };
}

/* ---------------------------------------------------------------- éléments communs */
const fig = (label, value, sub, cls = "mut", id = "") => `<div class="fig"${id ? ` id="${id}" aria-live="polite"` : ""}><h1>${label}</h1><div class="big${String(value).length > 11 ? " long" : ""}">${value}</div><div class="fs ${cls}">${sub}</div></div>`;
function setFig(id, label, value, sub, cls) {
  const f = $("#" + id); if (!f) return;
  f.children[0].textContent = label; f.children[1].textContent = value; f.children[1].classList.toggle("long", value.length > 11);
  f.children[2].textContent = sub; f.children[2].className = "fs " + cls;
}
const line = (l, r, sub = "", rs = "", rc = "mut", lc = "") => `<div class="line"><div><div class="t">${l}</div>${sub ? `<small>${sub}</small>` : ""}</div><div class="r"><div class="t ${lc}">${r}</div>${rs ? `<small class="${rc}">${rs}</small>` : ""}</div></div>`;
const note = t => t ? `<p class="note">${t}</p>` : "";
const go = (href, t, sub, cls = "mut") => `<a class="go" href="${href}"><span><span class="t">${t}</span><small class="${cls}">${sub}</small></span>${CHEV}</a>`;
const fold = (head, body, cls = "") => `<details class="fold ${cls}"><summary>${head}${DOWN}</summary><div class="in">${body}</div></details>`;
const seg = (name, opts, cur) => `<div class="cap">` + opts.map(([v, l]) => `<button type="button" class="opt" data-seg="${name}" data-v="${v}" aria-pressed="${v == cur}">${v == cur ? `<i class="pill"></i>` : ""}${l}</button>`).join("") + `</div>`;
/* La pastille glisse de l'ancien choix vers le nouveau ; draw() redessine la capsule. */
function glide(box, draw) {
  const at = () => { const p = box.querySelector(".pill"); return p && [p, p.getBoundingClientRect()] }, a = at(); draw(); const b = at();
  if (a && b && !still.matches) b[0].animate([{transform: `translateX(${a[1].left - b[1].left}px)`, width: a[1].width + "px"}, {transform: "none", width: b[1].width + "px"}], {duration: 280, easing: "cubic-bezier(.3,1.3,.5,1)"});
}
/* « dans 82 jours », compté depuis aujourd'hui et non depuis l'export */
function delay(date) {
  const n = Math.round((D(date) - new Date(new Date().toDateString() + " 12:00")) / 864e5), a = Math.abs(n);
  const t = a <= 365 ? pl(a, "jour") : pl(Math.floor(a / 365.25), "an");
  return !n ? "aujourd'hui" : n > 0 ? "dans " + t : "il y a " + t;
}

/* ---------------------------------------------------------------- pierres */
/* Six galets (mobile/galets/), réutilisés au-delà. ASP : largeur / hauteur ; surface d'une pierre proportionnelle au montant. */
const ASP = [2.76, 2.9, 2.4, 2.76, 2.22, 1.95], TILT = [0, -1.5, 2, -3, 3, -5], SHIFT = [0, .03, -.04, .02, -.02, .015];
const TONE = ["#5F7A70", "#A08860", "#73848F", "#97705F", "#7C7783", "#9B9B90"];
const stone = (i, w, st = "") => `<img src="galets/galet-${i % 6}.webp" alt="" draggable="false" style="width:${w.toFixed(1)}px;height:${(w / ASP[i % 6]).toFixed(1)}px;${st}">`;
/* Hauteurs des pierres : la première large de base, l'ensemble tient dans maxH, aucune sous min. */
function heights(vals, base, maxH, min) {
  const k = Math.sqrt(vals[0] || 1), raw = vals.map((v, i) => base / Math.sqrt(ASP[0] * ASP[i % 6]) * Math.sqrt(v) / k);
  let t = 1; const at = () => raw.map(h => Math.max(min, h * t));
  while (t > .25 && at().reduce((s, h) => s + h * .85, 0) > maxH) t -= .03;
  return at();
}
const byValue = () => [...O.accounts].sort((a, b) => b.value - a.value);
const accStone = id => { const i = byValue().findIndex(a => a.id == id); return i < 0 ? 5 : i };  // crédits : le rocher

function cairn(items, W) {
  const base = Math.min(208, W * .58), H = heights(items.map(x => x[1]), base, 244, 19), cx = base / 2;
  return `<div class="cairn" id="cairn"><div class="ground" style="width:${base + 32}px;left:-14px"></div>` + items.map(([name, v], i) => {
    const h = H[i], w = h * ASP[i % 6], x = cx + SHIFT[i % 6] * base;
    return `<button type="button" data-i="${i}" aria-pressed="false" aria-label="${E(name)}, ${eur(v)}" style="z-index:${i + 1};height:${(h * .85).toFixed(1)}px;padding-left:${base + 14}px">
      ${i ? `<i style="left:${x - w * .33}px;width:${w * .66}px"></i>` : ""}${stone(i, w, `left:${(x - w / 2).toFixed(1)}px;transform:rotate(${TILT[i % 6]}deg)`)}<span>${E(name)}</span></button>`;
  }).reverse().join("") + `</div>`;
}

/* Patrimoine net : le rocher est l'immobilier, enterré à hauteur de ce qui reste dû ; les placements sont posés dessus.
   Rocher et pierres sont à la même échelle : la surface suit le montant. */
function netScene(w, W) {
  const items = entries(O.by_class), vals = items.map(x => x[1]), k = Math.sqrt(Math.max(O.total, 1));
  const rw1 = Math.sqrt(w.property * ASP[5]), rh1 = rw1 / ASP[5], h1 = vals.map((v, i) => Math.sqrt(v / ASP[i % 6])), H1 = h1.reduce((s, h) => s + h * .85, 0), cw1 = Math.sqrt((vals[0] || 0) * ASP[0]);
  const t = Math.min(Math.min(300, W * .86) / rw1, 232 / (rh1 + H1), (W * .55) / (cw1 || 1)), rw = rw1 * t, rh = rh1 * t, cw = Math.max(20, cw1 * t);
  const bottom = 246, top = bottom - rh, own = Math.max(0, Math.min(1, (w.property - w.debt) / w.property)), gy = top + rh * own, cx = cw < 110 ? W / 2 - 5 : W * .34, small = rw < cw * 1.5, mid = small ? cx : W / 2;  // petit bien sous un grand cairn : rocher juste dessous
  let y = top + 8, pile = "";
  vals.forEach((v, i) => { const h = Math.max(4, h1[i] * t), sw = h * ASP[i % 6]; pile += stone(i, sw, `left:${(cx + SHIFT[i % 6] * cw - sw / 2).toFixed(1)}px;top:${(y - h).toFixed(1)}px;transform:rotate(${TILT[i % 6]}deg)`); y -= h * .85 });
  const lab = (st, a, b) => `<div class="lab" style="${st}">${a}<b>${b}</b></div>`, inRock = gy - top >= 46 && rw >= 170, mine = w.property - w.debt;
  return `<div class="scene" role="img" aria-label="${E(`Immobilier ${eur(w.property)}, crédits ${eur(w.debt)}, placements ${eur(O.total)}`)}">
    ${stone(5, rw, `left:${mid - rw / 2}px;top:${top}px`)}${pile}
    ${lab(`left:${cx + cw / 2 + 18}px;top:${Math.max(0, Math.min(top - 44, (top + y) / 2 - 20))}px`, "Placements", eur(O.total))}
    ${mine > 0 && (inRock || small || cw < 110) ? lab(!inRock && small ? `left:${cx + Math.max(rw, cw) / 2 + 18}px;top:${Math.min(top, gy - 44)}px` : inRock ? `left:0;right:0;text-align:center;top:${top + (gy - top) / 2 - 16}px;color:#1E2628` : `left:0;top:${Math.max(0, top - 44)}px`, w.debt ? "Immobilier à toi" : "Immobilier", eur(mine)) : ""}
    <div class="soil" style="top:${gy}px"></div>
    ${w.debt ? `<div class="lab${264 - gy < 50 ? " one" : ""}" style="left:0;right:0;text-align:center;top:${gy + (264 - gy) / 2 - (264 - gy < 50 ? 10 : 20)}px">Encore dû à la banque <b>${eur(w.debt)}</b></div>` : ""}</div>`;
}

/* ---------------------------------------------------------------- vue d'ensemble */
/* « À traiter » : mêmes règles et même ordre que todos() dans index.html (1 : à faire, 2 : bientôt, 3 : repère dépassé).
   Les parties absentes d'un export ancien sont sautées. */
/* Valeurs saisies à la main il y a plus de 90 jours : [nom, compte] (voir rvRows() et rvLate() dans index.html). */
function lateValues() {
  const old = d => !d || (D(O.today) - D(d)) / 864e5 > 90, meta = O.meta || {}, out = new Map();
  for (const a of O.accounts) {
    for (const p of a.positions) if (p.source != "auto" && p.price && p.qty) {
      const bal = p.price == 1;
      if (old(bal && meta[`releve:${a.id}:${p.asset}`] || p.price_date)) out.set(bal ? a.id + ":" + p.asset : p.asset, [p.name, a.id]);
    }
    if (["Livret", "Espèces"].includes(a.kind) && a.cash && old(meta[`releve:${a.id}:`] || ((a.flows || []).at(-1) || {}).date)) out.set("c:" + a.id, [a.name, a.id]);
  }
  return [...out.values()];
}
const names = (l, n = 3) => l.slice(0, n).map(E).join(", ") + (l.length > n ? ` et ${pl(l.length - n, "autre")}` : "");
/* cat : sujet, résumé dans l'accueil ; title et why : le point lui-même ; go : [adresse, bouton]. */
function alerts() {
  const L = [], add = (lvl, cat, title, why, go = []) => L.push({lvl, cat, title, why, href: go[0], l: go[1], i: L.length});
  /* le compte concerné s'il est seul et dans l'export, sinon else_ */
  const open = (ids, else_ = []) => { const u = [...new Set(ids)]; return u.length == 1 && O.accounts.some(a => a.id == u[0]) ? ["#acc/" + encodeURIComponent(u[0]), "Ouvrir le compte"] : else_ };
  const inc = O.incomplete || [], late = lateValues(), R = ["#obj/rep", "Voir les repères"];
  if (inc.length) add(1, "Compte à compléter", inc.length > 1 ? `${inc.length} comptes à compléter` : `${inc[0]} : compte à compléter`, `${inc.length > 1 ? names(inc) + " : pas" : "Pas"} encore inclus dans les plus-values.`,
    open(O.accounts.filter(a => inc.includes(a.name)).map(a => a.id), ["#acc", "Voir les comptes"]));
  if (late.length) add(2, "Relevés à saisir", late.length > 1 ? `${late.length} relevés à saisir` : "Un relevé à saisir", `${names(late.map(x => x[0]))} : valeur${late.length > 1 ? "s" : ""} de plus de 3 mois au moment de l'export.`, open(late.map(x => x[1])));
  const st = O.accounts.flatMap(a => a.positions.filter(p => p.stale).map(p => [p.name, a.id])), stale = [...new Set(st.map(x => x[0]))];
  if (stale.length) add(2, "Cours anciens", stale.length > 1 ? `${stale.length} cours automatiques à vérifier` : "Un cours automatique à vérifier", `${names(stale)} : cours de plus de 7 jours au moment de l'export.`, open(st.map(x => x[1])));
  (O.milestones || []).filter(m => (m.overdue || m.days <= 183) && (m.kind != "observation" || m.likely)).forEach(m => {
    const obs = m.kind == "observation", cal = ["#cal", "Voir le calendrier"];
    m.overdue ? add(1, "Échéance dépassée", `Échéance dépassée : ${m.title}`, `${E(m.account)}, le ${fdate(m.date)}. Mets à jour le compte d'après ton dernier relevé.`, open([m.account_id], cal))
      : add(2, obs ? "Rappel probable" : "Échéance proche", `${obs ? m.title.replace(/^Observation/, "Rappel probable") : m.title}, le ${fdate(m.date)}`,
        `${E(m.account)}, ${delay(m.date)}. ${txt(obs ? m.detail.replace(/^Rappel probable : (.)/, (_, c) => c.toUpperCase()) : m.detail)}`, cal);
  });
  const RA = O.rates;
  if (RA && RA.due) add(2, "Barème à vérifier", RA.due == "year" ? `Barème à vérifier pour ${RA.change.slice(0, 4)}` : "Livrets réglementés : taux et plafonds à vérifier",
    (RA.due == "year" ? `Impôts, plafonds et garanties ont été vérifiés le ${fdate(RA.checked)}.` : `Ils ont pu changer le ${fdate(RA.change)}.`) + " À contrôler sur l'ordinateur, page Fiscalité.");
  const old = ((O.wealth && O.wealth.properties) || []).filter(p => p.stale).map(p => p.name);
  if (old.length) add(3, "Immobilier", old.length > 1 ? `${old.length} biens à réestimer` : `${old[0]} : valeur à réestimer`, `${old.length > 1 ? names(old) + " : dernière" : "Dernière"} estimation il y a plus d'un an.`);
  const B = O.benchmarks;
  if (B) {
    const CE = B.ceilings, GA = B.guarantees, CO = B.concentration;
    CE.rows.filter(r => r.monthly > 0 && (r.full || r.when && (D(r.when) - D(O.today)) / 864e5 <= 183)).forEach(r =>
      add(r.full ? 1 : 2, r.full ? "Compte plein" : "Plafond proche", r.full ? `${r.name} est plein, mais reçoit encore des versements` : `${r.name} sera plein vers ${mois(r.when)}`,
        `${E(r.label)}, ${eur(r.cap)}. ${r.full ? `Réoriente les ${eur(r.monthly)} par mois.` : `Il reçoit ${eur(r.monthly)} par mois.`}`, open([r.id], R)));
    if (CE.pea_combined && CE.pea_combined.full) add(2, "Plafond atteint", "PEA et PEA-PME : plafond commun atteint", `Tes versements atteignent ${eur(CE.pea_combined.cap)}.`, R);
    if (GA.over.length) add(1, "Au-delà de la garantie", "Au-delà de la garantie en cas de faillite", `${GA.over.map(x => `${E(x.institution)} : ${eur(x.excess)} non couverts (${E(x.label)})`).join(", ")}.`, R);
    if (CO.lines.length) add(3, "Concentration", CO.lines.length > 1 ? `${CO.lines.length} lignes pèsent lourd dans tes placements` : `Une ligne pèse ${pc0(CO.lines[0].pct)} des placements`,
      `${CO.lines.length > 1 ? CO.lines.map(x => `${E(x.name)} (${pc0(x.pct)})`).join(", ") : E(CO.lines[0].name)}, pour un repère de ${pc0(CO.line_max)} au plus par ligne.`, R);
    if (CO.unlisted_over) add(3, "Non coté", `Le non coté pèse ${pc0(CO.unlisted)} des placements`, `Repère : ${pc0(CO.unlisted_max)} au plus.`, R);
  }
  const AL = O.allocation;
  if (AL && AL.out && AL.out.length) add(3, "Allocation", "Allocation hors tolérance", `${AL.rows.filter(r => r.out).map(r => `${E(r.cls)} ${pc0(r.pct)} pour ${pc0(r.target)} visés`).join(", ")}. Oriente tes prochains versements vers les classes en retard.`, ["#obj/alloc", "Voir l'allocation"]);
  return L.sort((a, b) => a.lvl - b.lvl || a.i - b.i);
}
function alertSheet() {
  const L = alerts(), n1 = L.filter(x => x.lvl == 1).length;
  return fig("À traiter", pl(L.length, "point"), n1 ? pl(n1, "urgent") : "Rien d'urgent", n1 ? "neg" : "mut") + L.map(x => `<section class="alert"><h2 class="${x.lvl == 1 ? "neg" : x.lvl == 2 ? "warn" : ""}">${txt(x.title)}</h2><p>${x.why}</p>${x.href ? `<a class="btn" href="${x.href}">${x.l}</a>` : ""}</section>`).join("");
}

const wealth = () => O.wealth && O.wealth.any ? O.wealth : null;  // absent d'un export plus ancien
const SPLITS = {cls: ["by_class", "Classes"], kind: ["by_kind", "Enveloppes"], avail: ["by_avail", "Dispo."]};
function homeState() {
  const w = wealth(), maxY = Math.max(0, Math.floor((((O.projection && O.projection.curve) || []).length - 1) / 12));
  let split = pref("split", w ? "net" : "cls"); if (!SPLITS[split] && !(split == "net" && w)) split = "cls";
  const hzs = [[0, "Passé"], [3, "3 ans"], [10, "10 ans"], [maxY, maxY + " ans"]].filter((o, i, a) => o[0] <= maxY && a.findIndex(x => x[0] == o[0]) == i && (o[0] || (O.history || []).length > 1));
  let hz = +pref("hz", 3); if (!hzs.some(o => o[0] == hz)) hz = hzs.length ? hzs[Math.min(1, hzs.length - 1)][0] : 0;
  return {w, split, hz, hzs, view: pref("view", "cairn") == "courbe" ? "courbe" : "cairn"};
}
/* Variation sur 30 jours environ : même phrase que sur le tableau de bord. Absente d'un export plus ancien. */
function month30() {
  const M = O.month, P = M && M.split, big = x => Math.abs(x) >= 1;
  if (!M || !(big(M.delta) || P && (big(P.gain) || big(P.deposits)))) return "";
  const parts = P ? [big(P.deposits) && `${P.deposits < 0 ? eur(-P.deposits) : seur(P.deposits)} ${P.deposits > 0 ? "versés" : "retirés"}`, `${big(P.gain) ? P.gain < 0 ? eur(-P.gain) : seur(P.gain) : eur(0)} de ${P.gain <= -1 ? "pertes" : "gains"}`,
    big(P.paid_out) && `${seur(-P.paid_out)} de revenus sortis`, big(P.other) && `${seur(P.other)} sur les livrets et autres comptes`].filter(Boolean).join(", ") : "versements compris";
  return `<p class="m30">${wealth() ? "Placements : " : ""}${seur(M.delta)} sur 30 jours${P ? " : " : ", "}${parts}</p>`;
}
function overview() {
  const S = homeState(), L = alerts(), n1 = L.filter(x => x.lvl == 1).length, T = O.tax, W = O.income, F = O.fees, C = perfOf(null);
  const st = (href, l, v, c = "") => { const b = `<small class="mut">${l}</small><span class="v ${c}">${v}</span>`; return href ? `<a href="${href}">${b}</a>` : `<div>${b}</div>` };
  const Y = yearNow();
  return fig("", "", "", "", "home") + month30() + `<div id="stage"></div><div class="opts" id="opts"></div>
  ${L.length ? `<a class="strip${n1 ? " todo" : ""}" href="#alerts"><span><b>${pl(L.length, "point")} à traiter</b><small>${n1 ? `${pl(n1, "urgent")} : ` : ""}${E([...new Set(L.map(x => x.cat.toLowerCase()))].slice(0, 2).join(", "))}</small></span>${CHEV}</a>` : ""}
  ${S.w ? realEstate(S.w) : ""}
  <div class="stats">
    ${st(evoPoints().P.length > 1 ? "#vers" : "", "Versé", O.tracked_invested ? eur(O.tracked_invested) : "—")}
    ${st("#obj/alloc", "Épargne programmée", O.monthly ? eur(O.monthly) + " / mois" : "—")}
    ${st("#perf", "Performance annualisée", pct(O.irr), sign(O.irr))}
    ${Y ? st("#bilan", Y.gain == null ? `Bilan ${Y.year}` : `Gains en ${Y.year}`, Y.gain == null ? "Voir" : seur(Y.gain), sign(Y.gain)) : ""}
    ${T && T.rows ? st("#obj/tax", "Net d'impôts", eur(T.net)) : ""}
    ${C ? st("#perf", "Par rapport à un Livret A", seur(C.livret.diff), sign(C.livret.diff)) : ""}
    ${F && F.base ? st("#perf", "Frais par an", eur(F.yearly)) : ""}
    ${W && W.total ? st("#perf", "Revenus sur 12 mois", eur(W.last12)) : ""}
  </div>${O.irr == null && O.tracked_invested ? note("La performance annualisée s'affiche quand la moitié du capital a plus d'un an.") : ""}`;
}
/* Biens et crédits : montants déjà ramenés à la quote-part par le desktop. */
function realEstate(w) {
  const part = o => o.share < 100 ? `, ta part ${qty(o.share)} %` : "";
  return `<div class="lines">` + w.properties.map(p => line(E(p.name), eur(p.mine), `${E(p.usage_label)}${part(p)}<br>estimé le ${fdate(p.value_date)}`, p.debt ? `net ${eur(p.net)}` : "")).join("") +
    w.loans.map(l => line(E(l.name), l.balance > 0 ? "−" + eur(l.balance) : "remboursé", `${qty(l.rate)} %${part(l)}<br>jusqu'au ${fdate(l.end)}`, l.monthly ? `${eur(l.monthly)} / mois` : "")).join("") + `</div>`;
}

const pose = {sel: null};  // pierre choisie
function homeFig() {
  const S = homeState(), g = O.tracked_gain;
  if (S.view == "cairn" && S.split == "net") return setFig("home", "Patrimoine net", eur(S.w.net), S.w.debt ? "Crédits déduits" : "Placements et immobilier", "mut");
  const items = S.view == "cairn" ? entries(O[SPLITS[S.split][0]]) : [], x = pose.sel == null ? null : items[pose.sel];
  if (x) return setFig("home", x[0], eur(x[1]), pct1(x[1] / (items.reduce((s, y) => s + y[1], 0) || 1) * 100) + (S.w ? " des placements" : " du patrimoine"), "mut");
  setFig("home", S.w ? "Placements" : "Patrimoine", eur(O.total), O.tracked_invested ? `${seur(g)}, soit ${pct(O.tracked_gain_pct)} sur le versé` : "", sign(g));
}
function stage() {
  const S = homeState(), box = $("#stage"), W = box.clientWidth || 350; pose.sel = null;
  const flip = (v, l, ic) => `<button type="button" class="flip" data-seg="view" data-v="${v}" aria-label="${l}">${ic}</button>`;
  if (S.view == "cairn") {
    const items = S.split == "net" ? [] : entries(O[SPLITS[S.split][0]]);
    box.innerHTML = S.split == "net" ? (S.w.property > 0 ? netScene(S.w, W) : cairn(entries(O.by_class), W)) : items.length ? cairn(items, W) : note("Rien à empiler : l'export ne contient aucun montant.");
    $("#opts").innerHTML = seg("split", [...(S.w ? [["net", "Net"]] : []), ...Object.entries(SPLITS).map(([k, v]) => [k, v[1]])], S.split) +
      flip("courbe", "Voir la courbe", `<svg viewBox="0 0 24 24" class="ic" aria-hidden="true"><path d="M3 18l6-6 4 3 8-9"/></svg>`);
    if (S.split != "net") bindCairn(items.length);
  } else {
    curve(box, S.hz, W);
    $("#opts").innerHTML = seg("hz", S.hzs, S.hz) + flip("cairn", "Voir le cairn", `<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor" aria-hidden="true"><rect x="3" y="16" width="18" height="5" rx="2.5"/><rect x="5.5" y="10" width="13" height="5" rx="2.5"/><rect x="8.5" y="4" width="7" height="5" rx="2.5"/></svg>`);
  }
  $("#opts").querySelectorAll("[data-seg]").forEach(b => b.onclick = () => {
    const {seg: s, v} = b.dataset; setPref(s, v); s == "view" ? stage() : glide($("#opts"), stage);
    const f = $(`#opts [data-seg="${s}"][data-v="${v}"]`) || $("#opts .flip"); f.focus({preventScroll: true});
  });
  homeFig();
}
function bindOverview() {
  stage();
  window.onresize = () => { clearTimeout(bindOverview.t); if (bindOverview.w != innerWidth) bindOverview.t = setTimeout(() => { bindOverview.w = innerWidth; refresh() }, 150) };
  bindOverview.w = innerWidth;
}
/* Toucher une pierre, ou glisser de côté pour passer de l'une à l'autre (les petites sont difficiles à viser). */
function bindCairn(n) {
  const c = $("#cairn"); if (!c || !n) return;
  let x0 = null, swiped = false;
  const pick = i => { pose.sel = i; c.classList.toggle("sel", i != null); c.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", +b.dataset.i === i)); homeFig() };
  c.onpointerdown = e => { x0 = e.clientX; swiped = false };
  c.onpointermove = e => { if (x0 == null || Math.abs(e.clientX - x0) < 38) return; const d = e.clientX > x0 ? 1 : n - 1; x0 = e.clientX; swiped = true; pick(pose.sel == null ? 0 : (pose.sel + d) % n) };
  c.onpointerup = c.onpointercancel = c.onpointerleave = () => x0 = null;
  c.onclick = e => { const b = e.target.closest("button"); if (swiped) { swiped = false; return } if (b) pick(+b.dataset.i === pose.sel ? null : +b.dataset.i) };
}

/* Suivi du doigt sur un graphique : show(x) pendant le geste, hide() après (un peu plus tard au doigt, le temps de lire). */
function scrub(el, show, hide) {
  let later;
  el.onpointerdown = el.onpointermove = e => { clearTimeout(later); show(e.clientX - el.getBoundingClientRect().left) };
  el.onpointerleave = e => { clearTimeout(later); if (e.pointerType == "mouse") hide(); else later = setTimeout(hide, 1800) };
  el.onpointercancel = () => { clearTimeout(later); hide() };
}
const nearest = (P, X, x) => P.reduce((k, p, i) => Math.abs(X(p) - x) < Math.abs(X(P[k]) - x) ? i : k, 0);
/* Graduations rondes entre lo et hi, n intervalles environ. */
function ticks(lo, hi, n) {
  const raw = (hi - lo) / n || 1, mag = 10 ** Math.floor(Math.log10(raw)), st = [1, 2, 2.5, 5, 10].map(k => k * mag).find(k => k >= raw), r = [];
  for (let v = Math.ceil(lo / st) * st; v <= hi + st / 1e6; v += st) r.push(v);
  return r;
}
const poly = (pts, attrs) => pts.length > 1 ? `<polyline fill="none" stroke-linejoin="round" stroke-linecap="round" ${attrs} points="${pts.map(p => p.map(v => v.toFixed(1)).join(",")).join(" ")}"/>` : "";
/* Tracé lissé (cubique monotone) : passe par chaque point sans jamais dépasser les valeurs réelles. back : parcouru à rebours, pour fermer une surface. */
function smooth(P, back) {
  const n = P.length, f = (...a) => a.map(v => v.toFixed(1)).join(" "); if (!n) return "";
  const s = P.slice(1).map((p, i) => (p[1] - P[i][1]) / ((p[0] - P[i][0]) || 1)), m = P.map((_, i) => !i ? s[0] || 0 : i == n - 1 ? s[n - 2] : s[i - 1] * s[i] <= 0 ? 0 : 2 * s[i - 1] * s[i] / (s[i - 1] + s[i]));
  const seg = P.slice(1).map((b, i) => { const a = P[i], k = (b[0] - a[0]) / 3, c = [a[0] + k, a[1] + m[i] * k], d = [b[0] - k, b[1] - m[i + 1] * k]; return back ? "C" + f(...d, ...c, ...a) : "C" + f(...c, ...d, ...b) });
  return back ? "L" + f(...P[n - 1]) + seg.reverse().join("") : "M" + f(...P[0]) + seg.join("");
}
const path = (d, attrs) => d ? `<path fill="none" stroke-linecap="round" stroke-linejoin="round" d="${d}" ${attrs}/>` : "";
/* Environ n points régulièrement espacés, le dernier compris, plus ceux d'indices keep : le tracé garde la forme sans le bruit. */
const thin = (P, n, keep = []) => { const st = Math.max(1, Math.round(P.length / n)); return P.filter((_, i) => !i || (P.length - 1 - i) % st == 0 || keep.includes(i)) };
const gon = (pts, attrs) => `<polygon ${attrs} points="${pts.map(p => p.map(v => v.toFixed(1)).join(",")).join(" ")}"/>`;

/* Courbe : photos du patrimoine (history), puis projection mois par mois avec sa fourchette. Temps compté en mois. */
const mi = s => { const [y, m, d] = s.split("-").map(Number); return y * 12 + m - 1 + ((d || 15) - 1) / 30.4 };
const mlabel = t => new Date(Math.floor(t / 12), Math.floor(t % 12), 15).toLocaleDateString("fr-FR", {month: "long", year: "numeric"});
/* Tronçons d'une courbe, relevés ou estimés : un segment est estimé si l'un de ses bouts l'est. */
const runs = P => { const r = []; for (let i = 1; i < P.length; i++) { const e = !!(P[i - 1].est || P[i].est), l = r[r.length - 1]; l && l.e == e ? l.j = i : r.push({i: i - 1, j: i, e}) } return r };
function curve(box, HZ, W0) {
  const pad = 20, W = W0 + 2 * pad, H = O.history || [], P = O.projection, now = mi(O.today), H0 = 286, B = 252, name = wealth() ? "Placements" : "Patrimoine";
  const PH = H.length > 1 ? thin(H, HZ ? 30 : 48).map(h => ({t: mi(h.date), v: h.total, inv: h.tracked_invested, d: h.date, est: h.est})) : [];
  const F = HZ ? P.curve.slice(0, HZ * 12 + 1).map((r, m) => ({t: now + m, v: r[1], lo: r[2], hi: r[3], k: r[0]})) : [], all = [...PH, ...F.slice(PH.length ? 1 : 0)];
  if (all.length < 2) { box.innerHTML = `<div class="empty">${note("La courbe se construit au fil des jours, à mesure que Cairn enregistre la valeur du patrimoine.")}</div>`; return }
  const t0 = all[0].t, t1 = all[all.length - 1].t, vals = [...PH.flatMap(p => p.inv ? [p.v, p.inv] : [p.v]), ...F.flatMap(p => [p.lo, p.hi])];
  let lo = Math.min(...vals), hi = Math.max(...vals); if (hi - lo < 1) { hi++; lo-- }
  /* objectif : une ligne seulement s'il est dans l'unité de la courbe (pas en euros d'aujourd'hui) et à portée de l'horizon */
  const G = HZ && P.goal && !P.goal_real && P.goal > lo && P.goal < hi + (hi - lo) * .25 ? P.goal : 0; if (G) hi = Math.max(hi, G);
  const X = t => (W - (HZ ? 0 : 26)) * (t - t0) / ((t1 - t0) || 1), Y = v => B - 12 - (B - 40) * (v - lo) / (hi - lo), at = t => F[Math.max(0, Math.min(F.length - 1, Math.round(t - now)))];
  /* dates à venir : un galet posé sur la courbe, un seul quand elles se touchent ; nommées quand le doigt passe dessus */
  const ms = [], xn = X(now), reach = HZ && P.goal && P.goal_reached ? F.find(p => p.k == P.goal_reached) : null;
  if (HZ) (O.milestones || []).filter(m => !m.overdue && mi(m.date) > now && mi(m.date) <= t1).sort((a, b) => a.date < b.date ? -1 : 1).forEach(m => {
    const t = mi(m.date), last = ms[ms.length - 1], ech = m.kind == "echeance" || m.kind == "observation";
    if (last && X(t) - X(last.t) < 24) { last.more++; last.ech = last.ech || ech } else ms.push({t, date: m.date, name: m.title, more: 0, ech, st: accStone(m.account_id)});
  });
  const hasInv = PH.some(p => p.inv), band = F.some(p => p.hi != p.lo), pts = (L, k) => L.map(p => [X(p.t), Y(p[k])]), past = pts(PH, "v");
  box.innerHTML = `<div class="plot wide" id="plot"><svg width="${W}" height="${H0}" role="img" aria-label="Évolution : ${eur(O.total)} aujourd'hui${F.length ? `, ${eur(F[F.length - 1].v)} projetés en ${mlabel(t1)}` : ""}">
    <defs><linearGradient id="gPast" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--acc)" stop-opacity=".3"/><stop offset="1" stop-color="var(--acc)" stop-opacity="0"/></linearGradient><linearGradient id="gFan" x1="0" x2="1" y1="0" y2="0"><stop offset="0" stop-color="var(--acc)" stop-opacity=".5"/><stop offset="1" stop-color="var(--acc)" stop-opacity=".14"/></linearGradient></defs>
    ${past.length ? path(smooth(past) + `L${past[past.length - 1][0].toFixed(1)} ${B}L${past[0][0].toFixed(1)} ${B}Z`, `style="fill:url(#gPast)"`) : ""}${band ? path(smooth(pts(F, "hi")) + smooth(pts(F, "lo"), true) + "Z", `style="fill:url(#gFan)"`) : ""}
    ${path(smooth(pts(PH.filter(p => p.inv), "inv")), `stroke="var(--mut)" stroke-width="1.6"`)}
    ${G ? `<line class="ref" x1="0" x2="${W}" y1="${Y(G)}" y2="${Y(G)}"/>` : ""}
    ${path(smooth(pts(F, "v")), `stroke="var(--acc)" stroke-width="2.6" stroke-dasharray="1 7"`)}${runs(PH).map(r => path(smooth(past.slice(r.i, r.j + 1)), `stroke="var(--acc)" stroke-width="3"${r.e ? ` stroke-dasharray="1 6"` : ""}`)).join("")}
    ${ticks(lo, hi, 3).filter(v => !G || Math.abs(Y(v) - Y(G)) > 20).map(v => `<text x="${pad}" y="${Y(v) + 4}">${kfmt(v)}</text>`).join("")}${G ? `<text x="${pad}" y="${Y(G) - 8}">Objectif, ${kfmt(G)}</text>` : ""}
    ${reach ? `<circle cx="${X(reach.t)}" cy="${Y(reach.v)}" r="6" fill="var(--bg)" stroke="var(--acc)" stroke-width="2"/>` : ""}
    <text x="${pad}" y="${H0 - 10}">${PH.length ? fdate(PH[0].d) : "aujourd'hui"}</text>${PH.length && HZ && xn > 140 && xn < W - 150 ? `<text class="now" x="${xn}" y="${H0 - 10}" text-anchor="middle">aujourd'hui</text>` : ""}<text x="${W - pad}" y="${H0 - 10}" text-anchor="end">${HZ ? mlabel(t1) : fdate(PH[PH.length - 1].d)}</text></svg>
    ${ms.map(m => { const w = 30, h = w / ASP[m.st % 6]; return stone(m.st, w, `left:${(Math.min(X(m.t), W - 18) - w / 2).toFixed(1)}px;top:${(Y(at(m.t).v) - h + 3).toFixed(1)}px`) }).join("")}
    <svg class="over" width="${W}" height="${H0}" aria-hidden="true"><line class="cur" y1="10" y2="${B}" visibility="hidden"/><circle class="halo" r="15"/><circle class="dot" r="7.5"/></svg></div>
    <div class="key">${PH.length ? `<span><i></i>${name}</span>` : ""}${PH.some(p => p.est) ? `<span><i class="p"></i>Estimé</span>` : ""}${hasInv ? `<span><i class="v"></i>Versé</span>` : ""}${HZ ? `<span><i class="p"></i>Projection</span>` : ""}${ms.length ? `<span>${stone(ms[0].st, 22)}Date à venir</span>` : ""}${reach ? `<span><i class="o"></i>Objectif atteint</span>` : ""}</div>`;
  const put = cursor(box);
  put(xn, Y(O.total), false);
  scrub($("#plot"), x => {
    const m = ms.filter(q => Math.abs(X(q.t) - x) < 9).sort((a, b) => Math.abs(X(a.t) - x) - Math.abs(X(b.t) - x))[0], g = !m && reach && Math.abs(X(reach.t) - x) < 7, p = m ? at(m.t) : g ? reach : all[nearest(all, q => X(q.t), x)];
    put(X(m ? m.t : p.t), Y(p.v), true);
    setFig("home", m ? fdate(m.date) : p.d ? fdate(p.d) : mlabel(p.t), eur(p.v), m ? m.name + (m.more ? ` et ${pl(m.more, "autre")}` : "") : g ? "Objectif atteint selon la projection" : p.d ? (p.est ? "Estimé" + (p.inv ? `, pour ${eur(p.inv)} versés` : "") : p.inv ? `Pour ${eur(p.inv)} versés` : "Valeur enregistrée") : p.hi != p.lo ? `Projection, entre ${kfmt(p.lo)} et ${kfmt(p.hi)}` : "Projection", m && m.ech ? "warn" : "mut");
  }, () => { if ($("#plot") && box.contains($("#plot"))) { put(xn, Y(O.total), false); homeFig() } });
}
/* Repère vertical et point d'un graphique : place(x, y, visible, teinte). */
function cursor(box) {
  const q = s => box.querySelector(s), cur = q(".cur"), dots = [q(".halo"), q(".dot")].filter(Boolean);
  return (x, y, on, tint = "") => { cur.setAttribute("x1", x); cur.setAttribute("x2", x); cur.setAttribute("visibility", on ? "visible" : "hidden"); dots.forEach(d => { d.setAttribute("cx", x); d.setAttribute("cy", y); d.style.fill = tint }) };
}

/* ---------------------------------------------------------------- valeur et versements */
const evGain = p => p.value + p.paid - p.invested;
function evoPoints() {
  const all = (O.evolution && O.evolution.points) || [], since = (m, d) => { const f = D(O.today); f.setMonth(f.getMonth() - m); f.setDate(f.getDate() - d); return all.filter(p => D(p.date) >= f) };
  const q = since(3, 3), y = since(12, 7), opts = [...(q.length > 3 && q.length < all.length ? [["3m", "3 mois"]] : []), ...(y.length > 1 && y.length < all.length ? [["1", "1 an"]] : []), ["0", "Tout"]];
  let sel = pref("evo", "1"); if (!opts.some(o => o[0] == sel)) sel = "0";
  return {opts, sel, P: sel == "3m" ? q : sel == "1" ? y : all};
}
const evoSoft = P => { const est = P.filter(p => p.est); return (O.evolution.soft || []).filter(k => est.some(p => p.kinds[k])) };
/* Enveloppes de la moins sûre (en bas) à la plus petite ; la teinte suit l'enveloppe, quel que soit l'intervalle affiché. */
function evoKinds(P) {
  const all = O.evolution.points, L = all[all.length - 1].kinds, soft = evoSoft(P), names = [...new Set(all.flatMap(p => Object.keys(p.kinds)))].sort((a, b) => (L[b] || 0) - (L[a] || 0));
  return names.map((k, i) => ({k, c: `var(--s${Math.min(i, 5)})`, soft: soft.includes(k)})).filter(x => P.some(p => p.kinds[x.k] > .5)).sort((a, b) => b.soft - a.soft);
}
function versements() {
  const {P, opts, sel} = evoPoints();
  if (P.length < 2) return fig("Valeur et versements", "—", "Pas encore assez de valeurs enregistrées");
  const est = P.filter(p => p.est), first = P.findIndex(p => !p.est), lead = O.evolution.info && first ? P.slice(0, first < 0 ? P.length : first) : [], miss = (O.evolution.info && O.evolution.info.missing) || [], K = evoKinds(P), soft = K.filter(x => x.soft), G = P.map(evGain);
  const cell = (k, v, id = "") => `<div><small>${k}</small><span class="v"${id ? ` id="${id}"` : ""}>${v}</span></div>`;
  return fig("", "", "", "", "evoF") + `<div id="evV" class="plot wide"></div>
    ${est.length ? `<div class="key"><span><i class="p"></i>Estimé</span>${est.length < P.length ? `<span><i></i>Enregistré</span>` : ""}</div>` : ""}
    ${opts.length > 1 ? `<div class="opts">${seg("evo", opts, sel)}</div>` : ""}
    <div class="cells">${cell("Valeur", "", "evVal")}${cell("Versé", "", "evInv")}${cell("Gain au plus haut", seur(Math.max(...G)))}${cell("Gain au plus bas", seur(Math.min(...G)))}</div>
    <h2 id="evT">Par enveloppe</h2><div id="evK" class="plot wide"></div>
    <div class="strata">${[...K].sort((a, b) => a.c < b.c ? -1 : 1).map(x => `<button type="button" data-k="${E(x.k)}" aria-pressed="false"><i style="background:${x.c}"></i><span class="n">${E(x.k)}</span><small></small><b></b></button>`).join("")}</div>
    ${note("Placements, hors livrets et espèces. Le gain compte les revenus versés hors des comptes. Touche une enveloppe pour l'isoler.")}
    ${est.length > lead.length ? note("Les périodes de plus de 7 jours sans ouvrir Cairn sont estimées d'après les cours passés.") : ""}
    ${lead.length ? note(`Estimé jusqu'au ${fdate(lead[lead.length - 1].date)}, d'après les versements, les cours passés et la composition actuelle ; les arbitrages passés n'y sont pas.${miss.length ? ` Sans cours passés, tracés en ligne droite : ${E(miss.join(", "))}.` : ""}`) : ""}
    ${soft.length ? note(`Hachuré : ${E(soft.map(x => x.k).join(", "))}, dont l'estimation repose surtout sur des valeurs saisies.`) : ""}`;
}
function evoCharts() {
  const all = evoPoints().P; if (all.length < 2) return;
  const g0 = all.map(evGain), keep = [g0.indexOf(Math.max(...g0)), g0.indexOf(Math.min(...g0)), ...runs(all).slice(1).flatMap(r => r.e ? [r.i, r.i + 1] : [r.i - 1, r.i])];
  const P = thin(all, 26, keep), z = P.length, R = runs(P), L = P[z - 1], G = P.map(evGain), W = $("#evV").clientWidth, t = P.map(p => +D(p.date)), X = i => (W - 26) * (t[i] - t[0]) / ((t[z - 1] - t[0]) || 1);
  const foot = y => `<text x="20" y="${y}">${fdate(P[0].date)}</text><text x="${W - 20}" y="${y}" text-anchor="end">${fdate(L.date)}</text>`, over = (h, dot) => `<svg class="over" width="${W}" height="${h}" aria-hidden="true"><line class="cur" y1="4" y2="${h - 26}" visibility="hidden"/>${dot ? `<circle class="halo" r="15"/><circle class="dot" r="7.5"/>` : ""}</svg>`;
  /* gain : la ligne pointillée est ce qui a été versé ; au-dessus on gagne, en dessous on perd */
  let lo = Math.min(0, ...G), hi = Math.max(0, ...G); if (hi - lo < 1) hi = lo + 1;
  const Y = v => 20 + 196 * (hi - v) / (hi - lo), y0 = Y(0), pts = G.map((v, i) => [X(i), Y(v)]), area = smooth(pts) + `L${X(z - 1).toFixed(1)} ${y0.toFixed(1)}L0 ${y0.toFixed(1)}Z`, under = L => evGain(L) >= 0;
  const cl = (c, id, tint) => `<g clip-path="url(#${id})">${path(area, `style="fill:url(#${c})"`)}${R.map(r => path(smooth(pts.slice(r.i, r.j + 1)), `stroke="${tint}" stroke-width="3"${r.e ? ` stroke-dasharray="1 6"` : ""}`)).join("")}</g>`;
  $("#evV").innerHTML = `<svg width="${W}" height="264" role="img" aria-label="${E(`Gain sur les versements : ${seur(G[z - 1])}, entre ${seur(Math.min(...G))} et ${seur(Math.max(...G))}`)}">
    <defs><linearGradient id="gUp" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="20" y2="${Math.max(y0, 21)}"><stop offset="0" stop-color="var(--acc)" stop-opacity=".4"/><stop offset="1" stop-color="var(--acc)" stop-opacity=".05"/></linearGradient><linearGradient id="gDn" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="${y0}" y2="${Math.max(y0 + 1, 216)}"><stop offset="0" stop-color="var(--neg)" stop-opacity=".06"/><stop offset="1" stop-color="var(--neg)" stop-opacity=".34"/></linearGradient>
    <clipPath id="cUp"><rect x="0" y="0" width="${W}" height="${y0}"/></clipPath><clipPath id="cDn"><rect x="0" y="${y0}" width="${W}" height="264"/></clipPath></defs>
    ${cl("gUp", "cUp", "var(--acc)")}${cl("gDn", "cDn", "var(--neg)")}<line class="ref" x1="0" x2="${W}" y1="${y0}" y2="${y0}"/><text x="${W - 20}" y="${under(L) ? y0 + 17 : y0 - 8}" text-anchor="end">Ce que tu as versé</text>${foot(256)}</svg>${over(264, true)}`;
  /* strates : enveloppes empilées, les moins sûres en bas */
  const K = evoKinds(all), top = P.map(p => K.reduce((a, x) => [...a, a[a.length - 1] + (p.kinds[x.k] || 0)], [0])), mx = Math.max(1, ...top.map(a => a[K.length])), y2 = v => 206 - 190 * v / mx, edge = j => top.map((a, i) => [X(i) * W / (W - 26), y2(a[j])]);
  const layer = (j, a, b, at) => path(smooth(edge(j + 1).slice(a, b + 1)) + smooth(edge(j).slice(a, b + 1), true) + "Z", at);
  $("#evK").innerHTML = `<svg width="${W}" height="236" role="img" aria-label="Valeur par enveloppe au fil du temps"><defs><pattern id="evh" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" x2="0" y1="0" y2="7" stroke="var(--surf)" stroke-width="3"/></pattern>
    ${K.slice(0, 1).map(x => `<linearGradient id="gBase" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${x.c}"/><stop offset="1" stop-color="${x.c}" stop-opacity=".25"/></linearGradient>`).join("")}</defs>
    ${K.map((x, j) => `<g data-k="${E(x.k)}">${layer(j, 0, z - 1, `style="fill:${j ? x.c : "url(#gBase)"}" stroke="var(--surf)" stroke-width="2"`)}${x.soft ? R.filter(r => r.e).map(r => layer(j, r.i, r.j, `style="fill:url(#evh)" opacity=".5"`)).join("") : ""}</g>`).join("")}
    ${ticks(0, mx, 2).slice(1).map(v => `<text x="20" y="${y2(v) + 4}">${kfmt(v)}</text>`).join("")}${foot(228)}</svg>${over(236)}`;
  const pv = cursor($("#evV")), pk = cursor($("#evK")), B = [...document.querySelectorAll(".strata button")];
  const show = (i, on) => {
    const p = P[i], g = G[i], tot = Object.values(p.kinds).reduce((a, b) => a + b, 0) || 1;
    pv(X(i), Y(g), on, g < 0 ? "var(--neg)" : "var(--acc)"); pk(X(i) * W / (W - 26), 0, on);
    setFig("evoF", on ? fdate(p.date) + (p.est ? ", estimé" : "") : "Gain sur tes versements", seur(g), p.invested > 0 ? `${pct(g / p.invested)} sur ${eur(p.invested)} versés` : "Aucun versement à cette date", sign(g));
    $("#evVal").textContent = eur(p.value); $("#evInv").textContent = eur(p.invested); $("#evT").textContent = "Par enveloppe" + (on ? `, ${fdate(p.date)}` : "");
    B.forEach(b => { const v = p.kinds[b.dataset.k] || 0; b.querySelector("small").textContent = pc0(Math.round(v / tot * 100) / 100); b.querySelector("b").textContent = eur(v) });
  };
  show(z - 1, false);
  const near = f => x => show(P.reduce((k, p, i) => Math.abs(X(i) * f - x) < Math.abs(X(k) * f - x) ? i : k, 0), true), end = () => { if ($("#evV") && z) show(z - 1, false) };
  scrub($("#evV"), near(1), end); scrub($("#evK"), near(W / (W - 26)), end);
  B.forEach(b => b.onclick = () => { const on = b.getAttribute("aria-pressed") != "true"; B.forEach(x => x.setAttribute("aria-pressed", on && x == b)); $(".strata").classList.toggle("sel", on); document.querySelectorAll("#evK g[data-k]").forEach(q => q.style.opacity = on && q.dataset.k != b.dataset.k ? .22 : 1) });
  $("#sheetB").querySelectorAll("[data-seg]").forEach(b => b.onclick = () => { setPref("evo", b.dataset.v); const y = $("#sheetB").scrollTop; glide($("#sheetB"), route); $("#sheetB").scrollTop = y });
}

/* ---------------------------------------------------------------- performance, frais, revenus */
/* Périodes calculées par le desktop : year = null depuis l'ouverture des comptes. Absentes d'un export plus ancien. */
const perfOf = y => ((O.compare || {}).periods || []).find(p => p.year == y);
let PERF = null;  // année affichée, null : depuis le début
const than = (d, l) => Math.abs(d) < 1 ? `autant que ${l}` : `${eur(Math.abs(d))} de ${d > 0 ? "plus" : "moins"} que ${l}`;
function perfSheet() {
  const C = O.compare, F = O.fees, I = O.income, now = +O.today.slice(0, 4), p = perfOf(PERF) || perfOf(null);
  let h = "";
  if (p) {
    const L = p.livret, X = p.index, mx = Math.max(p.gain, L.gain, X ? X.gain : 0, 1), opts = [["", "Début"], ...[now - 1, now].filter(perfOf).map(y => [y, y])];
    const bar = (l, x, c) => `<div class="cmp"><div><span>${l}</span><b class="${sign(x.gain)}">${seur(x.gain)}</b></div><div><i style="width:${Math.max(0, x.gain / mx * 70)}%;background:${c}"></i><small>${x.rate == null ? "" : pct(x.rate) + (p.year ? "" : " par an")}</small></div></div>`;
    h += fig((p.year ? `Gains de ${p.year}` : "Gains depuis le début") + (p.partial ? ", année en cours" : "") + (p.est ? ", estimé" : ""), seur(p.gain), `C'est ${than(L.diff, "sur un Livret A")}${X ? `, et ${than(X.diff, "sur un ETF Monde")}` : ""}`, "mut") +
      (opts.length > 1 ? seg("perf", opts, p.year || "") : "") +
      `<h2>Le même argent, aux mêmes dates</h2>` + bar("Tes placements", p, "var(--acc)") + bar("Livret A ou LDDS", L, TONE[1]) + (X ? bar("ETF Monde, 100 % actions", X, TONE[2]) : "") +
      note(`${X ? "" : "ETF Monde : cours manquants aux dates de certains versements. "}Avant impôts pour tes placements et l'ETF ; le Livret A n'est pas imposé. Son plafond de versement est ignoré.`);
    if (p.curve.length > 2) h += `<h2 id="ixT">Au fil du temps</h2><div id="ixC" class="plot wide"></div><div class="key"><span><i></i>Tes placements</span><span><i style="border-color:${TONE[1]}"></i>Livret A</span>${X ? `<span><i style="border-color:${TONE[2]}"></i>ETF Monde</span>` : ""}</div>
      <div class="cells"><div><small>Tes gains</small><span class="v" id="ixV"></span></div><div><small>Sur un Livret A</small><span class="v" id="ixL"></span></div>${X ? `<div><small>Sur un ETF Monde</small><span class="v" id="ixX"></span></div>` : ""}</div>`;
    h += `<h2>Par compte</h2>` + p.rows.map(r => { const t = r.closed ? "div" : "a"; return `<${t} class="acc"${r.closed ? "" : ` href="#acc/${encodeURIComponent(r.id)}"`}><span class="st">${stone(accStone(r.id), 38)}</span><span class="n">${E(r.name)}${r.closed ? ", clôturé" : ""}<small>${seur(r.livret)} sur un Livret A${r.index == null ? "" : `, ${seur(r.index)} sur un ETF Monde`}</small></span><b class="${sign(r.gain)}">${seur(r.gain)}</b></${t}>` }).join("");
  } else h += fig("Performance annualisée", pct(O.irr), C && !("periods" in C) ? "Pour la comparer à un Livret A, refais un export depuis l'ordinateur" : "Il faut un compte suivi, avec des versements datés");
  if (F && F.base) h += `<h2>Frais</h2>` + line("Par an", eur(F.yearly), `Contrats ${eur(F.contract)}, supports ${eur(F.support)}`) + line(`Sur ${pl(F.years, "an")}`, eur(F.impact), "Ce qu'ils te coûteraient au total") +
    note(F.missing.length ? `Frais inconnus, comptés pour 0 : ${E(F.missing.join(", "))}.` : "");
  if (I && I.total) h += `<h2>Revenus perçus</h2>` + line("Douze derniers mois", eur(I.last12)) + I.years.map(y => line(y.year, eur(y.total), Object.entries(y.kinds).map(([k, v]) => `${E(I.labels[k] || k)} ${eur(v)}`).join(", "))).join("") +
    I.accounts.filter(a => a.rate != null).map(a => line(E(a.name), pc0(a.rate), "Revenus de l'année rapportés à la valeur")).join("");
  return h;
}

/* Gains des trois scénarios : [date, toi, Livret A, ETF ou null, estimé], calculés par le desktop. */
function indexChart() {
  const b = $("#sheetB");
  b.querySelectorAll('[data-seg="perf"]').forEach(x => x.onclick = () => { glide(b, () => { PERF = +x.dataset.v || null; const s = b.scrollTop; route(); b.scrollTop = s }); const n = b.querySelector(`[data-seg="perf"][aria-pressed="true"]`); if (n) n.focus({preventScroll: true}) });
  const box = $("#ixC"); if (!box) return;
  const P = thin((perfOf(PERF) || perfOf(null)).curve, 40), z = P.length - 1, ks = P[z][3] == null ? [1, 2] : [1, 2, 3], all = P.flatMap(p => ks.map(k => p[k])), W = box.clientWidth, t = P.map(p => +D(p[0])), hi = Math.max(...all, 1), lo = Math.min(...all, 0);
  const X = i => (W - 26) * (t[i] - t[0]) / ((t[z] - t[0]) || 1), Y = v => 20 + 180 * (hi - v) / ((hi - lo) || 1), pts = k => P.map((p, i) => [X(i), Y(p[k])]);
  box.innerHTML = `<svg width="${W}" height="246" role="img" aria-label="${E(`Gains : toi ${seur(P[z][1])}, Livret A ${seur(P[z][2])}${ks[2] ? `, ETF Monde ${seur(P[z][3])}` : ""}`)}">
    ${[...ks].reverse().map(k => path(smooth(pts(k)), `stroke="${["", "var(--acc)", TONE[1], TONE[2]][k]}" stroke-width="${k == 1 ? 3 : 2}"`)).join("")}
    ${ticks(lo, hi, 3).map(v => `<text x="20" y="${Y(v) + 4}">${kfmt(v)}</text>`).join("")}<text x="20" y="238">${fdate(P[0][0])}</text><text x="${W - 20}" y="238" text-anchor="end">${fdate(P[z][0])}</text></svg>
    <svg class="over" width="${W}" height="246" aria-hidden="true"><line class="cur" y1="4" y2="216" visibility="hidden"/><circle class="halo" r="15"/><circle class="dot" r="7.5"/></svg>`;
  const put = cursor(box), show = (i, on) => {
    const p = P[i]; put(X(i), Y(p[1]), on);
    $("#ixT").textContent = on ? `Le ${fdate(p[0])}` : "Au fil du temps";
    ["", "#ixV", "#ixL", "#ixX"].forEach((q, k) => { if (k && ks.includes(k)) { $(q).textContent = seur(p[k]); $(q).className = "v " + sign(p[k]) } });
  };
  show(z, false);
  scrub(box, x => show(nearest(P.map((_, i) => i), X, x), true), () => { if (box.isConnected) show(z, false) });
}

/* ---------------------------------------------------------------- comptes */
const perf = a => a.gain == null || !a.track_perf ? `<small class="mut">non suivi</small>` : `<small class="${sign(Math.round(a.gain))}">${a.gain_pct != null ? pct(a.gain_pct) : seur(a.gain)}</small>`;
function accounts() {
  const A = byValue(), k = Math.sqrt(Math.max(A.length ? A[0].value : 1, 1));
  return `<div class="head"><h1>Comptes</h1><p class="mut">${pl(A.length, "compte")}, ${eur(O.total)}</p></div>` + A.map((a, i) => `<a class="acc big" href="#acc/${encodeURIComponent(a.id)}">
    <span class="st">${stone(i, Math.max(20, 60 * Math.sqrt(Math.max(a.value, 0)) / k))}</span>
    <span class="n">${E(a.name)}<small>${E(a.avail)}, ${pc0(a.value / (O.total || 1))}</small>${a.status != "ok" ? `<small class="warn">À compléter</small>` : ""}</span>
    <span class="r"><b>${eur(a.value)}</b>${perf(a)}</span></a>`).join("");
}

function structLine(s) {
  if (!s) return "";
  if (s.missing && s.missing.length) return `<small>Conditions incomplètes.</small>`;
  const bits = [];
  if (s.underlying_name && s.ratio != null) bits.push(`${E(s.underlying_name)} à ${pct1(s.ratio)} du niveau initial`);
  if (s.next_fixed) bits.push(`coupon garanti le ${fdate(s.next_fixed)}`);
  if (s.next_obs) bits.push(`observation le ${fdate(s.next_obs)}` + (s.next_barrier != null ? `, barrière ${pct1(s.next_barrier)}` : "") +
    (s.next_likely ? ` : <span class="warn">rappel probable à ${pct1(s.next_pct)}</span>` : ""));
  return bits.map(b => `<small>${b[0].toUpperCase() + b.slice(1)}</small>`).join("");
}

/* Tous les comptes côte à côte : glisser de côté passe au suivant. */
function accountPager(id) {
  const A = byValue();
  if (!A.some(a => a.id == id)) return fig("Compte introuvable", "—", "Ce compte n'est pas dans l'export chargé.");
  return `<div class="pager" id="pager">${A.map((a, i) => `<section aria-label="${E(a.name)}">${account(a, i)}</section>`).join("")}</div>
    ${A.length > 1 ? `<div class="pnav"><button type="button" id="pPrev" aria-label="Compte précédent">${CHEV}</button><span id="pNum"></span><button type="button" id="pNext" aria-label="Compte suivant">${CHEV}</button></div>` : ""}`;
}
function bindPager(id) {
  const p = $("#pager"), A = byValue(); if (!p) return;
  let cur = -1;
  const show = i => {
    if (i == cur || !A[i] || !location.hash.startsWith("#acc/")) return; cur = i;  // défilement qui finit après la fermeture
    [...p.children].forEach((s, j) => s.inert = j != i);
    if ($("#pNum")) { $("#pNum").textContent = `${i + 1} sur ${A.length}`; $("#pPrev").disabled = !i; $("#pNext").disabled = i == A.length - 1 }
    $("#sheet").setAttribute("aria-label", A[i].name);
    history.replaceState(null, "", "#acc/" + encodeURIComponent(A[i].id));
  };
  const to = i => p.scrollTo({left: i * p.clientWidth, behavior: still.matches ? "auto" : "smooth"});
  const i0 = A.findIndex(a => a.id == id);
  p.scrollLeft = i0 * p.clientWidth; show(i0);
  p.onscroll = () => show(Math.round(p.scrollLeft / p.clientWidth));
  if ($("#pPrev")) { $("#pPrev").onclick = () => to(cur - 1); $("#pNext").onclick = () => to(cur + 1) }
}
function account(a, i) {
  const cell = (k, v, c = "") => v == null || v === "" ? "" : `<div><small>${k}</small><span class="v ${c}">${v}</span></div>`;
  let h = `<div class="atop">${stone(i, 46)}<h2>${E(a.name)}</h2></div><div class="big${eur(a.value, 2).length > 11 ? " long" : ""}">${eur(a.value, 2)}</div>` +
    (a.status != "ok" ? `<div class="warn">Compte à compléter : il n'entre pas dans les plus-values.</div>` : a.track_perf && a.gain != null ? `<div class="${sign(a.gain)}">${seur(a.gain, 2)}${a.gain_pct != null ? `, soit ${pct(a.gain_pct)}` : ""}</div>` : "") +
    `<div class="cells">` + cell("Versé", a.track_perf ? eur(a.invested) : null) + cell("Performance annualisée", a.irr != null ? pct(a.irr) : null, sign(a.irr)) + cell("Enveloppe", E(a.kind)) + cell("Disponibilité", E(a.avail)) +
    cell("Ouvert le", a.opened ? fdate(a.opened) : null) + cell("Échéance", a.maturity ? fdate(a.maturity) : null) + cell("Versement programmé", a.monthly ? eur(a.monthly) + " / mois" : null) +
    cell("Liquidités", a.cash ? eur(a.cash, 2) : null) + cell("Revenus versés hors du compte", a.paid_out ? eur(a.paid_out, 2) : null) + safety(a, cell) + `</div>${note(a.note ? txt(a.note) : "")}`;
  if (a.positions.length) h += `<h3>Supports</h3>` + a.positions.map(p => {
    const cost = p.avg_cost ? p.avg_cost * p.qty : null;
    return `<div class="posn"><div class="line"><div class="t">${E(p.name)}</div><div class="r t">${eur(p.value, 2)}</div></div>${p.gain != null ? `<small class="${sign(p.gain)}">${seur(p.gain)}${cost ? `, soit ${pct(p.gain / cost)}` : ""}</small>` : ""}
      <small>${qty(p.qty)} × ${eur(p.price, 2)}${p.price_date ? `, au ${fdate(p.price_date)}` : ""}</small>${p.stale ? `<small class="warn">Cours ancien</small>` : ""}
      <small>${E(p.cls)}${p.isin ? ", " + E(p.isin) : ""}${p.maturity ? ", échéance " + fdate(p.maturity) : ""}</small>${structLine(p.struct)}</div>`;
  }).join("");
  const M = (O.milestones || []).filter(m => m.account_id == a.id && !m.overdue).slice(0, 2);
  if (M.length) h += `<h3>À venir</h3>` + M.map(m => line(E(m.title), "", `${fdate(m.date)}, ${delay(m.date)}`)).join("");
  const fl = [...(a.flows || [])].reverse(), fr = f => line(seur(f.amount, 2), "", `${fdate(f.date)}${f.label ? ", " + E(f.label) : ""}`, "", "", "");
  if (fl.length) h += `<h3>Versements</h3>` + fl.slice(0, 5).map(fr).join("") + (fl.length > 5 ? fold(`<span class="n">Voir les ${fl.length - 5} plus anciens</span>`, fl.slice(5).map(fr).join("")) : "");
  return h;
}
/* Établissement, titulaire, plafond et garantie du compte (exports récents seulement). */
function safety(a, cell) {
  const B = O.benchmarks, mine = a.holder == "joint" ? (a.joint_share == null ? 50 : Math.round(a.joint_share)) : null;
  let h = cell("Établissement", a.institution ? E(a.institution) : "") + cell("Titulaire", a.holder == "partner" ? "ton conjoint" : a.holder == "joint" ? `joint${mine == 50 ? "" : `, ta part ${mine} %`}` : "");
  if (!B) return h;
  const c = B.ceilings.rows.find(r => r.id == a.id);
  if (c) h += cell(`Plafond ${E(c.label)}, ${eur(c.cap)}`, (c.full ? "plein" : `reste ${eur(c.left)}`) + (c.when ? `<small>plein vers ${mois(c.when)}</small>` : ""), c.full ? "neg" : "");
  B.guarantees.rows.filter(x => x.accounts.some(n => n == a.name || n.startsWith(a.name + " ("))).forEach(x =>
    h += cell(`Garantie ${E(x.label)}`, x.excess > 0.5 ? `${eur(x.excess)} non couverts` : `jusqu'à ${eur(x.cap)}`, x.excess > 0.5 ? "neg" : ""));
  return h;
}

/* ---------------------------------------------------------------- objectifs : projection, puis allocation, repères, fiscalité */
const projYears = () => { const P = O.projection; return P && P.curve && P.points ? Math.min(Math.floor((P.curve.length - 1) / 12), P.points.length - 1) : 0 };
function objectives() {
  const P = O.projection, n = projYears(), S = (O.settings && O.settings.projection) || {}, B = O.benchmarks, A = O.allocation, T = O.tax;
  let h = "";
  if (n > 0) {
    const y = Math.min(n, +pref("year", 10) || 10), R = S.returns ? entries(S.returns) : [];
    h += fig("", "", "", "", "proj") + `<div id="pjC"></div><input type="range" id="pjY" min="0" max="${n}" value="${y}" aria-label="Horizon en années"><div class="ends"><span>Aujourd'hui</span><span>${pl(n, "an")}</span></div><div class="cells" id="pjD"></div>` +
      fold(`<span class="n">Hypothèses et échéances</span>`, (P.maturities || []).map(m => line(E(m.name), eur(m.value), `${E(m.account)}, ${fmonth(m.month)}${m.struct && m.struct.mid ? (m.struct.mid.kind == "rappel" ? ", rappel" : ", échéance") : ""}`, `auj. ${eur(m.value_now)}`)).join("") +
        note(`Versement mensuel : ${P.monthly_contrib ? eur(P.monthly_contrib) : "aucun"}. Inflation ${pct1(S.inflation)}, fourchette de ± ${pct1(S.spread)} sur les classes non garanties.`) +
        note(R.length ? `Rendements supposés : ${R.map(([k, v]) => `${E(k)} ${pct1(v)}`).join(", ")}.` : "") +
        note(P.goal && P.goal_mode == "swr" ? `Objectif « vivre de ses placements » : ${eur(P.goal)} permettent de retirer ${pct1(+String(S.swr ?? 4).replace(",", "."))} par an, soit tes dépenses annuelles.` : "") + note("Ce n'est pas une prévision."));
  } else h += `<div class="head"><h1>Objectifs</h1><p class="mut">Pas de projection dans cet export.</p></div>`;
  const no = A && A.out ? A.out.length : 0, R = B ? repChecks() : [], bad = R.filter(r => r.st == "w").length;
  return h + `<nav class="gos" aria-label="Détails">${go("#obj/alloc", "Allocation cible", !A ? "Aucune cible fixée" : no ? `${pl(no, "classe")} hors tolérance` : "Dans la tolérance", no ? "warn" : "mut")}
    ${B ? go("#obj/rep", "Repères", bad ? `${pl(bad, "point")} à voir sur ${R.length}` : "Rien à signaler", bad ? "warn" : "mut") : ""}
    ${"retirement" in O ? go("#obj/ret", "Retraite", retLine()) : ""}
    ${T && T.rows ? go("#obj/tax", "Fiscalité", `${eur(T.net)} nets d'impôts`) : ""}</nav>`;
}
function bindProjection() {
  const r = $("#pjY"); if (!r) return;
  const P = O.projection, N = +r.max, C = P.curve, box = $("#pjC"), W = box.clientWidth || 350, all = C.slice(0, N * 12 + 1), lo = Math.min(...all.map(c => c[2])), hi = Math.max(...all.map(c => c[3]), lo + 1), w = wealth();
  /* curseur natif : le centre du bouton va de 14 px à W − 14 px */
  const X = m => 14 + (W - 28) * m / (N * 12), Y = v => 138 - 124 * (v - lo) / (hi - lo);
  const g = P.goal && P.goal_reached ? C.findIndex(c => c[0] == P.goal_reached) : -1;
  box.innerHTML = `<svg width="${W}" height="150" aria-hidden="true">${gon([...all.map((c, m) => [X(m), Y(c[3])]), ...all.map((c, m) => [X(m), Y(c[2])]).reverse()], `fill="var(--acc)" opacity=".2"`)}${poly(all.map((c, m) => [X(m), Y(c[1])]), `stroke="var(--acc)" stroke-width="3"`)}
    ${g > 0 && g < all.length ? `<circle cx="${X(g)}" cy="${Y(C[g][1])}" r="6" fill="var(--bg)" stroke="var(--acc)" stroke-width="2"/>` : ""}<line class="cur" y2="150" style="stroke:var(--acc)"/><circle class="dot" r="8"/></svg>`;
  const cell = (k, v, c = "") => `<div><small>${k}</small><span class="v ${c}">${v}</span></div>`;
  const draw = () => {
    const y = +r.value, p = P.points[y], c = C[y * 12], x = X(y * 12), cy = Y(c[1]), l = box.querySelector(".cur"), d = box.querySelector(".dot");
    l.setAttribute("x1", x); l.setAttribute("x2", x); l.setAttribute("y1", cy); d.setAttribute("cx", x); d.setAttribute("cy", cy);
    setFig("proj", y ? `Dans ${pl(y, "an")}, en ${fmonth(c[0])}` : "Aujourd'hui", eur(c[1]), c[2] != c[3] ? `Entre ${eur(c[2])} et ${eur(c[3])}` : y ? "Projection" : wealth() ? "Placements" : "Patrimoine", "mut");
    r.setAttribute("aria-valuetext", `${pl(y, "an")}, ${eur(c[1])}`);
    const nw = w && w.points && w.points[y];
    $("#pjD").innerHTML = cell("En euros d'aujourd'hui", eur(p.real)) + cell("Versé d'ici là", eur(p.contributed)) + (nw ? cell("Patrimoine net", eur(nw.net)) + cell("Reste dû", eur(nw.debt)) : "") +
      (P.goal ? cell(`Objectif${P.goal_real ? ", en euros d'aujourd'hui" : ""}`, eur(P.goal)) + cell("Objectif atteint", P.goal_reached ? fmonth(P.goal_reached) : `pas en ${pl(P.years, "an")}`, P.goal_reached ? "pos" : "") : "");
  };
  r.oninput = draw; r.onchange = () => setPref("year", r.value); draw();
}

/* Repères usuels : mêmes verdicts que repTab() dans index.html, en lecture seule. Les réglages (dépenses, année du
   besoin, seuils) se font sur l'ordinateur. st : "ok" dans le repère, "w" à voir, "" non évalué. */
function repChecks() {
  const B = O.benchmarks, S = (O.settings && O.settings.targets) || {}, AL = O.allocation, here = note("Se règle dans la page Repères, sur l'ordinateur."), R = [];
  const add = (st, t, verdict, key, body) => R.push({st, t, verdict, key, body});
  /* épargne de précaution */
  const C = B.cushion, mo = C.months, miss = mo == null ? 0 : C.keep - C.value, nm = nf(0).format(C.keep_months), w = x => Math.min(100, x / 12 * 100), bad = miss > 0.5;
  add(mo == null ? "" : bad ? "w" : "ok", "Épargne de précaution",
    mo == null ? "Dépenses mensuelles non saisies" : bad ? `Il manque ${eur(miss)} pour garder ${nm} mois` : C.surplus > 0.5 ? `${eur(C.surplus)} déplaçables ailleurs` : "Réserve au complet",
    mo == null ? "" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(mo) + " mois",
    mo == null ? note(`${eur(C.value)} sur les comptes à disponibilité immédiate.`) + here :
    `<div class="meter" role="img" aria-label="${nf(1).format(mo)} mois de dépenses"><em style="left:25%;width:25%"></em><i class="${bad ? "w" : ""}" style="width:${w(mo)}%"></i></div><div class="scale"><span style="left:25%">3 mois</span><span style="left:50%">6 mois</span><span>12 mois</span></div>` +
    line("Disponible tout de suite", eur(C.value)) + line("À garder", eur(C.keep), `${nm} mois de ${eur(C.expenses)}`) + note("Repère courant : 3 mois de dépenses avec des revenus stables, 6 à 12 mois pour un revenu variable."));
  /* concentration */
  const CO = B.concentration, nl = CO.lines.length;
  const cv = [nl ? `${nl > 1 ? pl(nl, "ligne") : "Une ligne"} au-delà de ${pc0(CO.line_max)}` : "", CO.unlisted_over ? `${nl ? "non" : "Non"} coté à ${pc0(CO.unlisted)}` : ""].filter(Boolean).join(" ; ");
  add(cv ? "w" : "ok", "Concentration", cv ? cv : CO.top ? `Plus grosse ligne : ${CO.top.name}` : "Aucune ligne isolée", nl ? pc0(CO.lines[0].pct) : CO.top ? pc0(CO.top.pct) : "",
    CO.lines.map(x => line(E(x.name), pc0(x.pct), `${E(x.cls)}, ${E(x.accounts.join(", "))}`)).join("") +
    note(`Repère : ${pc0(CO.line_max)} au plus du patrimoine sur une seule ligne non diversifiée (action en direct, produit structuré, non coté), tous comptes confondus ; les fonds et ETF ne sont pas concernés. Non coté : ${pc0(CO.unlisted)} du patrimoine, pour ${pc0(CO.unlisted_max)} au plus.`));
  /* horizon */
  const H = B.horizon, rk = B.risky, rt = B.risky_target, rx = rt ?? rk, hout = !!H && rx != null && (rx < H.low - 0.001 || rx > H.high + 0.001);
  add(!H || rx == null ? "" : hout ? "w" : "ok", "Horizon et part d'actions",
    !H ? "Année du besoin non saisie" : `${rt != null ? `${pc0(rt)} dans ta cible` : `${pc0(rk)} aujourd'hui`}, ${hout ? "hors de" : "dans"} la fourchette`, H ? `${Math.round(H.low * 100)} à ${Math.round(H.high * 100)} %` : "",
    line("Actions et non coté aujourd'hui", pc0(rk)) + line("Dans ta cible", pc0(rt)) +
    note(`${H ? `Besoin de l'argent en ${H.year}${H.source == "PER" ? " (échéance du PER)" : ""}, dans ${pl(H.years, "an")} : profil ${H.profile}. ` : ""}Repère courant : moins de 3 ans en placements garantis, 3 à 8 ans en mixte, plus de 8 ans surtout en actions.`) + (H ? "" : here));
  /* tolérance */
  const ba = S.band_abs ?? 5, br = S.band_rel ?? 25, nout = AL && AL.out ? AL.out.length : 0, nt = AL ? AL.rows.filter(r => r.target != null).length : 0;
  add(!AL ? "" : nout ? "w" : "ok", "Tolérance de l'allocation", !AL ? "Pas de cible fixée" : nout ? "Hors tolérance : " + AL.out.join(", ") : "Toutes les classes sont dans la tolérance", AL ? `${nout} sur ${nt}` : "",
    note(`On rééquilibre quand une classe s'écarte de sa cible de plus de ${nf(0).format(ba)} points, ou de plus de ${nf(0).format(br)} % de sa cible si c'est moins. Entre deux, laisser faire évite des arbitrages inutiles.`) + (AL ? `<a class="btn" href="#obj/alloc">Voir l'allocation</a>` : here));
  /* plafonds */
  const CE = B.ceilings, full = CE.rows.filter(r => r.full), nu = CE.unknown.length, pc = CE.pea_combined;
  add(full.length || nu ? "w" : CE.rows.length ? "ok" : "", "Plafonds des comptes",
    [full.length ? `Plein${full.length > 1 ? "s" : ""} : ${full.map(r => r.name).join(", ")}` : "", nu ? `${pl(nu, "plafond")} non reconnu${nu > 1 ? "s" : ""}` : ""].filter(Boolean).join(" ; ") || (CE.rows.length ? "Aucun compte plein" : "Aucun compte plafonné repéré"), "",
    CE.rows.map(r => line(E(r.name), r.full ? "plein" : "reste " + eur(r.left), `${E(r.label)} : ${eur(r.cap)} ${r.base == "balance" ? "de solde" : "de versements"}${r.guessed ? ", deviné d'après le nom" : ""}${r.when ? `, plein vers ${mois(r.when)}` : ""}`, "", "", r.full ? "neg" : "")).join("") +
    (pc ? line("PEA et PEA-PME", pc.full ? "plein" : "reste " + eur(pc.left), `Plafond commun de ${eur(pc.cap)} de versements`, "", "", pc.full ? "neg" : "") : "") +
    note(nu ? `Plafond non reconnu, donc non vérifié : ${E(CE.unknown.join(", "))}. Il se choisit dans la fiche du compte, sur l'ordinateur.` : ""));
  /* garanties */
  const GA = B.guarantees, nov = GA.over.length, G = (O.settings && O.settings.limits) || {g_depots: 1e5, g_livrets: 1e5, g_titres: 7e4, g_fgap: 7e4};  // absents d'un export plus ancien
  add(!GA.rows.length ? "" : nov ? "w" : "ok", "Garantie en cas de faillite", !GA.rows.length ? "Aucun compte concerné" : nov ? "Au-delà : " + GA.over.map(x => x.institution).join(", ") : "Tout est couvert", nov ? eur(GA.over.reduce((t, x) => t + x.excess, 0)) : "",
    GA.rows.map(x => line(E(x.institution), x.excess > 0.5 ? eur(x.excess) : eur(x.value), `${E(x.label)} : ${eur(x.cap)}${x.people.length > 1 ? " par personne" : ""}, ${E(x.accounts.join(", "))}` + (x.known ? "" : ". Établissement à saisir") +
      (x.people.length > 1 || x.people[0].who != "me" ? ". " + x.people.map(q => `${E(q.label)} ${eur(q.value)}${q.excess > 0.5 ? ` (${eur(q.excess)} non couverts)` : ""}`).join(", ") : ""), x.excess > 0.5 ? "non couverts" : "", "neg", x.excess > 0.5 ? "neg" : "")).join("") +
    note(`Par personne et par établissement : ${eur(G.g_depots)} pour les dépôts, ${eur(G.g_livrets)} de plus pour Livret A, LDDS et LEP ensemble, ${eur(G.g_titres)} pour les titres d'une banque, ${eur(G.g_fgap)} pour les contrats d'un même assureur.`) +
    note(GA.missing.length ? `Sans établissement saisi, chaque compte est compté seul (${E(GA.missing.join(", "))}) : il se renseigne dans la fiche du compte, sur l'ordinateur.` : ""));
  return R;
}
function reperes() {
  if (!O.benchmarks) return fig("Repères", "—", "Absents de cet export : refais-en un depuis l'ordinateur.");
  let R = repChecks(), h; const c = R[0];
  if (c.key) { h = fig(c.t, c.key, E(c.verdict), c.st == "w" ? "warn" : "pos") + c.body; R = R.slice(1) }
  else { const n = R.filter(r => r.st == "w").length; h = fig("Repères", `${n} sur ${R.length}`, n > 1 ? "points à voir" : "point à voir", n ? "warn" : "mut") }
  return h + `<div class="folds">` + R.map(r => fold(`<span class="n">${r.t}<small class="${r.st == "w" ? "warn" : r.st == "ok" ? "pos" : "mut"}">${E(r.verdict)}</small></span><b>${E(r.key)}</b>`, r.body)).join("") + `</div>` + note("Repères courants, calculés par Cairn sur l'ordinateur. Ce ne sont pas des conseils.");
}

function allocation() {
  const A = O.allocation, cols = entries(O.by_class).map(([k]) => k), tone = c => TONE[Math.max(0, cols.indexOf(c)) % 6], P = O.scheduled, on = P ? P.rows.filter(r => r.amount > 0.005) : [];
  const row = (cls, now, tg, max, sub, warn) => `<div class="bar"><div><span class="t">${E(cls)}</span><span><b>${pc0(now)}</b>${tg != null ? ` <span class="mut">pour ${pc0(tg)}</span>` : ""}</span></div><div class="track"><i style="width:${now / max * 100}%;background:${tone(cls)}"></i>${tg != null ? `<em style="left:${tg / max * 100}%"></em>` : ""}</div>${sub ? `<small class="${warn ? "warn" : "mut"}">${sub}</small>` : ""}</div>`;
  let h;
  if (!A) {
    const e = entries(O.by_class), tot = e.reduce((s, [, v]) => s + v, 0) || 1;
    h = fig("Allocation", pl(e.length, "classe"), "Aucune cible fixée") + note("Les cibles se règlent dans la page Allocation, sur l'ordinateur.") + e.map(([k, v]) => row(k, v / tot, null, Math.max(e[0][1] / tot, .01), eur(v))).join("");
  } else {
    const rows = A.rows.filter(r => r.target != null), free = A.rows.filter(r => r.target == null), no = A.out ? A.out.length : 0, max = Math.max(...rows.flatMap(r => [r.pct, r.target]), .01) * 1.08, S = (O.settings && O.settings.targets) || {};
    h = fig("Allocation cible", no ? `${no} sur ${rows.length}` : "Dans la cible", no ? (no > 1 ? "classes hors tolérance" : "classe hors tolérance") : `${pl(rows.length, "classe")} dans la tolérance`, no ? "warn" : "pos") +
      rows.map(r => row(r.cls, r.pct, r.target, max, (Math.abs(r.gap) < 1 ? "À la cible" : r.gap > 0 ? `Il manque ${eur(r.gap)}` : `${eur(-r.gap)} au-dessus`) + (r.out ? ", hors tolérance" : "") + (r.plan ? `. À verser : ${eur(r.plan)}` : ""), r.out)).join("") +
      note(`Le trait marque ta cible, sur ${eur(A.base)} répartis.${free.length ? ` Hors cible : ${free.map(r => `${E(r.cls)} (${eur(r.value)})`).join(", ")}.` : ""}`) + note(A.amount ? `Répartition proposée pour un versement ponctuel de ${eur(A.amount)}, sans rien vendre.` : "") +
      note(A.out ? `Tolérance : ${nf(0).format(S.band_abs ?? 5)} points, ou ${nf(0).format(S.band_rel ?? 25)} % de la cible si c'est moins.` : "");
  }
  /* versements récurrents par classe ; absent des exports plus anciens */
  if (on.length) h += `<h2>Déjà programmé, ${eur(P.total)} par mois</h2>` + on.map(r => line(E(r.cls), eur(r.amount), r.target == null ? `${pc0(r.pct)} des versements` : `${pc0(r.target_pct)} des classes ciblées, pour ${pc0(r.target)} visés`)).join("");
  return h;
}

function tax() {
  const T = O.tax;
  if (!T || !T.rows) return fig("Fiscalité", "—", "Pas d'estimation fiscale dans cet export.");
  return fig(`Si tout était retiré le ${fdate(O.today)}`, eur(T.net), `${eur(T.tax)} d'impôts estimés, sur ${eur(T.gross)}`) +
    (T.gross > 0 ? `<div class="split" aria-hidden="true"><i style="flex:${Math.max(0, T.net)}"></i>${T.tax > 0 ? `<i style="flex:${T.tax}"></i>` : ""}</div>` : "") + `<div class="folds">` +
    [...T.rows].sort((a, b) => b.net - a.net).map(r => fold(`<span class="st">${stone(accStone(r.id), 38)}</span><span class="n">${E(r.name)}<small class="${r.tax ? "neg" : "mut"}">${r.tax ? "−" + eur(r.tax) : "aucun impôt"}</small></span><b>${eur(r.net)}</b>`,
      `<p>${txt(r.rule)}.</p>${r.next ? `<p class="acc-t">${fdate(r.next.date)} : ${txt(r.next.title)}</p>` : ""}${(r.warnings || []).map(w => note(txt(w[0].toUpperCase() + w.slice(1)) + ".")).join("")}`)).join("") + `</div>` +
    note("Estimation simplifiée calculée par Cairn sur l'ordinateur. Ce n'est pas un conseil fiscal.");
}

/* ---------------------------------------------------------------- bilan annuel */
let YEAR = null;  // année affichée
/* L'année en cours, ou celle qui vient de finir si l'export date de janvier. Rien dans un export plus ancien. */
const yearNow = () => { const Y = O.years || []; return Y.length ? (Y[0].partial && O.today.slice(5, 7) == "01" && Y[1]) || Y[0] : null };
function bilan() {
  const Y = O.years || [];
  if (!Y.length) return fig("Bilan annuel", "—", "years" in O ? "Il se remplit avec tes versements et tes revenus." : "Absent de cet export : refais-en un depuis l'ordinateur.");
  const y = Y.find(x => x.year == YEAR) || yearNow(), g = y.gain ?? y.since, end = y.partial ? "aujourd'hui" : "au 31 décembre";
  const cell = (k, v, c = "") => `<div><small>${k}</small><span class="v ${c}">${v}</span></div>`, est = y.est ? ", estimé" : "";
  const gain = r => r.gain != null ? Math.abs(r.gain) < .5 ? [eur(0), ""] : [seur(r.gain), sign(r.gain)] : r.since != null ? [seur(r.since), sign(r.since)] : ["—", ""];
  const why = r => [r.deposits ? `${eur(r.deposits)} versés` : "", r.withdrawals ? `${eur(r.withdrawals)} retirés` : "", r.income ? `${eur(r.income)} de revenus` : "", r.gain == null && r.since != null ? "gains depuis l'ouverture" : ""].filter(Boolean).join(", ").replace(/^g/, "G") || "Aucun mouvement";
  return fig((y.gain != null || g == null ? `Gains de ${y.year}` : `Gains cumulés fin ${y.year}`) + (y.partial ? ", année en cours" : "") + est, g == null ? "—" : seur(g),
      y.gain != null ? (y.rate == null ? "" : `${pct(y.rate)} du capital moyen placé`) + (perfOf(y.year) ? `${y.rate == null ? "" : ". "}Sur un Livret A : ${seur(perfOf(y.year).livret.gain)}` : "") : g != null ? `La valeur au 31 décembre ${y.year - 1} n'est pas connue` : "Valeur des comptes inconnue à cette époque", g == null ? "mut" : sign(g)) +
    (Y.length > 1 ? seg("year", Y.slice(0, 4).reverse().map(x => [x.year, x.year]), y.year) : "") +
    `<div class="cells">` + cell(`Début ${y.year}`, eur(y.start)) + cell(`Valeur ${end}`, eur(y.end)) + cell("Versé", eur(y.deposits)) + cell("Retiré", eur(y.withdrawals)) + cell("Revenus perçus", eur(y.income)) + `</div>` +
    `<h2>Par compte</h2>` + y.accounts.map(r => line(E(r.name), r.end == null ? "—" : eur(r.end), r.tracked ? why(r) + (r.est ? ", estimé" : "") : `${eur(r.income)} de revenus, performance non suivie`, r.tracked ? gain(r)[0] : "", gain(r)[1] || "mut")).join("") +
    (Y.length > 1 ? `<h2>Toutes les années</h2>` + Y.map(r => `<button type="button" class="go" data-yr="${r.year}"><span><span class="t">${r.year}</span><small class="mut">${why(r)}</small></span><b class="${gain(r)[1]}">${gain(r)[0]}</b></button>`).join("") : "") +
    note("Comptes dont la performance est suivie ; les livrets ne comptent que pour leurs revenus. Une valeur enregistrée à moins de 15 jours du 31 décembre en tient lieu.");
}
function bindYear() {
  const b = $("#sheetB"), show = y => { YEAR = +y; const s = b.scrollTop; route(); b.scrollTop = s };
  b.querySelectorAll('[data-seg="year"]').forEach(x => x.onclick = () => { glide(b, () => show(x.dataset.v)); const n = b.querySelector(`[data-seg="year"][data-v="${YEAR}"]`); if (n) n.focus({preventScroll: true}) });
  b.querySelectorAll("[data-yr]").forEach(x => x.onclick = () => { show(x.dataset.yr); b.scrollTop = 0 });
}

/* ---------------------------------------------------------------- retraite : simulation faite par le desktop, en euros d'aujourd'hui */
const retDur = m => m >= 12 ? pl(Math.floor(m / 12), "an") : `${m} mois`;
/* Réponse courte : [chiffre, ton]. */
function retAnswer(R, x) {
  if (!(R.spend > 0)) return [`${eur(x.spend)} / mois`, ""];
  if (!R.draw[0] && !R.draw[1]) return ["Couvert", "pos"];
  return [x.until ? `Jusqu'en ${x.until.slice(0, 4)}` : `Plus de ${R.max_years} ans`, x.covers ? "" : "neg"];
}
function retLine() {
  const R = O.retirement; if (!R) return "Année de départ à saisir sur l'ordinateur";
  const a = retAnswer(R, R.scenarios.mid)[0];
  return `Départ en ${R.start.slice(0, 4)} : ${R.spend > 0 ? a[0].toLowerCase() + a.slice(1) : `${a} possibles`}`;
}
function retraite() {
  const R = O.retirement;
  if (!R) return fig("Retraite", "—", "retirement" in O ? "Saisis une année de départ dans la page Projection, sur l'ordinateur." : "Absente de cet export : refais-en un depuis l'ordinateur.");
  const C = R.scenarios, m = C.mid, need = R.spend > 0, none = need && !R.draw[0] && !R.draw[1], [v, c] = retAnswer(R, m), S = O.settings.projection, late = R.wait > 0;
  const cell = (k, v) => `<div><small>${k}</small><span class="v">${v}</span></div>`;
  return fig(`Départ ${R.now ? "dès maintenant" : "en " + fmonth(R.start)}`, v, !need ? `Dépense possible pendant ${pl(R.years, "an")}` : none ? "Tes revenus suffisent à tes dépenses" : `${m.until ? `${retDur(m.months)}, pour ${pl(R.years, "an")} à couvrir` : `Pour ${pl(R.years, "an")} à couvrir`}`, c || "mut") +
    `<div class="cells">` + (need ? cell("Dépenses par mois", eur(R.spend)) + cell(`Possible sur ${pl(R.years, "an")}`, eur(m.spend)) : "") + cell("Épargne au départ", eur(m.start)) +
      (R.pension ? cell(late ? `Pension dès ${R.pension_start.slice(0, 4)}` : "Pension", eur(R.pension)) : "") + (R.income ? cell("Autres revenus", eur(R.income)) : "") + `</div>` +
    (need && m.stuck >= 1 && !m.covers ? note(`En ${m.until.slice(0, 4)}, ${eur(m.stuck)} seraient encore bloqués.`) : "") +
    `<h2>Épargne au fil du temps</h2><div id="rtC" class="plot"></div><div class="key"><span><i></i>Central</span><span><i class="x"></i>Baisse de 30 % au départ</span></div>` +
    `<h2>Selon les rendements</h2>` + [["mid", "Central"], ["low", "Rendements bas"], ["high", "Rendements hauts"], ["crash", "Baisse de 30 % au départ"]].map(([k, l]) => {
      const x = C[k], a = retAnswer(R, x); return line(l, need ? a[0] : eur(x.spend), `${eur(x.start)} au départ`, need ? `${eur(x.spend)} / mois possibles` : "par mois", "mut", need ? a[1] : "") }).join("") +
    (R.locked.length ? `<h2>Bloqué au départ</h2>` + R.locked.map(x => line(E(x.name), eur(x.value), `Jusqu'en ${fmonth(x.month)}`)).join("") : "") +
    (R.undated.length ? note(`Sans date de retraite saisie, donc supposé disponible dès le départ : ${E(R.undated.join(", "))}.`) : "") +
    note(`Tout est en euros d'aujourd'hui. Inflation ${pct1(+String(S.inflation).replace(",", "."))}, rendement après le départ ${pct1(+String(S.retire_return).replace(",", "."))}, impôts ${pct1(R.tax * 100)} de chaque retrait. Immobilier non compté. Les hypothèses se règlent dans la page Projection, sur l'ordinateur. Ce n'est pas une prévision.`);
}
function retChart() {
  const box = $("#rtC"), R = O.retirement; if (!box || !R) return;
  const P = R.points, W = box.clientWidth, H = 190, end = P.at(-1).m || 1, hi = Math.max(...P.map(p => Math.max(p.high, p.mid)), 1), X = m => W * m / end, Y = v => 24 + (H - 48) * (1 - v / hi), pts = (k, A = P) => A.map(p => [X(p.m), Y(p[k])]);
  const mark = (m, l) => { const x = X(m), e = x > W - 70; return `<line x1="${x}" x2="${x}" y1="20" y2="${H - 24}" stroke="var(--mut)" stroke-dasharray="2 3"/><text x="${x + (e ? -5 : 5)}" y="13" text-anchor="${e ? "end" : "start"}">${l}</text>` };
  const pm = R.months + R.wait, both = R.wait > 0 && pm <= end && X(pm) - X(R.months) > 58;
  box.innerHTML = `<svg width="${W}" height="${H}" font-size="13" fill="var(--mut)" role="img" aria-label="Épargne : ${eur(R.scenarios.mid.start)} au départ, ${eur(P.at(-1).mid)} à la fin">
    ${gon([...pts("high"), ...pts("low").reverse()], `fill="var(--acc)" opacity=".18"`)}<line x1="0" x2="${W}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--line)"/>
    ${mark(R.months, "départ")}${both ? mark(pm, "pension") : ""}${poly(pts("crash", P.filter(p => p.crash != null)), `stroke="var(--mut)" stroke-width="2" stroke-dasharray="5 4"`)}${poly(pts("mid"), `stroke="var(--acc)" stroke-width="3"`)}
    <text x="0" y="${H - 5}">${P[0].month.slice(0, 4)}</text><text x="${W}" y="${H - 5}" text-anchor="end">${P.at(-1).month.slice(0, 4)}</text></svg>`;
}

/* ---------------------------------------------------------------- calendrier */
/* Début de l'attente d'un jalon : première mensualité d'un crédit, lancement d'un produit structuré, dernier anniversaire
   d'un compte à terme, sinon ouverture du compte. null si l'export ne le dit pas : le jalon s'affiche alors sans jauge.
   L'export le donne (start) ; la suite ne sert qu'aux exports faits avant. */
function startOf(m) {
  if ("start" in m) return m.start;
  const loan = ((O.wealth && O.wealth.loans) || []).find(l => l.id === m.account_id), a = O.accounts.find(x => x.id === m.account_id);
  if (loan) return loan.first || null;
  if (!a) return null;
  if (m.kind == "retrait") { const d = D(m.date); return `${d.getFullYear() - 1}${m.date.slice(4)}`.replace("-02-29", "-02-28") }
  const p = a.positions.find(q => m.title.endsWith(" : " + q.name));
  return p ? (p.struct && p.struct.terms && p.struct.terms.start) || null : a.opened || null;
}
function calendar() {
  const M = O.milestones || [], today = new Date(new Date().toDateString() + " 12:00"), next = M.findIndex(m => !m.overdue && D(m.date) >= today);
  const kind = m => m.kind == "echeance" ? "Échéance" : m.kind == "observation" ? (m.likely ? "Rappel probable" : "Observation") : m.kind == "retrait" ? "Sortie sans pénalité" : "Fiscalité";
  if (!M.length) return `<div class="head"><h1>Calendrier</h1><p class="mut">Aucune date à venir : saisis les dates d'ouverture et les échéances dans Cairn, sur l'ordinateur.</p></div>`;
  return `<div class="head"><h1>Calendrier</h1><p class="mut">${next < 0 ? pl(M.length, "jalon") : "Prochain jalon " + delay(M[next].date)}</p></div><div class="ripe">` + M.map((m, i) => {
    const s = startOf(m), a = s && +D(s), b = +D(m.date), f = s && b > a ? Math.max(0, Math.min(1, (today - a) / (b - a))) : m.overdue ? 1 : null, w = 46;
    return `<details${i == Math.max(next, 0) ? " open" : ""}><summary><span class="hd"><span class="t">${E(m.title)}</span>${f == null ? "" : `<b>${Math.floor(f * 100)} %</b>`}</span>
      ${f == null ? "" : `<span class="bar2${m.overdue ? " late" : ""}" style="--f:${f.toFixed(4)}"><i></i><u style="left:clamp(4px, calc(${(f * 100).toFixed(2)}% - ${w / 2 - 4}px), calc(100% - ${w - 4}px));width:${w - 8}px"></u>${stone(accStone(m.account_id), w, `left:clamp(0px, calc(${(f * 100).toFixed(2)}% - ${w / 2}px), calc(100% - ${w}px))`)}</span>`}
      <span class="ft"><span>${fdate(m.date)}</span><span class="${m.overdue ? "neg" : ""}">${m.overdue ? "dépassé" : delay(m.date)}</span></span></summary>
      <div class="in"><p>${txt(m.detail)}</p>${note(`${kind(m)}, ${E(m.account)}${m.value ? `, ${eur(m.value)}` : ""}${s ? `. Jauge depuis le ${fdate(s)}` : ""}`)}</div></details>`;
  }).join("") + `</div>`;
}

/* ---------------------------------------------------------------- démarrage */
$("#bMenu").onclick = () => {
  const enc = !!storedEnc();
  $("#menuInfo").textContent = DATA ? `Export ${enc ? "chiffré " : "non chiffré "}du ${fdate(DATA.exported)}${DATA.file ? ` (${DATA.file})` : ""}, ouvert le ${new Date(DATA.loaded).toLocaleDateString("fr-FR", {day: "numeric", month: "short", year: "numeric"})}.` : "";
  $("#bLock").hidden = !enc;
  $("#menu").style.transform = ""; recede(); $("#menu").showModal();
};
$("#bHide").onclick = () => { HIDE = !HIDE; setPref("hide", HIDE ? 1 : 0); refresh(); toast(HIDE ? "Montants masqués" : "Montants affichés", 1600) };
$("#bClose").onclick = () => $("#menu").close();
$("#menu").onclick = e => { if (e.target === $("#menu")) $("#menu").close() };
$("#fMenu").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
$("#bForget").onclick = forget;
$("#bLock").onclick = lock;
$("#bSheet").onclick = leaveSheet;
$("#sheet").onclick = e => { if (e.target === $("#sheet")) leaveSheet() };
$("#sheet").addEventListener("cancel", e => { e.preventDefault(); leaveSheet() });
dragToClose($("#sheet"), $("#sheetH"), leaveSheet);
dragToClose($("#menu"), $("#menuH"), () => $("#menu").close());
/* L'en-tête ne devient du verre que lorsque la page passe dessous. */
const onTop = () => document.documentElement.classList.toggle("scrolled", scrollY > 8);
window.addEventListener("scroll", onTop, {passive: true}); onTop();
window.addEventListener("hashchange", route);
window.addEventListener("storage", e => { if (e.key == STORE || e.key == STORE_ENC) { DATA = O = BASE = null; restore(); route() } });
restore(); route();
if ("serviceWorker" in navigator && location.protocol != "file:") navigator.serviceWorker.register("sw.js").catch(() => {});

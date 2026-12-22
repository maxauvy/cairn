/* Cairn mobile : lecteur en lecture seule d'un export Cairn (python3 cairn.py export, ou « Exporter » dans le tableau de bord).
   L'export porte sous "view" le tableau de bord déjà calculé par le desktop (build() dans cairn.py) : rien n'est recalculé ici.
   Export chiffré (« Exporter chiffré » du tableau de bord) : gardé chiffré dans localStorage, déchiffré à l'ouverture avec la
   phrase de passe ; le contenu déchiffré ne vit que dans sessionStorage (effacé à la fermeture de l'onglet ou de l'app).
   Export en clair : gardé tel quel dans localStorage. La page ne fait aucune requête hors de son propre site. */
"use strict";
const STORE = "cairn.mobile.data", STORE_ENC = "cairn.mobile.enc", PREF = "cairn.mobile.";
const $ = s => document.querySelector(s);
const E = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const nf = (d) => new Intl.NumberFormat("fr-FR", {minimumFractionDigits: d, maximumFractionDigits: d});
const eur = (x, d = 0) => x == null ? "—" : nf(d).format(x) + " €";
const seur = (x, d = 0) => x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + nf(d).format(Math.abs(x)) + " €";
const pct = x => x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + nf(1).format(Math.abs(x * 100)) + " %";
const pct1 = x => x == null ? "—" : nf(1).format(x) + " %";
const qty = x => x == null ? "—" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 4}).format(x);
const sign = x => x == null ? "" : x > 0 ? "pos" : x < 0 ? "neg" : "";
const D = s => new Date(s + "T12:00");
const fdate = s => s ? D(s).toLocaleDateString("fr-FR", {day: "numeric", month: "short", year: "numeric"}) : "";
const fmonth = s => s ? new Date(s + "-15T12:00").toLocaleDateString("fr-FR", {month: "long", year: "numeric"}) : "";
const COL = ["#2D6A5C", "#B08A4E", "#4F6D8A", "#A9573B", "#7C8B5A", "#8A7FA0", "#9AA4A2", "#5E9C9A"];
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const entries = obj => Object.entries(obj || {}).filter(([, v]) => v > 0.5).sort((a, b) => b[1] - a[1]);
const pref = (k, d) => localStorage.getItem(PREF + k) ?? d;
const setPref = (k, v) => localStorage.setItem(PREF + k, v);
const CHEV = `<svg class="chev" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18l6-6-6-6"/></svg>`;

let DATA = null;  // {view, exported, file, loaded}
let O = null;     // DATA.view
let flowsAll = false;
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
  DATA = d; O = d.view; flowsAll = false; PENDING = null;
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
  sessionStorage.removeItem(STORE); DATA = O = null; $("#menu").close(); route(); toast("Verrouillé");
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
  DATA = O = null; $("#menu").close(); location.hash = ""; route(); toast("Données effacées");
}

/* ---------------------------------------------------------------- navigation (#over, #acc, #acc/<id>, #obj, #cal) */
function route() {
  const h = decodeURIComponent(location.hash.slice(1)), [tab, arg] = h.split("/");
  const locked = !!PENDING || (!O && !!storedEnc()), has = !!O && !PENDING;
  $("#tabs").hidden = !has; $("#bMenu").hidden = !has;
  if (!has) { $("#stamp").innerHTML = ""; $("#main").innerHTML = locked ? unlockScreen() : welcome(); locked ? bindUnlock() : bindWelcome(); return }
  stamp();
  const t = ["over", "acc", "obj", "cal"].includes(tab) ? tab : "over";
  document.querySelectorAll("#tabs a").forEach(a => {
    const on = a.dataset.t == t; a.classList.toggle("on", on);
    on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  });
  const m = $("#main");
  if (t == "over") { m.innerHTML = overview(); bindOverview() }
  else if (t == "acc") { m.innerHTML = arg ? account(arg) : accounts(); bindAccount() }
  else if (t == "obj") { m.innerHTML = objectives(); bindSeg() }
  else m.innerHTML = calendar();
  if (route.last !== h) { window.scrollTo(0, 0); route.last = h }
}

function stamp() {
  const days = Math.round((Date.now() - D(O.today)) / 864e5);
  $("#stamp").innerHTML = `Données au <b>${E(fdate(O.today))}</b>` + (days > 30 ? `<br><span class="warn">il y a ${days} jours</span>` : "");
}

/* ---------------------------------------------------------------- déverrouillage d'un export chiffré */
function unlockScreen() {
  return `<div class="welcome">
  <svg width="56" height="56" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="color:var(--acc)"><rect x="4.5" y="10.5" width="15" height="10" rx="2.5"/><path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/></svg>
  <h2>Export chiffré</h2>
  <p>Saisis la phrase de passe choisie au moment de l'export.</p>
  <form class="unlock" id="fUnlock">
    <input type="text" name="username" value="Cairn" autocomplete="username" hidden>
    <input type="password" id="uP" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="Phrase de passe" aria-label="Phrase de passe" required>
    <button class="btn p" id="uOk" type="submit">Déverrouiller</button>
  </form>
  <p class="note">Le déchiffrement se fait sur ce téléphone. Les données restent chiffrées dans le navigateur ; la phrase de passe est redemandée à chaque ouverture de l'app.</p>
  <div class="stack" style="max-width:340px;margin:22px auto 0">${PENDING ? `<button class="btn" type="button" id="uCancel">Annuler</button>`
    : `<label class="btn file">Ouvrir un autre export<input type="file" accept=".json,application/json" id="fOpen"></label><button class="btn danger" type="button" id="uForget">Effacer les données de ce téléphone</button>`}</div></div>`;
}
function bindUnlock() {
  const f = $("#fUnlock"), b = $("#uOk");
  f.onsubmit = async e => {
    e.preventDefault(); const p = $("#uP").value.trim(); if (!p) return;
    b.disabled = true; b.textContent = "Déchiffrement…";
    try { await unlock(p) }
    catch (err) { toast(err.message, 5000); b.disabled = false; b.textContent = "Déverrouiller"; $("#uP").select() }
  };
  if ($("#uCancel")) $("#uCancel").onclick = () => { PENDING = null; restore(); route() };
  if ($("#fOpen")) $("#fOpen").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
  if ($("#uForget")) $("#uForget").onclick = forget;
  setTimeout(() => $("#uP") && $("#uP").focus(), 50);
}

/* ---------------------------------------------------------------- accueil (aucune donnée) */
function welcome() {
  return `<div class="welcome">
  <svg width="64" height="64" viewBox="0 0 32 32" aria-hidden="true"><rect x="4" y="22" width="24" height="7" rx="3.5" fill="#2D6A5C"/><rect x="7" y="14.5" width="17" height="6.5" rx="3.25" fill="#B08A4E"/><rect x="10.5" y="7.5" width="11" height="6" rx="3" fill="#4F6D8A"/><rect x="13" y="2" width="6" height="5" rx="2.5" fill="#A9573B"/></svg>
  <h2>Ton patrimoine, dans la poche</h2>
  <p>Cette page affiche, en lecture seule, un export de Cairn fait sur ton ordinateur.</p>
  <div class="drop" id="drop">
    <label class="btn p file">Ouvrir un export Cairn<input type="file" accept=".json,application/json" id="fOpen"></label>
    <p class="note">Le fichier est lu et gardé dans ce navigateur, sur ce téléphone. Il n'est envoyé nulle part.</p>
  </div></div>
  <div class="card"><h3>Obtenir l'export</h3><ol class="steps">
    <li>Sur l'ordinateur, dans le tableau de bord Cairn : « Exporter » sous l'en-tête, puis « Exporter chiffré » avec une phrase de passe.</li>
    <li>Envoie le fichier sur ton téléphone (AirDrop, iCloud Drive…). Chiffré, il est illisible sans la phrase de passe.</li>
    <li>Ouvre-le ici avec le bouton ci-dessus et saisis la phrase de passe. Pour mettre à jour, refais un export et ouvre-le à la place.</li>
  </ol>
  <p class="note">Astuce : ajoute cette page à l'écran d'accueil (Partager → « Sur l'écran d'accueil ») pour l'ouvrir comme une app, même hors connexion.</p></div>`;
}
function bindWelcome() {
  $("#fOpen").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
  const d = $("#drop");
  d.ondragover = e => { e.preventDefault(); d.classList.add("over") };
  d.ondragleave = () => d.classList.remove("over");
  d.ondrop = e => { e.preventDefault(); d.classList.remove("over"); openFile(e.dataTransfer.files[0]) };
}

/* ---------------------------------------------------------------- vue d'ensemble */
function banners() {
  let b = "";
  if (O.incomplete && O.incomplete.length) b += `<div class="banner">Comptes à compléter (hors plus-values) : ${E(O.incomplete.join(", "))}.</div>`;
  const stale = O.accounts.flatMap(a => a.positions).filter(p => p.stale).length;
  if (stale) b += `<div class="banner">${stale} cours automatique${stale > 1 ? "s avaient" : " avait"} plus de 7 jours au moment de l'export.</div>`;
  (O.milestones || []).filter(m => (m.overdue || m.days <= 183) && (m.kind != "observation" || m.likely)).slice(0, 3).forEach(m =>
    b += `<div class="banner">${m.overdue ? "Échéance dépassée" : "Le " + E(fdate(m.date))} : <b>${E(m.title)}</b> (${E(m.account)}). <a href="#cal">Calendrier</a></div>`);
  return b;
}

function overview() {
  const g = O.tracked_gain, gp = O.tracked_gain_pct;
  let h = `<div class="card hero"><div class="lbl">Patrimoine total</div><div class="big">${eur(O.total)}</div>`;
  if (O.tracked_invested) h += `<span class="chip ${sign(g)}">${seur(g)} · ${pct(gp)}</span>`;
  h += `<div class="kpis">
    <div><span>Versé sur les investissements</span><b>${eur(O.tracked_invested)}</b></div>
    <div><span>Performance annualisée</span><b class="${sign(O.irr)}">${O.irr == null ? "—" : pct(O.irr)}</b></div>
    <div><span>Épargne programmée</span><b>${O.monthly ? eur(O.monthly) + " / mois" : "—"}</b></div>
    <div><span>Comptes</span><b>${O.accounts.length}</b></div></div>`;
  if (O.irr == null && O.tracked_invested) h += `<p class="note">Performance annualisée affichée quand la moitié du capital a plus d'un an.</p>`;
  h += `</div>` + banners();

  /* courbe : passé et projection */
  const P = O.projection, maxY = P && P.curve ? Math.floor((P.curve.length - 1) / 12) : 0;
  const opts = [["Passé", 0], ["3 ans", 3], ["10 ans", 10], [maxY + " ans", maxY]].filter((o, i, a) => o[1] <= maxY && a.findIndex(x => x[1] == o[1]) == i);
  let hz = +pref("hz", 3); if (!opts.some(o => o[1] == hz)) hz = opts.length > 1 ? opts[1][1] : 0;
  h += `<div class="card"><div class="head"><div><h2>Profil de l'ascension</h2><p class="sub" id="hNote"></p></div></div>
    ${opts.length > 1 ? `<div class="seg" role="group" aria-label="Horizon" data-seg="hz">${opts.map(([l, v]) => `<button type="button" data-v="${v}" class="${v == hz ? "on" : ""}" aria-pressed="${v == hz}">${l}</button>`).join("")}</div>` : ""}
    <div class="chart"><canvas id="cH" role="img" aria-label="Évolution du patrimoine et projection"></canvas><div class="tip" id="tip"></div></div>
    <div class="key" id="hKey"></div></div>`;

  /* répartition */
  const sp = pref("split", "cls"), src = {cls: O.by_class, kind: O.by_kind, avail: O.by_avail}[sp] || O.by_class;
  const e = entries(src), tot = e.reduce((s, [, v]) => s + v, 0) || 1;
  h += `<div class="card"><h2>Répartition</h2>
    <div class="seg" role="group" aria-label="Répartition" data-seg="split">${[["cls", "Par classe"], ["kind", "Par enveloppe"], ["avail", "Disponibilité"]].map(([k, l]) => `<button type="button" data-v="${k}" class="${k == sp ? "on" : ""}" aria-pressed="${k == sp}">${l}</button>`).join("")}</div>
    <div class="stackbar" aria-hidden="true">${e.map(([k, v], i) => `<i style="flex:${v};background:${COL[i % COL.length]}"></i>`).join("")}</div>
    <div class="legend">${e.map(([k, v], i) => `<div><span><b class="dot" style="background:${COL[i % COL.length]}"></b>${E(k)}</span><span>${eur(v)}<em>${nf(0).format(v / tot * 100)} %</em></span></div>`).join("")}</div></div>`;
  return h;
}

function bindSeg() {
  document.querySelectorAll("[data-seg]").forEach(g => g.querySelectorAll("button").forEach(b => b.onclick = () => {
    setPref(g.dataset.seg, b.dataset.v); const y = window.scrollY; route(); window.scrollTo(0, y);
  }));
}
function bindOverview() {
  bindSeg(); chart();
  clearTimeout(bindOverview.t);
  window.onresize = () => { clearTimeout(bindOverview.t); bindOverview.t = setTimeout(() => $("#cH") && chart(), 150) };
}

/* Courbe : photos du patrimoine (history), puis projection mois par mois avec sa fourchette. Temps compté en mois. */
const mi = s => { const [y, m, d] = s.split("-").map(Number); return y * 12 + m - 1 + ((d || 15) - 1) / 30.4 };
const kfmt = v => Math.abs(v) >= 1e6 ? nf(2).format(v / 1e6) + " M€" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(v / 1000) + " k€";
const mlabel = t => new Date(Math.floor(t / 12), Math.floor(t % 12), 15).toLocaleDateString("fr-FR", {month: "short", year: "numeric"});
function chart() {
  const c = $("#cH"); if (!c) return;
  const H = O.history || [], P = O.projection, C = (P && P.curve) || [], tip = $("#tip");
  const maxY = Math.floor((C.length - 1) / 12);
  let HZ = +pref("hz", 3); if (HZ > maxY || ![0, 3, 10, maxY].includes(HZ)) HZ = maxY >= 3 ? 3 : maxY;
  const past = H.length >= 2, now = mi(O.today);
  if (!past && !HZ) { c.hidden = true; $("#hNote").textContent = "La courbe se construit au fil des jours, avec les photos du patrimoine prises par Cairn."; return }
  c.hidden = false;
  const PH = past ? H.map(h => ({t: mi(h.date), v: h.total, inv: h.tracked_invested, d: h.date})) : [];
  const F = HZ ? C.slice(0, HZ * 12 + 1).map((r, m) => ({t: now + m, v: r[1], lo: r[2], hi: r[3], k: r[0]})) : [];
  const t0 = past ? Math.min(PH[0].t, now) : now, t1 = HZ ? now + HZ * 12 : Math.max(PH[PH.length - 1].t, t0 + 1);
  const hasInv = PH.some(p => p.inv);
  const k = [`<span><i></i>patrimoine</span>`];
  if (hasInv) k.push(`<span><i class="d"></i>versé</span>`);
  if (HZ) { k.push(`<span><i style="border-top-style:dashed"></i>projection</span>`); if (F.some(p => p.hi != p.lo)) k.push(`<span><i class="f"></i>fourchette</span>`) }
  $("#hKey").innerHTML = k.join("");
  $("#hNote").textContent = (past ? `${H.length} relevés depuis le ${fdate(H[0].date)}.` : "") + (HZ ? " Projection selon les hypothèses réglées sur l'ordinateur, pas une prévision." : "");

  const dpr = window.devicePixelRatio || 1, W = c.clientWidth, Hh = c.clientHeight; if (!W) return;
  c.width = W * dpr; c.height = Hh * dpr; const x = c.getContext("2d"); x.setTransform(dpr, 0, 0, dpr, 0, 0);
  x.font = "11px " + css("--sans");
  const pl = 46, pr = 6, pt = 8, pb = 22;
  const X = t => pl + (W - pl - pr) * (t - t0) / ((t1 - t0) || 1);
  const vals = [...PH.flatMap(p => p.inv ? [p.v, p.inv] : [p.v]), ...F.flatMap(p => [p.lo, p.hi])];
  let lo = Math.min(...vals), hi = Math.max(...vals); if (hi - lo < 1) { hi += 1; lo -= 1 }
  const pad = (hi - lo) * .08; lo = Math.max(0, lo - pad); hi += pad;
  const Y = v => pt + (Hh - pt - pb) * (1 - (v - lo) / (hi - lo));
  const ink = css("--mut"), line = css("--line"), acc = css("--acc");
  /* grille */
  x.strokeStyle = line; x.fillStyle = ink; x.lineWidth = 1; x.textAlign = "right"; x.textBaseline = "middle";
  for (let i = 0; i <= 3; i++) { const v = lo + (hi - lo) * i / 3, y = Math.round(Y(v)) + .5; x.beginPath(); x.moveTo(pl, y); x.lineTo(W - pr, y); x.stroke(); x.fillText(kfmt(v), pl - 6, y) }
  x.textAlign = "center"; x.textBaseline = "alphabetic";
  const span = t1 - t0, step = span > 120 ? 60 : span > 48 ? 24 : span > 18 ? 12 : span > 6 ? 3 : 1;
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) {
    const lbl = step >= 12 ? String(Math.floor(t / 12)) : mlabel(t);
    x.fillText(lbl, Math.min(Math.max(X(t), pl + 14), W - pr - 14), Hh - 6);
  }
  /* fourchette et projection */
  if (F.length) {
    x.fillStyle = acc + "2E"; x.beginPath(); F.forEach((p, i) => i ? x.lineTo(X(p.t), Y(p.hi)) : x.moveTo(X(p.t), Y(p.hi)));
    [...F].reverse().forEach(p => x.lineTo(X(p.t), Y(p.lo))); x.closePath(); x.fill();
    x.strokeStyle = acc; x.lineWidth = 2; x.setLineDash([5, 4]); x.beginPath(); F.forEach((p, i) => i ? x.lineTo(X(p.t), Y(p.v)) : x.moveTo(X(p.t), Y(p.v))); x.stroke(); x.setLineDash([]);
  }
  /* passé */
  if (hasInv) { x.strokeStyle = ink; x.lineWidth = 1.2; x.setLineDash([3, 3]); x.beginPath(); PH.filter(p => p.inv).forEach((p, i) => i ? x.lineTo(X(p.t), Y(p.inv)) : x.moveTo(X(p.t), Y(p.inv))); x.stroke(); x.setLineDash([]) }
  if (PH.length) { x.strokeStyle = acc; x.lineWidth = 2.2; x.lineJoin = "round"; x.beginPath(); PH.forEach((p, i) => i ? x.lineTo(X(p.t), Y(p.v)) : x.moveTo(X(p.t), Y(p.v))); x.stroke() }
  x.fillStyle = acc; x.beginPath(); x.arc(X(now), Y(O.total), 3.5, 0, 7); x.fill();

  /* info-bulle au doigt */
  const pts = [...PH.map(p => ({t: p.t, y: Y(p.v), h: `<b>${eur(p.v)}</b><br>${fdate(p.d)}`})),
    ...F.slice(1).map(p => ({t: p.t, y: Y(p.v), h: `<b>${eur(p.v)}</b> · ${mlabel(p.t)}` + (p.hi != p.lo ? `<br>entre ${kfmt(p.lo)} et ${kfmt(p.hi)}` : "")}))];
  const show = ev => {
    const r = c.getBoundingClientRect(), cx = (ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left;
    let best = null; pts.forEach(p => { const d = Math.abs(X(p.t) - cx); if (!best || d < best.d) best = {d, p} });
    if (!best) return;
    tip.innerHTML = best.p.h; tip.style.display = "block";
    const w = tip.offsetWidth, px = Math.min(Math.max(X(best.p.t), w / 2), W - w / 2);
    tip.style.left = px + "px"; tip.style.top = Math.max(0, best.p.y - tip.offsetHeight - 10) + "px";
  };
  c.onpointerdown = c.onpointermove = show;
  c.ontouchmove = show;
  c.onpointerleave = () => tip.style.display = "none";
  c.onpointerup = ev => { if (ev.pointerType != "mouse") setTimeout(() => tip.style.display = "none", 1800) };
}

/* ---------------------------------------------------------------- comptes */
const perf = a => a.gain == null ? `<small class="mut">non suivi</small>` : `<small class="${sign(a.gain)}">${seur(a.gain)}${a.gain_pct != null ? " · " + pct(a.gain_pct) : ""}</small>`;
const accCol = id => COL[Math.max(0, O.accounts.findIndex(a => a.id == id)) % COL.length];

function accounts() {
  const tot = O.total || 1;
  return `<div class="sect">${O.accounts.length} compte${O.accounts.length > 1 ? "s" : ""} · ${eur(O.total)}</div>
  <div class="card flush"><ul class="list">${O.accounts.map(a => `<li><a class="row" href="#acc/${encodeURIComponent(a.id)}">
    <span class="swatch" style="background:${accCol(a.id)}"></span>
    <div class="l"><div class="t">${E(a.name)}${a.status != "ok" ? `<span class="tag">à compléter</span>` : ""}</div>
    <div class="x">${E(a.kind)} · ${E(a.avail)} · ${nf(0).format(a.value / tot * 100)} %</div></div>
    <div class="r"><b>${eur(a.value)}</b>${perf(a)}</div>${CHEV}</a></li>`).join("")}</ul></div>`;
}

function structLine(s) {
  if (!s) return "";
  const bits = [];
  if (s.missing && s.missing.length) return `<div class="s">Conditions incomplètes.</div>`;
  if (s.underlying_name && s.ratio != null) bits.push(`${E(s.underlying_name)} à ${pct1(s.ratio)} du niveau initial`);
  if (s.next_fixed) bits.push(`coupon garanti le ${fdate(s.next_fixed)}`);
  if (s.next_obs) bits.push(`observation le ${fdate(s.next_obs)}` + (s.next_barrier != null ? `, barrière ${pct1(s.next_barrier)}` : "") +
    (s.next_likely ? ` : <span class="warn">rappel probable à ${pct1(s.next_pct)}</span>` : ""));
  return bits.length ? `<div class="s">${bits.join(" · ")}</div>` : "";
}

function account(id) {
  const a = O.accounts.find(x => x.id == id);
  if (!a) return `<a class="back" href="#acc">‹ Comptes</a><div class="card"><p>Ce compte n'est pas dans l'export chargé.</p></div>`;
  let h = `<a class="back" href="#acc">‹ Comptes</a>
  <div class="card hero"><div class="lbl">${E(a.kind)} · ${E(a.avail)}</div><h2 style="font-size:22px;margin-top:2px">${E(a.name)}</h2>
  <div class="big" style="font-size:32px;margin-bottom:8px">${eur(a.value, 2)}</div>
  ${a.gain != null ? `<span class="chip ${sign(a.gain)}">${seur(a.gain, 2)}${a.gain_pct != null ? " · " + pct(a.gain_pct) : ""}</span>` : ""}
  <dl class="dl">`;
  const dl = (k, v) => v == null || v === "" ? "" : `<dt>${k}</dt><dd>${v}</dd>`;
  h += dl("Versements nets", a.track_perf ? eur(a.invested, 2) : null) +
    dl("Performance annualisée", a.irr != null ? `<span class="${sign(a.irr)}">${pct(a.irr)}</span>` : null) +
    dl("Liquidités", a.cash ? eur(a.cash, 2) : null) +
    dl("Versement programmé", a.monthly ? eur(a.monthly) + " / mois" : null) +
    dl("Ouvert le", a.opened ? fdate(a.opened) : null) +
    dl("Échéance", a.maturity ? fdate(a.maturity) : null);
  h += `</dl>${a.status != "ok" ? `<p class="note">Compte à compléter : il n'entre pas dans les plus-values.</p>` : ""}${a.note ? `<p class="note">${E(a.note)}</p>` : ""}</div>`;

  if (a.positions.length) {
    h += `<div class="sect">Supports</div><div class="card flush">` + a.positions.map(p => {
      const cost = p.avg_cost ? p.avg_cost * p.qty : null;
      return `<div class="pos-card"><div class="top"><div class="t">${E(p.name)}${p.stale ? `<span class="tag">cours ancien</span>` : ""}</div><b>${eur(p.value, 2)}</b></div>
      <div class="top x"><span>${qty(p.qty)} × ${eur(p.price, 2)}${p.price_date ? ` au ${fdate(p.price_date)}` : ""}</span>
      ${p.gain != null ? `<span class="${sign(p.gain)}">${seur(p.gain)}${cost ? " · " + pct(p.gain / cost) : ""}</span>` : ""}</div>
      <div class="x">${E(p.cls)}${p.isin ? " · " + E(p.isin) : ""}${p.maturity ? " · échéance " + fdate(p.maturity) : ""}</div>${structLine(p.struct)}</div>`;
    }).join("") + `</div>`;
  }
  const fl = [...(a.flows || [])].reverse();
  if (fl.length) {
    const show = flowsAll ? fl : fl.slice(0, 8);
    h += `<div class="sect">Versements</div><div class="card flush">` +
      show.map(f => `<div class="flow"><span>${fdate(f.date)}${f.label ? " · " + E(f.label) : ""}</span><span class="${f.amount < 0 ? "neg" : ""}">${seur(f.amount, 2)}</span></div>`).join("") +
      (fl.length > 8 ? `<button class="more" type="button" id="bFlows">${flowsAll ? "Afficher les 8 derniers" : `Voir les ${fl.length} versements`}</button>` : "") + `</div>`;
  }
  return h;
}
function bindAccount() {
  const b = $("#bFlows"); if (b) b.onclick = () => { flowsAll = !flowsAll; const y = window.scrollY; route(); window.scrollTo(0, y) };
}

/* ---------------------------------------------------------------- objectifs : allocation, projection, fiscalité */
function objectives() {
  const v = pref("obj", "alloc");
  let h = `<div class="seg" role="group" aria-label="Objectif" data-seg="obj" style="margin-top:12px">${[["alloc", "Allocation"], ["proj", "Projection"], ["tax", "Fiscalité"]].map(([k, l]) => `<button type="button" data-v="${k}" class="${k == v ? "on" : ""}" aria-pressed="${k == v}">${l}</button>`).join("")}</div>`;
  return h + (v == "proj" ? projection() : v == "tax" ? tax() : allocation());
}

/* Versements récurrents par classe ; absent des exports plus anciens. */
function scheduledCard() {
  const P = O.scheduled, on = P ? P.rows.filter(r => r.amount > 0.005) : [];
  if (!on.length) return "";
  return `<div class="card"><h2>Déjà programmé</h2><p class="sub">${eur(P.total)} par mois, selon les supports de chaque versement.</p><div class="bars">${on.map((r, i) =>
    `<div class="b"><div class="bl"><span>${E(r.cls)}</span><span>${eur(r.amount)} <span class="mut">· ${nf(1).format(r.pct * 100)} %</span></span></div>
    <div class="track"><div class="fill" style="width:${r.pct * 100}%;background:${COL[i % COL.length]}"></div></div>
    ${r.target == null ? "" : `<div class="bx">${nf(1).format(r.target_pct * 100)} % des classes ciblées, pour ${nf(1).format(r.target * 100)} % visés</div>`}</div>`).join("")}</div></div>`;
}

function allocation() {
  const A = O.allocation;
  if (!A) {
    const e = entries(O.by_class), tot = e.reduce((s, [, v]) => s + v, 0) || 1;
    return `<div class="card"><h2>Allocation</h2><p class="sub">Aucune cible fixée. Elles se règlent dans l'onglet Allocation, sur l'ordinateur.</p>
    <div class="bars">${e.map(([k, val], i) => `<div class="b"><div class="bl"><span>${E(k)}</span><span>${nf(1).format(val / tot * 100)} %</span></div>
    <div class="track"><div class="fill" style="width:${val / tot * 100}%;background:${COL[i % COL.length]}"></div></div></div>`).join("")}</div></div>` + scheduledCard();
  }
  const rows = A.rows.filter(r => r.target != null), free = A.rows.filter(r => r.target == null);
  let h = `<div class="card"><h2>Allocation cible</h2><p class="sub">Écart à la cible, sur ${eur(A.base)} répartis.</p><div class="bars">`;
  rows.forEach((r, i) => {
    const now = r.pct * 100, tg = r.target * 100, sc = Math.max(100, now, tg) / 100;
    h += `<div class="b"><div class="bl"><span>${E(r.cls)}</span><span>${nf(1).format(now)} % <span class="mut">/ ${nf(1).format(tg)} %</span></span></div>
    <div class="track"><div class="fill" style="width:${now / sc}%;background:${COL[i % COL.length]}"></div><div class="mark" style="left:calc(${tg / sc}% - 1px)"></div></div>
    <div class="bx">${Math.abs(r.gap) < 1 ? "à la cible" : r.gap > 0 ? `manque ${eur(r.gap)}` : `${eur(-r.gap)} au-dessus`}${r.plan ? ` · à verser : ${eur(r.plan)}` : ""}</div></div>`;
  });
  h += `</div>`;
  if (A.amount) h += `<p class="note">Répartition proposée pour un versement ponctuel de ${eur(A.amount)}, sans rien vendre.</p>`;
  if (free.length) h += `<p class="note">Hors cible : ${free.map(r => `${E(r.cls)} (${eur(r.value)})`).join(", ")}.</p>`;
  return h + `</div>` + scheduledCard();
}

function projection() {
  const P = O.projection;
  if (!P || !P.points) return `<div class="card"><p>Pas de projection dans cet export.</p></div>`;
  const S = (O.settings && O.settings.projection) || {};
  let h = `<div class="card hero"><div class="lbl">Dans ${P.years} ans, selon les hypothèses</div><div class="big">${eur(P.final)}</div>
    <div class="kpis"><div><span>En euros d'aujourd'hui</span><b>${eur(P.final_real)}</b></div><div><span>Total versé d'ici là</span><b>${eur(P.contributed)}</b></div>
    <div><span>Versement mensuel</span><b>${P.monthly_contrib ? eur(P.monthly_contrib) : "—"}</b></div>
    <div><span>Objectif</span><b>${P.goal ? eur(P.goal) + (P.goal_reached ? `<br><small class="pos">atteint en ${fmonth(P.goal_reached)}</small>` : `<br><small class="mut">non atteint</small>`) : "—"}</b></div></div>
    <p class="note">Inflation ${pct1(S.inflation)}, fourchette ± ${pct1(S.spread)} sur les classes non garanties. Ce n'est pas une prévision.</p></div>`;
  h += `<div class="sect">Année par année</div><div class="card flush"><ul class="list">` + P.points.filter((p, i) => i && (i <= 5 || i % 5 == 0 || i == P.points.length - 1)).map(p =>
    `<li><div class="row"><div class="l"><div class="t">${p.year}</div><div class="x">versé ${eur(p.contributed)}${p.low != p.high ? ` · ${kfmt(p.low)} à ${kfmt(p.high)}` : ""}</div></div>
    <div class="r"><b>${eur(p.nominal)}</b><small class="mut">${eur(p.real)} d'auj.</small></div></div></li>`).join("") + `</ul></div>`;
  if (P.maturities && P.maturities.length) h += `<div class="sect">Échéances</div><div class="card flush"><ul class="list">` + P.maturities.map(m =>
    `<li><div class="row"><div class="l"><div class="t">${E(m.name)}</div><div class="x">${E(m.account)} · ${fmonth(m.month)}${m.struct && m.struct.mid ? (m.struct.mid.kind == "rappel" ? " · rappel" : " · échéance") : ""}</div></div>
    <div class="r"><b>${eur(m.value)}</b><small class="mut">auj. ${eur(m.value_now)}</small></div></div></li>`).join("") + `</ul></div>`;
  const R = S.returns ? entries(S.returns) : [];
  if (R.length) h += `<p class="note" style="margin:8px 4px">Rendements supposés : ${R.map(([k, v]) => `${E(k)} ${pct1(v)}`).join(", ")}.</p>`;
  return h;
}

function tax() {
  const T = O.tax;
  if (!T || !T.rows) return `<div class="card"><p>Pas d'estimation fiscale dans cet export.</p></div>`;
  let h = `<div class="card hero"><div class="lbl">Si tout était clôturé le ${fdate(O.today)}</div><div class="big">${eur(T.net)}</div>
    <div class="kpis"><div><span>Valeur brute</span><b>${eur(T.gross)}</b></div><div><span>Impôts et prélèvements</span><b class="neg">${eur(T.tax)}</b></div></div></div>`;
  h += `<div class="card flush"><ul class="list">` + T.rows.map(r => `<li><div class="row" style="align-items:flex-start"><div class="l">
    <div class="t">${E(r.name)}</div><div class="x">${E(r.rule)}</div>
    ${r.next ? `<div class="x acc" style="color:var(--acc)">${fdate(r.next.date)} : ${E(r.next.title)}</div>` : ""}
    ${(r.warnings || []).map(w => `<div class="x warn">${E(w)}</div>`).join("")}</div>
    <div class="r"><b>${eur(r.net)}</b><small class="${r.tax ? "neg" : "mut"}">${r.tax ? "−" + eur(r.tax) : "aucun impôt"}</small></div></div></li>`).join("") + `</ul></div>
    <p class="note" style="margin:8px 4px">Estimation simplifiée calculée par Cairn sur l'ordinateur. Ce n'est pas un conseil fiscal.</p>`;
  return h;
}

/* ---------------------------------------------------------------- calendrier */
function calendar() {
  const M = O.milestones || [];
  if (!M.length) return `<div class="card"><h2>Calendrier</h2><p class="sub">Aucune date à venir : saisis les dates d'ouverture et les échéances dans Cairn, sur l'ordinateur.</p></div>`;
  const kind = m => m.kind == "echeance" ? `<span class="badge warn">échéance</span>` : m.kind == "observation" ? `<span class="badge ${m.likely ? "warn" : ""}">${m.likely ? "rappel probable" : "observation"}</span>`
    : m.kind == "retrait" ? `<span class="badge acc">sortie sans pénalité</span>` : `<span class="badge acc">fiscalité</span>`;
  let h = "", yr = null;
  M.forEach(m => {
    const y = m.overdue ? "Dépassé" : m.date.slice(0, 4);
    if (y != yr) { h += (yr ? `</ul></div>` : "") + `<div class="sect">${y}</div><div class="card flush cal"><ul class="list">`; yr = y }
    const d = D(m.date);
    h += `<li><div class="row"><div class="when"><b>${d.getDate()}</b><span>${d.toLocaleDateString("fr-FR", {month: "short"}).replace(".", "")}${m.overdue ? " " + d.getFullYear() : ""}</span></div>
      <div class="l"><div class="t" style="white-space:normal">${E(m.title)}</div><div class="x">${E(m.account)}${m.value ? " · " + eur(m.value) : ""}</div>
      <div class="x">${E(m.detail)}</div>${kind(m)}</div></div></li>`;
  });
  return h + `</ul></div>`;
}

/* ---------------------------------------------------------------- démarrage */
$("#bMenu").onclick = () => {
  const enc = !!storedEnc();
  $("#menuInfo").textContent = DATA ? `Export ${enc ? "chiffré " : "non chiffré "}du ${fdate(DATA.exported)}${DATA.file ? ` (${DATA.file})` : ""}, ouvert le ${new Date(DATA.loaded).toLocaleDateString("fr-FR", {day: "numeric", month: "short", year: "numeric"})}.` : "";
  $("#bLock").hidden = !enc;
  $("#menu").showModal();
};
$("#bClose").onclick = () => $("#menu").close();
$("#menu").onclick = e => { if (e.target === $("#menu")) $("#menu").close() };
$("#fMenu").onchange = e => { openFile(e.target.files[0]); e.target.value = "" };
$("#bForget").onclick = forget;
$("#bLock").onclick = lock;
window.addEventListener("hashchange", route);
window.addEventListener("storage", e => { if (e.key == STORE || e.key == STORE_ENC) { DATA = O = null; restore(); route() } });
restore(); route();
if ("serviceWorker" in navigator && location.protocol != "file:") navigator.serviceWorker.register("sw.js").catch(() => {});

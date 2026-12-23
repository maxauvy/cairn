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
const pc0 = x => x == null ? "—" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(x * 100) + " %";
const mois = d => d ? D(d).toLocaleDateString("fr-FR", {month: "long", year: "numeric"}) : "";
const pl = (n, w) => n + " " + w + (n > 1 ? "s" : "");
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
  else if (t == "obj") { if (OBJ_VIEWS.includes(arg)) setPref("obj", arg); m.innerHTML = objectives(); bindSeg() }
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
/* « À surveiller » : mêmes règles et même ordre que alerts() dans index.html (1 : à faire, 2 : bientôt, 3 : repère dépassé).
   Les trois premiers points visibles, les autres repliés. Les parties absentes d'un export ancien sont sautées. */
function alerts() {
  const L = [], lk = (h, l) => ` <a href="${h}">${l}</a>`, add = (lvl, cat, html) => L.push({lvl, cat, html, i: L.length});
  if (O.incomplete && O.incomplete.length) add(1, "Comptes", `À compléter (non inclus dans les plus-values) : ${E(O.incomplete.join(", "))}.` + lk("#acc", "Comptes"));
  const stale = O.accounts.flatMap(a => a.positions).filter(p => p.stale).length;
  if (stale) add(2, "Cours", `${stale} cours automatique${stale > 1 ? "s avaient" : " avait"} plus de 7 jours au moment de l'export.`);
  (O.milestones || []).filter(m => (m.overdue || m.days <= 183) && (m.kind != "observation" || m.likely)).forEach(m =>
    add(m.overdue ? 1 : 2, "Échéance", `${m.overdue ? "Dépassée" : "Le " + E(fdate(m.date))} : <b>${E(m.title)}</b> (${E(m.account)}). ${m.overdue ? "Mets à jour le compte d'après ton dernier relevé." : E(m.detail)}` + lk("#cal", "Calendrier")));
  const B = O.benchmarks;
  if (B) {
    const CE = B.ceilings, GA = B.guarantees, CO = B.concentration;
    CE.rows.filter(r => r.monthly > 0 && (r.full || r.when && (D(r.when) - D(O.today)) / 864e5 <= 183)).forEach(r =>
      add(r.full ? 1 : 2, "Plafond", (r.full ? `<b>${E(r.name)}</b> est plein (${E(r.label)}, ${eur(r.cap)}) mais reçoit encore ${eur(r.monthly)} par mois : réoriente ce versement.`
        : `<b>${E(r.name)}</b> sera plein (${E(r.label)}, ${eur(r.cap)}) vers ${mois(r.when)} au rythme de ${eur(r.monthly)} par mois.`) + lk("#obj/rep", "Repères")));
    if (CE.pea_combined && CE.pea_combined.full) add(2, "Plafond", `Tes versements sur PEA et PEA-PME atteignent le plafond commun de ${eur(CE.pea_combined.cap)}.` + lk("#obj/rep", "Repères"));
    if (GA.over.length) add(1, "Garantie", `Au-delà de la garantie en cas de faillite : ${GA.over.map(x => `<b>${E(x.institution)}</b> ${eur(x.excess)} non couverts (${E(x.label)})`).join(", ")}.` + lk("#obj/rep", "Repères"));
    if (CO.lines.length) add(3, "Concentration", `${CO.lines.map(x => `<b>${E(x.name)}</b> pèse ${pc0(x.pct)} des placements`).join(", ")} (repère : ${pc0(CO.line_max)} au plus par ligne).` + lk("#obj/rep", "Repères"));
    if (CO.unlisted_over) add(3, "Concentration", `Le non coté représente ${pc0(CO.unlisted)} des placements (repère : ${pc0(CO.unlisted_max)} au plus).` + lk("#obj/rep", "Repères"));
  }
  const AL = O.allocation;
  if (AL && AL.out && AL.out.length) add(3, "Allocation", `Hors tolérance : ${AL.rows.filter(r => r.out).map(r => `<b>${E(r.cls)}</b> ${pc0(r.pct)} pour ${pc0(r.target)} visés`).join(", ")}. Oriente tes prochains versements vers les classes en retard.` + lk("#obj/alloc", "Allocation"));
  if (!L.length) return "";
  L.sort((a, b) => a.lvl - b.lvl || a.i - b.i);
  const li = x => `<li class="l${x.lvl}"><span class="cat">${x.cat}</span><span>${x.html}</span></li>`, n1 = L.filter(x => x.lvl == 1).length, rest = L.slice(3);
  return `<section class="card alerts" aria-label="À surveiller"><div class="ah"><h2>À surveiller</h2><span>${pl(L.length, "point")}${n1 ? ` · ${n1} à faire` : ""}</span></div>
    <ul>${L.slice(0, 3).map(li).join("")}</ul>
    ${rest.length ? `<details><summary>${rest.length} autre${rest.length > 1 ? "s" : ""} point${rest.length > 1 ? "s" : ""}</summary><ul>${rest.map(li).join("")}</ul></details>` : ""}</section>`;
}

function overview() {
  const g = O.tracked_gain, gp = O.tracked_gain_pct;
  const w = O.wealth && O.wealth.any ? O.wealth : null;  // absent d'un export plus ancien
  let h = w ? `<div class="card hero"><div class="lbl">Patrimoine net, crédits déduits</div><div class="big">${eur(w.net)}</div>
    <p class="note" style="margin-top:4px">Placements ${eur(O.total)}${w.property ? ` + immobilier ${eur(w.property)}` : ""}${w.debt ? ` − crédits ${eur(w.debt)}` : ""}</p>`
    : `<div class="card hero"><div class="lbl">Patrimoine total</div><div class="big">${eur(O.total)}</div>`;
  if (O.tracked_invested) h += `<span class="chip ${sign(g)}">${seur(g)} · ${pct(gp)}</span>`;
  h += `<div class="kpis">
    <div><span>Versé sur les investissements</span><b>${eur(O.tracked_invested)}</b></div>
    <div><span>Performance annualisée</span><b class="${sign(O.irr)}">${O.irr == null ? "—" : pct(O.irr)}</b></div>
    <div><span>Épargne programmée</span><b>${O.monthly ? eur(O.monthly) + " / mois" : "—"}</b></div>
    <div><span>Comptes</span><b>${O.accounts.length}</b></div>
    ${O.compare && O.compare.total ? `<div><span>Écart avec l'indice ${E(O.compare.name)}</span><b class="${sign(O.compare.total.diff)}">${seur(O.compare.total.diff)}</b></div>` : ""}
    ${O.income && O.income.total ? `<div><span>Revenus sur 12 mois</span><b>${eur(O.income.last12)}</b></div>` : ""}
    ${O.fees && O.fees.base ? `<div><span>Frais estimés par an</span><b>${eur(O.fees.yearly)}</b></div>` : ""}</div>`;
  if (O.irr == null && O.tracked_invested) h += `<p class="note">Performance annualisée affichée quand la moitié du capital a plus d'un an.</p>`;
  h += `</div>` + alerts() + (w ? realEstate(w) : "");

  /* courbe : passé et projection */
  const P = O.projection, maxY = P && P.curve ? Math.floor((P.curve.length - 1) / 12) : 0;
  const opts = [["Passé", 0], ["3 ans", 3], ["10 ans", 10], [maxY + " ans", maxY]].filter((o, i, a) => o[1] <= maxY && a.findIndex(x => x[1] == o[1]) == i);
  let hz = +pref("hz", 3); if (!opts.some(o => o[1] == hz)) hz = opts.length > 1 ? opts[1][1] : 0;
  h += `<div class="card"><div class="head"><div><h2>Profil de l'ascension</h2><p class="sub" id="hNote"></p></div></div>
    ${opts.length > 1 ? `<div class="seg" role="group" aria-label="Horizon" data-seg="hz">${opts.map(([l, v]) => `<button type="button" data-v="${v}" class="${v == hz ? "on" : ""}" aria-pressed="${v == hz}">${l}</button>`).join("")}</div>` : ""}
    <div class="chart"><canvas id="cH" role="img" aria-label="Évolution du patrimoine et projection"></canvas><div class="tip" id="tip"></div></div>
    <div class="key" id="hKey"></div><ol class="ms" id="hMs" aria-label="Jalons à venir"></ol></div>`;

  /* valeur et versements : absent d'un export plus ancien, ou tant qu'il n'y a qu'un relevé */
  const ev = evoPoints(), seg1 = ev.long ? `<div class="seg" role="group" aria-label="Période" data-seg="evo">${[["1", "1 an"], ["0", "Tout"]].map(([k, l]) => `<button type="button" data-v="${k}" class="${k == ev.sel ? "on" : ""}" aria-pressed="${k == ev.sel}">${l}</button>`).join("")}</div>` : "";
  if (ev.P.length > 1) {
    const L = ev.P[ev.P.length - 1], est = ev.P.some(p => p.est), g2 = evGain(L), miss = (O.evolution.info && O.evolution.info.missing) || [];
    h += `<div class="card"><h2>Valeur et versements</h2>
      <p class="sub">Placements, hors livrets et espèces : <b>${eur(L.value)}</b> pour ${eur(L.invested)} versés, soit <b class="${sign(g2)}">${seur(g2)}</b>${L.paid ? ", revenus versés hors des comptes compris" : ""}.</p>
      ${seg1}<div class="evo" id="evV"></div>
      <div class="key">${est ? `<span><i class="e"></i>valeur estimée</span>` : ""}${ev.P.some(p => !p.est) ? `<span><i></i>valeur relevée</span>` : ""}<span><i class="v"></i>versé</span></div>
      <p class="sub" style="margin-top:14px">Écart avec les versements</p><div class="evo" id="evG"></div>
      ${est ? `<p class="note">En pointillés : estimation d'après les versements, les cours passés et la composition actuelle ; les arbitrages passés n'y sont pas.${miss.length ? ` Sans cours passés, tracés en ligne droite : ${E(miss.join(", "))}.` : ""}</p>` : ""}</div>`;
  }

  /* répartition */
  const sp = pref("split", "cls"), src = {cls: O.by_class, kind: O.by_kind, avail: O.by_avail}[sp] || O.by_class;
  const e = entries(src), tot = e.reduce((s, [, v]) => s + v, 0) || 1;
  h += `<div class="card"><h2>${w ? "Répartition des placements" : "Répartition"}</h2>
    <div class="seg" role="group" aria-label="Répartition" data-seg="split">${[["cls", "Par classe"], ["kind", "Par enveloppe"], ["avail", "Disponibilité"]].map(([k, l]) => `<button type="button" data-v="${k}" class="${k == sp ? "on" : ""}" aria-pressed="${k == sp}">${l}</button>`).join("")}</div>
    <div class="stackbar" aria-hidden="true">${e.map(([k, v], i) => `<i style="flex:${v};background:${COL[i % COL.length]}"></i>`).join("")}</div>
    <div class="legend">${e.map(([k, v], i) => `<div><span><b class="dot" style="background:${COL[i % COL.length]}"></b>${E(k)}</span><span>${eur(v)}<em>${nf(0).format(v / tot * 100)} %</em></span></div>`).join("")}</div>`;
  if (sp == "kind" && ev.P.length > 1) {
    const est = ev.P.filter(p => p.est), soft = (O.evolution.soft || []).filter(k => est.some(p => p.kinds[k]));
    h += `<h3 style="margin-top:20px">Évolution par enveloppe</h3><p class="sub">Hors livrets et espèces${est.length ? `, estimée jusqu'au ${fdate(est[est.length - 1].date)}` : ""}</p>${seg1}
      <div class="evo" id="evK"></div>${soft.length ? `<p class="note">Hachuré : ${E(soft.join(", "))}, dont l'estimation repose surtout sur des valeurs saisies, reliées en ligne droite.</p>` : ""}`;
  }
  return h + `</div>`;
}

/* Biens et crédits : montants déjà ramenés à la quote-part par le desktop. */
function realEstate(w) {
  const row = (t, x, v, s) => `<li><div class="row"><div class="l"><div class="t">${E(t)}</div><div class="x">${x}</div></div><div class="r"><b>${v}</b><small class="mut">${s}</small></div></div></li>`;
  const part = o => o.share < 100 ? ` · ta part ${qty(o.share)} %` : "";
  return `<div class="sect">Immobilier et crédits</div><div class="card flush"><ul class="list">` +
    w.properties.map(p => row(p.name, `${E(p.usage_label)}${part(p)} · estimé le ${fdate(p.value_date)}`, eur(p.mine), p.debt ? `net ${eur(p.net)}` : "")).join("") +
    w.loans.map(l => row(l.name, `${qty(l.rate)} %${part(l)} · jusqu'au ${fdate(l.end)}`, l.balance > 0 ? "−" + eur(l.balance) : "remboursé", l.monthly ? `${eur(l.monthly)} / mois` : "")).join("") + `</ul></div>`;
}

function bindSeg() {
  document.querySelectorAll("[data-seg]").forEach(g => g.querySelectorAll("button").forEach(b => b.onclick = () => {
    if (g.dataset.seg == "obj") { location.hash = "#obj/" + b.dataset.v; return }  // vue dans l'adresse : liens et retour arrière
    setPref(g.dataset.seg, b.dataset.v); const y = window.scrollY; route(); window.scrollTo(0, y);
  }));
}
function bindOverview() {
  bindSeg(); chart(); evoCharts();
  clearTimeout(bindOverview.t);
  window.onresize = () => { clearTimeout(bindOverview.t); bindOverview.t = setTimeout(() => { if ($("#cH")) { chart(); evoCharts() } }, 150) };
}

/* Évolution des placements : mêmes graphiques que evoCards() dans index.html. */
const evGain = p => p.value + p.paid - p.invested;
function evoPoints() {
  const all = (O.evolution && O.evolution.points) || [], from = D(O.today); from.setFullYear(from.getFullYear() - 1);
  const long = all.length > 1 && D(all[0].date) < from, sel = pref("evo", "1");
  return {long, sel, P: long && sel == "1" ? all.filter(p => D(p.date) >= from) : all};
}
/* Cadre SVG à la largeur réelle ; body(X, Y, line, area) dessine, tip(point) donne le texte de l'info-bulle. */
function evoFrame(id, P, series, H, n, label, body, tip) {
  const box = $("#" + id); if (!box) return;
  const W = box.clientWidth || 320, pl = 48, pr = 6, pt = 10, pb = 22, t = P.map(p => +D(p.date));
  const hi = Math.max(...series, 1), lo = Math.min(...series, 0), raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), st = [1, 2, 2.5, 5, 10].map(k => k * mag).find(k => k >= raw);
  const mx = Math.ceil(hi / st) * st, mn = Math.floor(lo / st) * st;
  const X = i => pl + (W - pl - pr) * (t[i] - t[0]) / ((t[t.length - 1] - t[0]) || 1), Y = v => pt + (H - pt - pb) * (1 - (v - mn) / (mx - mn));
  const xy = (i, v) => X(i).toFixed(1) + "," + Y(v).toFixed(1);
  const line = (f, a, b, attrs) => b - a > 1 ? `<polyline fill="none" stroke-linejoin="round" ${attrs} points="${P.slice(a, b).map((p, i) => xy(a + i, f(p, a + i))).join(" ")}"/>` : "";
  const area = (top, base, a, b, attrs) => { const r = P.slice(a, b).map((p, i) => a + i); return `<polygon ${attrs} points="${[...r.map(i => xy(i, top(P[i], i))), ...r.reverse().map(i => xy(i, base(P[i], i)))].join(" ")}"/>` };
  let g = "";
  for (let v = mn; v <= mx + st / 2; v += st) g += `<line x1="${pl}" x2="${W - pr}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${pl - 6}" y="${Y(v) + 4}" text-anchor="end">${kfmt(v)}</text>`;
  g += `<text x="${pl}" y="${H - 5}">${fdate(P[0].date)}</text><text x="${W - pr}" y="${H - 5}" text-anchor="end">${fdate(P[P.length - 1].date)}</text>`;
  box.innerHTML = `<svg width="${W}" height="${H}" role="img" aria-label="${E(label)}">${g}${body(X, Y, line, area)}<line class="cur" y1="${pt}" y2="${H - pb}" stroke="var(--mut)" visibility="hidden"/></svg><div class="tip"></div>`;
  const b = box.querySelector(".tip"), cur = box.querySelector(".cur"), hide = () => { b.style.display = "none"; cur.setAttribute("visibility", "hidden") };
  let later;
  box.onpointerdown = box.onpointermove = ev => {
    clearTimeout(later);
    const cx = ev.clientX - box.getBoundingClientRect().left; let k = 0;
    P.forEach((p, i) => { if (Math.abs(X(i) - cx) < Math.abs(X(k) - cx)) k = i });
    b.innerHTML = `${fdate(P[k].date)}${P[k].est ? " (estimé)" : ""}<br>${tip(P[k])}`; b.style.display = "block";
    const w = b.offsetWidth; b.style.left = Math.min(Math.max(X(k), w / 2), W - w / 2) + "px"; b.style.top = -b.offsetHeight + pt + "px";
    cur.setAttribute("x1", X(k)); cur.setAttribute("x2", X(k)); cur.setAttribute("visibility", "visible");
  };
  box.onpointerleave = ev => { if (ev.pointerType == "mouse") hide(); else later = setTimeout(hide, 1800) };
  box.onpointercancel = hide;
}
function evoCharts() {
  const {P} = evoPoints(); if (P.length < 2) return;
  const L = P[P.length - 1], n = P.filter(p => p.est).length, z = P.length;
  /* entre valeur et versements : la partie verte est au-dessus du trait des versements, la rouge en dessous */
  evoFrame("evV", P, P.flatMap(p => [p.value, p.invested]), 190, 4, `Valeur ${eur(L.value)}, versé ${eur(L.invested)}`, (X, Y, line, area) =>
    area(p => Math.max(p.value, p.invested), p => p.invested, 0, z, `fill="var(--acc)" opacity=".25"`) + area(p => p.invested, p => Math.min(p.value, p.invested), 0, z, `fill="var(--neg)" opacity=".3"`) +
    line(p => p.invested, 0, z, `stroke="var(--mut)" stroke-width="1.4"`) + (n ? line(p => p.value, 0, Math.min(n + 1, z), `stroke="var(--acc)" stroke-width="2.2" stroke-dasharray="5 4"`) : "") +
    line(p => p.value, n, z, `stroke="var(--acc)" stroke-width="2.4"`),
    p => `<b>${eur(p.value)}</b><br>versé ${eur(p.invested)}`);
  evoFrame("evG", P, P.map(evGain), 120, 3, `Écart avec les versements : ${seur(evGain(L))}`, (X, Y, line, area) =>
    area(p => Math.max(evGain(p), 0), () => 0, 0, z, `fill="var(--acc)" opacity=".55"`) + area(() => 0, p => Math.min(evGain(p), 0), 0, z, `fill="var(--neg)" opacity=".55"`) +
    line(() => 0, 0, z, `stroke="var(--mut)"`), p => `<b>${seur(evGain(p))}</b>`);
  /* empilé, les enveloppes les moins sûres en bas ; mêmes couleurs que la répartition au-dessus */
  const soft = k => (O.evolution.soft || []).includes(k), cols = entries(O.by_kind).map(([k]) => k);
  const ks = [...new Set(P.flatMap(p => Object.keys(p.kinds)))].sort((a, b) => soft(b) - soft(a) || (L.kinds[b] || 0) - (L.kinds[a] || 0));
  evoFrame("evK", P, P.map(p => p.value), 200, 4, "Évolution de la valeur par enveloppe", (X, Y, line, area) => {
    let base = P.map(() => 0), s = `<defs><pattern id="evh" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" x2="0" y1="0" y2="7" stroke="var(--surf)" stroke-width="3"/></pattern></defs>`;
    ks.forEach(k => {
      const lo = base, top = base.map((v, i) => v + (P[i].kinds[k] || 0)), c = cols.indexOf(k);
      s += area((p, i) => top[i], (p, i) => lo[i], 0, z, `fill="${COL[(c < 0 ? COL.length - 1 : c) % COL.length]}" stroke="var(--surf)"`);
      if (soft(k) && n) s += area((p, i) => top[i], (p, i) => lo[i], 0, Math.min(n + 1, z), `fill="url(#evh)" opacity=".55"`);
      base = top;
    });
    return s;
  }, p => `<b>${eur(p.value)}</b>` + [...ks].reverse().filter(k => p.kinds[k] > 0.5).map(k => `<br>${E(k)} : ${eur(p.kinds[k])}`).join(""));
}

/* Courbe : photos du patrimoine (history), puis projection mois par mois avec sa fourchette. Temps compté en mois. */
const mi = s => { const [y, m, d] = s.split("-").map(Number); return y * 12 + m - 1 + ((d || 15) - 1) / 30.4 };
const kfmt = v => Math.abs(v) >= 1e6 ? nf(2).format(v / 1e6) + " M€" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(v / 1000) + " k€";
const mlabel = t => new Date(Math.floor(t / 12), Math.floor(t % 12), 15).toLocaleDateString("fr-FR", {month: "short", year: "numeric"});
/* hm : jalon mis en évidence (touché dans la liste sous le graphe). */
function chart(hm) {
  const c = $("#cH"); if (!c) return;
  const H = O.history || [], P = O.projection, C = (P && P.curve) || [], tip = $("#tip");
  const maxY = Math.floor((C.length - 1) / 12);
  let HZ = +pref("hz", 3); if (HZ > maxY || ![0, 3, 10, maxY].includes(HZ)) HZ = maxY >= 3 ? 3 : maxY;
  const past = H.length >= 2, now = mi(O.today);
  if (!past && !HZ) { c.hidden = true; $("#hMs").innerHTML = ""; $("#hNote").textContent = "La courbe se construit au fil des jours, avec les photos du patrimoine prises par Cairn."; return }
  c.hidden = false;
  const PH = past ? H.map(h => ({t: mi(h.date), v: h.total, inv: h.tracked_invested, d: h.date})) : [];
  const F = HZ ? C.slice(0, HZ * 12 + 1).map((r, m) => ({t: now + m, v: r[1], lo: r[2], hi: r[3], k: r[0]})) : [];
  const t0 = past ? Math.min(PH[0].t, now) : now, t1 = HZ ? now + HZ * 12 : Math.max(PH[PH.length - 1].t, t0 + 1);
  const hasInv = PH.some(p => p.inv);
  const k = [`<span><i></i>${O.wealth && O.wealth.any ? "placements" : "patrimoine"}</span>`];
  if (hasInv) k.push(`<span><i class="d"></i>versé</span>`);
  if (HZ) { k.push(`<span><i style="border-top-style:dashed"></i>projection</span>`); if (F.some(p => p.hi != p.lo)) k.push(`<span><i class="f"></i>fourchette</span>`) }
  /* jalons (comme le desktop) : pastilles numérotées sur la courbe, nommées dans la liste ; empilées si trop proches */
  const ms = HZ ? (O.milestones || []).filter(m => !m.overdue && mi(m.date) <= t1) : [];
  const reached = HZ && P.goal && P.goal_reached ? F.find(p => p.k == P.goal_reached) : null;
  if (ms.some(m => m.kind != "echeance")) k.push(`<span style="color:var(--acc)">● date fiscale</span>`);
  if (ms.some(m => m.kind == "echeance")) k.push(`<span style="color:var(--warn)">● échéance</span>`);
  $("#hKey").innerHTML = k.join("");
  $("#hNote").textContent = (past ? `${H.length} relevés depuis le ${fdate(H[0].date)}.` : "") + (HZ ? " Projection selon les hypothèses réglées sur l'ordinateur, pas une prévision." : "");

  const dpr = window.devicePixelRatio || 1, W = c.clientWidth, Hh = c.clientHeight; if (!W) return;
  c.width = W * dpr; c.height = Hh * dpr; const x = c.getContext("2d"); x.setTransform(dpr, 0, 0, dpr, 0, 0);
  x.font = "11px " + css("--sans");
  const vals = [...PH.flatMap(p => p.inv ? [p.v, p.inv] : [p.v]), ...F.flatMap(p => [p.lo, p.hi])];
  let lo = Math.min(...vals), hi = Math.max(...vals); if (hi - lo < 1) { hi += 1; lo -= 1 }
  const pad = (hi - lo) * .08; lo = Math.max(0, lo - pad); hi += pad;
  /* marge gauche à la largeur des montants de l'axe (« 114,3 k€ » ne tient pas dans 46 px) */
  const pl = Math.max(40, ...[0, 1, 2, 3].map(i => x.measureText(kfmt(lo + (hi - lo) * i / 3)).width + 10)), pr = 6, pb = 22, RD = 8;
  const X = t => pl + (W - pl - pr) * (t - t0) / ((t1 - t0) || 1);
  const warn = css("--warn"), bg = css("--surf");
  const lab = ms.map(m => ({t: mi(m.date), name: m.account, ev: m.event || m.title, when: fdate(m.date), col: m.kind == "echeance" ? warn : css("--acc")}));
  if (reached) lab.push({t: reached.t, name: "Objectif atteint", ev: "selon la projection", when: mlabel(reached.t), col: css("--acc"), goal: 1});
  lab.sort((a, b) => a.t - b.t);
  const ends = [];
  lab.forEach(l => { l.x = X(l.t); l.row = ends.findIndex(e => e <= l.x - 2 * RD - 3); if (l.row < 0) l.row = ends.length; ends[l.row] = l.x; l.y = RD + 2 + l.row * (2 * RD + 3) });
  const pt = lab.length ? ends.length * (2 * RD + 3) + 10 : 8;
  const at = t => { const p = F[Math.max(0, Math.min(F.length - 1, Math.round(t - now)))]; return p ? p.v : O.total };
  $("#hMs").innerHTML = lab.map((l, i) => `<li><button type="button" data-m="${i}" class="${i === hm ? "on" : ""}"><i style="background:${l.col}">${i + 1}</i><span><b>${E(l.name)}</b><small>${E(l.ev)} · ${l.when}</small></span></button></li>`).join("");
  $("#hMs").querySelectorAll("button").forEach(b => b.onclick = () => chart(+b.dataset.m === hm ? undefined : +b.dataset.m));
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
  /* jalons */
  lab.forEach((l, i) => {
    const cy = Y(at(l.t)); x.strokeStyle = l.col; x.lineWidth = i === hm ? 2.5 : 1; x.globalAlpha = i === hm ? 1 : .45;
    x.beginPath(); x.moveTo(l.x, l.y); x.lineTo(l.x, cy); x.stroke(); x.globalAlpha = 1;
    x.beginPath(); x.arc(l.x, cy, l.goal ? 5 : i === hm ? 4 : 2.5, 0, 7); x.fillStyle = l.goal ? bg : l.col; x.fill(); if (l.goal) { x.lineWidth = 2; x.stroke() }
  });
  x.font = "600 10.5px " + css("--sans"); x.textAlign = "center";
  lab.forEach((l, i) => { x.beginPath(); x.arc(l.x, l.y, i === hm ? RD + 1.5 : RD, 0, 7); x.fillStyle = l.col; x.fill(); x.lineWidth = 1.5; x.strokeStyle = bg; x.stroke(); x.fillStyle = bg; x.fillText(i + 1, l.x, l.y + 3.5) });
  x.font = "11px " + css("--sans");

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
  if (hm != null && lab[hm]) {  /* jalon touché dans la liste : son détail au-dessus de la courbe */
    const l = lab[hm]; tip.innerHTML = `<b>${E(l.name)}</b><br>${E(l.ev)} · ${l.when}`; tip.style.display = "block";
    const w = tip.offsetWidth; tip.style.left = Math.min(Math.max(l.x, w / 2), W - w / 2) + "px"; tip.style.top = Math.max(0, Y(at(l.t)) - tip.offsetHeight - 10) + "px";
  } else tip.style.display = "none";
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
    dl("Revenus versés hors du compte", a.paid_out ? eur(a.paid_out, 2) : null) +
    dl("Liquidités", a.cash ? eur(a.cash, 2) : null) +
    dl("Versement programmé", a.monthly ? eur(a.monthly) + " / mois" : null) +
    dl("Ouvert le", a.opened ? fdate(a.opened) : null) +
    dl("Échéance", a.maturity ? fdate(a.maturity) : null) + safety(a);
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
/* Établissement, titulaire, plafond et garantie du compte (exports récents seulement). */
function safety(a) {
  const B = O.benchmarks, dl = (k, v) => v ? `<dt>${k}</dt><dd>${v}</dd>` : "";
  const mine = a.holder == "joint" ? (a.joint_share == null ? 50 : Math.round(a.joint_share)) : null;
  let h = dl("Établissement", a.institution ? E(a.institution) : "") +
    dl("Titulaire", a.holder == "partner" ? "ton conjoint" : a.holder == "joint" ? `joint${mine == 50 ? "" : `, ta part ${mine} %`}` : "");
  if (!B) return h;
  const c = B.ceilings.rows.find(r => r.id == a.id);
  if (c) h += dl("Plafond", `${E(c.label)} ${eur(c.cap)}<br><small class="${c.full ? "neg" : "mut"}">${c.full ? "plein" : `reste ${eur(c.left)}`}${c.when ? `, plein vers ${mois(c.when)}` : ""}</small>`);
  const g = B.guarantees.rows.filter(x => x.accounts.some(n => n == a.name || n.startsWith(a.name + " (")));
  if (g.length) h += dl("Garantie", g.map(x => `${E(x.label)}<br><small class="${x.excess > 0.5 ? "neg" : "mut"}">${x.excess > 0.5 ? `${eur(x.excess)} non couverts chez ${E(x.institution)}` : `couvert jusqu'à ${eur(x.cap)}`}</small>`).join("<br>"));
  return h;
}

function bindAccount() {
  const b = $("#bFlows"); if (b) b.onclick = () => { flowsAll = !flowsAll; const y = window.scrollY; route(); window.scrollTo(0, y) };
}

/* ---------------------------------------------------------------- objectifs : allocation, projection, fiscalité */
const OBJ_VIEWS = ["alloc", "rep", "proj", "tax"];
function objectives() {
  const views = [["alloc", "Allocation"], ["rep", "Repères"], ["proj", "Projection"], ["tax", "Fiscalité"]].filter(([k]) => k != "rep" || O.benchmarks);
  let v = pref("obj", "alloc"); if (!views.some(([k]) => k == v)) v = "alloc";
  let h = `<div class="seg" role="group" aria-label="Objectif" data-seg="obj" style="margin-top:12px">${views.map(([k, l]) => `<button type="button" data-v="${k}" class="${k == v ? "on" : ""}" aria-pressed="${k == v}">${l}</button>`).join("")}</div>`;
  return h + (v == "proj" ? projection() : v == "tax" ? tax() : v == "rep" ? reperes() : allocation());
}

/* Repères usuels : mêmes verdicts que repTab() dans index.html, en lecture seule. Les réglages (dépenses, année du
   besoin, seuils) se font sur l'ordinateur. st : "ok" dans le repère, "w" à voir, "" non évalué. */
function repCard(st, title, verdict, key, body) {
  return `<div class="card rep"><div class="rh"><span class="st ${st}" aria-label="${st == "ok" ? "dans le repère" : st == "w" ? "à voir" : "non évalué"}"></span>
    <div class="l"><h3>${title}</h3><div class="vd ${st}">${E(verdict)}</div></div>${key ? `<b class="kv">${E(key)}</b>` : ""}</div>${body}</div>`;
}
const lst = rows => `<ul class="lst">${rows.join("")}</ul>`;
const lsti = (l, sub, v, cls = "") => `<li><span>${l}${sub ? `<small>${sub}</small>` : ""}</span><b class="${cls}">${v}</b></li>`;
function reperes() {
  const B = O.benchmarks, S = (O.settings && O.settings.targets) || {}, AL = O.allocation, here = "<p class=\"note\">Se règle dans l'onglet Allocation, sur l'ordinateur.</p>";
  let h = "";
  /* épargne de précaution */
  const C = B.cushion, mo = C.months, miss = mo == null ? 0 : C.keep - C.value, nm = nf(0).format(C.keep_months);
  const w = x => Math.min(100, x / 12 * 100);
  h += repCard(mo == null ? "" : miss > 0.5 ? "w" : "ok", "Épargne de précaution",
    mo == null ? "Dépenses mensuelles non saisies" : miss > 0.5 ? `Il manque ${eur(miss)} pour garder ${nm} mois` : C.surplus > 0.5 ? `${eur(C.surplus)} déplaçables ailleurs` : "Réserve au complet",
    mo == null ? "" : new Intl.NumberFormat("fr-FR", {maximumFractionDigits: 1}).format(mo) + " mois",
    mo == null ? `<p class="note">${eur(C.value)} sur les comptes à disponibilité immédiate.</p>` + here :
    `<div class="meter" role="img" aria-label="${nf(1).format(mo)} mois de dépenses"><em style="left:${w(3)}%;width:${w(6) - w(3)}%"></em><i style="width:${w(mo)}%"></i><b style="left:${w(3)}%"><span>3 mois</span></b><b style="left:${w(6)}%"><span>6</span></b><b style="left:${w(12)}%"><span>12</span></b></div>
    ${lst([lsti("Disponible immédiatement", "", eur(C.value)), lsti("À garder disponible", `${nm} mois de ${eur(C.expenses)}`, eur(C.keep)),
      lsti(miss > 0.5 ? "Manque" : "Déplaçable ailleurs", "", eur(miss > 0.5 ? miss : C.surplus), miss > 0.5 ? "neg" : C.surplus > 0.5 ? "pos" : "")])}
    <p class="note">Repère courant : 3 mois de dépenses avec des revenus stables, 6 à 12 mois pour un revenu variable.</p>`);
  /* horizon */
  const H = B.horizon, rk = B.risky, rt = B.risky_target, rx = rt ?? rk, hout = !!H && rx != null && (rx < H.low - 0.001 || rx > H.high + 0.001);
  h += repCard(!H || rx == null ? "" : hout ? "w" : "ok", "Horizon et part d'actions",
    !H ? "Année du besoin non saisie" : `${rt != null ? `${pc0(rt)} dans ta cible` : `${pc0(rk)} aujourd'hui`}, ${hout ? "hors de" : "dans"} la fourchette du profil ${H.profile}`,
    H ? `${Math.round(H.low * 100)} à ${Math.round(H.high * 100)} %` : "",
    lst([lsti("Actions et non coté aujourd'hui", "", pc0(rk)), lsti("Dans ta cible", "", pc0(rt))]) +
    `<p class="note">${H ? `Besoin de l'argent en ${H.year}${H.source == "PER" ? " (échéance du PER)" : ""}, dans ${pl(H.years, "an")}. ` : ""}Repère courant : moins de 3 ans en placements garantis, 3 à 8 ans en mixte, plus de 8 ans surtout en actions.</p>` + (H ? "" : here));
  /* tolérance */
  const ba = S.band_abs ?? 5, br = S.band_rel ?? 25, nout = AL && AL.out ? AL.out.length : 0, nt = AL ? AL.rows.filter(r => r.target != null).length : 0;
  h += repCard(!AL ? "" : nout ? "w" : "ok", "Tolérance de l'allocation", !AL ? "Pas de cible fixée" : nout ? "Hors tolérance : " + AL.out.join(", ") : "Toutes les classes sont dans la tolérance",
    AL ? `${nout} sur ${nt}` : "",
    `<p class="note">On rééquilibre quand une classe s'écarte de sa cible de plus de ${nf(0).format(ba)} points, ou de plus de ${nf(0).format(br)} % de sa cible si c'est moins. Entre deux, laisser faire évite des arbitrages inutiles.</p>` + (AL ? `<p class="note"><a href="#obj/alloc">Voir l'allocation</a></p>` : here));
  /* concentration */
  const CO = B.concentration, nl = CO.lines.length;
  const cv = [nl ? `${nl > 1 ? pl(nl, "ligne") : CO.lines[0].name} au-delà de ${pc0(CO.line_max)}` : "", CO.unlisted_over ? `non coté à ${pc0(CO.unlisted)}` : ""].filter(Boolean).join(" ; ");
  h += repCard(cv ? "w" : "ok", "Concentration", cv ? cv[0].toUpperCase() + cv.slice(1) : CO.top ? `Plus grosse ligne : ${CO.top.name}` : "Aucune ligne isolée",
    nl ? pc0(CO.lines[0].pct) : CO.top ? pc0(CO.top.pct) : "",
    (nl ? lst(CO.lines.map(x => lsti(E(x.name), `${E(x.cls)} · ${E(x.accounts.join(", "))}`, pc0(x.pct), "neg"))) : "") +
    `<p class="note">Repère : ${pc0(CO.line_max)} au plus du patrimoine sur une seule ligne non diversifiée (action en direct, produit structuré, non coté), tous comptes confondus ; les fonds et ETF ne sont pas concernés. Non coté : ${pc0(CO.unlisted)} du patrimoine, pour ${pc0(CO.unlisted_max)} au plus.</p>`);
  /* plafonds */
  const CE = B.ceilings, full = CE.rows.filter(r => r.full), nu = CE.unknown.length;
  h += repCard(full.length || nu ? "w" : CE.rows.length ? "ok" : "", "Plafonds des comptes",
    [full.length ? `Plein${full.length > 1 ? "s" : ""} : ${full.map(r => r.name).join(", ")}` : "", nu ? `${pl(nu, "plafond")} non reconnu${nu > 1 ? "s" : ""}` : ""].filter(Boolean).join(" ; ") || (CE.rows.length ? "Aucun compte plein" : "Aucun compte plafonné repéré"),
    CE.rows.length ? pl(full.length, "plein") : "",
    (CE.rows.length || CE.pea_combined ? lst(CE.rows.map(r => lsti(E(r.name), `${E(r.label)} : ${eur(r.cap)} ${r.base == "balance" ? "de solde" : "de versements"}${r.guessed ? " · deviné d'après le nom" : ""}${r.when ? ` · plein vers ${mois(r.when)}` : ""}`,
      r.full ? "plein" : "reste " + eur(r.left), r.full ? "neg" : "")).concat(CE.pea_combined ? [lsti("PEA + PEA-PME", `plafond commun de ${eur(CE.pea_combined.cap)} de versements`, CE.pea_combined.full ? "plein" : "reste " + eur(CE.pea_combined.left), CE.pea_combined.full ? "neg" : "")] : [])) : "") +
    (nu ? `<p class="note"><b>Plafond non reconnu, donc non vérifié : ${E(CE.unknown.join(", "))}.</b> Il se choisit dans la fiche du compte, sur l'ordinateur.</p>` : ""));
  /* garanties */
  const GA = B.guarantees, nov = GA.over.length;
  h += repCard(!GA.rows.length ? "" : nov ? "w" : "ok", "Garantie en cas de faillite",
    !GA.rows.length ? "Aucun compte concerné" : nov ? "Au-delà de la garantie : " + GA.over.map(x => x.institution).join(", ") : "Tout est couvert",
    nov ? eur(GA.over.reduce((t, x) => t + x.excess, 0)) : "",
    (GA.rows.length ? lst(GA.rows.map(x => lsti(E(x.institution) + (x.known ? "" : ` <span class="tag">établissement à saisir</span>`),
      `${E(x.label)} : ${eur(x.cap)}${x.people.length > 1 ? " par personne" : ""} · ${E(x.accounts.join(", "))}` +
      (x.people.length > 1 || x.people[0].who != "me" ? " · " + x.people.map(q => `${E(q.label)} ${eur(q.value)}${q.excess > 0.5 ? ` (${eur(q.excess)} non couverts)` : ""}`).join(", ") : ""),
      x.excess > 0.5 ? eur(x.excess) + " non couverts" : eur(x.value), x.excess > 0.5 ? "neg" : ""))) : "") +
    `<p class="note">Par personne et par établissement : 100 000 € pour les dépôts, 100 000 € de plus pour Livret A, LDDS et LEP ensemble, 70 000 € pour les titres d'une banque, 70 000 € pour les contrats d'un même assureur.</p>` +
    (GA.missing.length ? `<p class="note">Sans établissement saisi, chaque compte est compté seul (${E(GA.missing.join(", "))}) : il se renseigne dans la fiche du compte, sur l'ordinateur.</p>` : ""));
  return h + `<p class="note" style="margin:8px 4px">Repères courants, calculés par Cairn sur l'ordinateur. Ce ne sont pas des conseils.</p>`;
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
    h += `<div class="b"><div class="bl"><span>${E(r.cls)}${r.out ? `<span class="tag">hors tolérance</span>` : ""}</span><span>${nf(1).format(now)} % <span class="mut">/ ${nf(1).format(tg)} %</span></span></div>
    <div class="track"><div class="fill" style="width:${now / sc}%;background:${COL[i % COL.length]}"></div><div class="mark" style="left:calc(${tg / sc}% - 1px)"></div></div>
    <div class="bx">${Math.abs(r.gap) < 1 ? "à la cible" : r.gap > 0 ? `manque ${eur(r.gap)}` : `${eur(-r.gap)} au-dessus`}${r.plan ? ` · à verser : ${eur(r.plan)}` : ""}</div></div>`;
  });
  h += `</div>`;
  if (A.amount) h += `<p class="note">Répartition proposée pour un versement ponctuel de ${eur(A.amount)}, sans rien vendre.</p>`;
  if (free.length) h += `<p class="note">Hors cible : ${free.map(r => `${E(r.cls)} (${eur(r.value)})`).join(", ")}.</p>`;
  const S = (O.settings && O.settings.targets) || {};
  if (A.out) h += `<p class="note">Tolérance : ${nf(0).format(S.band_abs ?? 5)} points, ou ${nf(0).format(S.band_rel ?? 25)} % de la cible si c'est moins.${O.benchmarks ? ` <a href="#obj/rep">Repères</a>` : ""}</p>`;
  return h + `</div>` + scheduledCard();
}

function projection() {
  const P = O.projection;
  if (!P || !P.points) return `<div class="card"><p>Pas de projection dans cet export.</p></div>`;
  const S = (O.settings && O.settings.projection) || {};
  let h = `<div class="card hero"><div class="lbl">Dans ${P.years} ans, selon les hypothèses</div><div class="big">${eur(P.final)}</div>
    <div class="kpis"><div><span>En euros d'aujourd'hui</span><b>${eur(P.final_real)}</b></div><div><span>Total versé d'ici là</span><b>${eur(P.contributed)}</b></div>
    <div><span>Versement mensuel</span><b>${P.monthly_contrib ? eur(P.monthly_contrib) : "—"}</b></div>
    <div><span>Objectif${P.goal ? (P.goal_real ? ", en euros d'aujourd'hui" : ", en euros courants") : ""}</span><b>${P.goal ? eur(P.goal) + (P.goal_reached ? `<br><small class="pos">atteint en ${fmonth(P.goal_reached)}</small>` : `<br><small class="mut">non atteint en ${P.years} ans</small>`) : "—"}</b></div></div>
    ${P.goal && P.goal_mode == "swr" ? `<p class="note">Objectif « vivre de ses placements » : ${eur(P.goal)} permettent de retirer ${pct1(+String(S.swr ?? 4).replace(",", "."))} par an, soit tes dépenses annuelles.</p>` : ""}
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

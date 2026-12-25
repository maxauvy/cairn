/* Hors connexion : garde les fichiers de la page (jamais les données, qui sont dans localStorage).
   Change VERSION à chaque modification de la page pour que les téléphones la mettent à jour. */
const VERSION = "cairn-mobile-10";
const FILES = ["./", "index.html", "style.css", "app.js", "manifest.webmanifest", "icon.svg", "icon-192.png", "icon-512.png", "apple-touch-icon.png",
  "font/geologica.woff2", ...[0, 1, 2, 3, 4, 5].map(i => `galets/galet-${i}.webp`)];

self.addEventListener("install", e => {
  /* cache: "reload" : sans passer par le cache HTTP du navigateur, qui pourrait rendre l'ancien style.css avec le nouvel app.js */
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(FILES.map(f => new Request(f, {cache: "reload"})))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
/* Réseau d'abord (pour recevoir les mises à jour), cache si hors connexion. */
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;
  /* no-cache : revalide auprès du serveur (304 si rien n'a changé). Une navigation ne se recopie pas avec des options. */
  const req = e.request.mode === "navigate" ? new Request(u.href, {cache: "no-cache"}) : new Request(e.request, {cache: "no-cache"});
  e.respondWith(fetch(req).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(VERSION).then(c => c.put(e.request, copy)) }
    return r;
  }).catch(() => caches.match(e.request, {ignoreSearch: true}).then(r => r || caches.match("index.html"))));
});

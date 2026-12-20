#!/usr/bin/env python3
"""Cairn — suivi de patrimoine local : base SQLite, cours par ISIN, versements récurrents.

Aucune dépendance (bibliothèque standard Python 3.8+). Aucune donnée ne quitte
ton ordinateur, sauf les requêtes de cours (ISIN -> prix) vers des sites publics.

Commandes :
  python3 cairn.py init [fichier]     crée la base (vide, ou chargée depuis un export / seed)
  python3 cairn.py import fichier     charge un export ou un seed (--replace : remplace la base)
  python3 cairn.py serve [--port N]   ouvre le tableau de bord (http://127.0.0.1:8765)
  python3 cairn.py update             cours + versements récurrents + photo du jour
  python3 cairn.py export [fichier]   exporte toute la base en JSON (restaurable par import)
"""
import argparse, calendar, shutil, datetime as dt, json, math, os, random, re, sqlite3, sys
import threading, time, urllib.error, urllib.parse, urllib.request, webbrowser
from html import unescape as html_unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("CAIRN_DB", os.path.join(HERE, "data", "cairn.db"))
MOCK = os.environ.get("CAIRN_MOCK") == "1"  # cours simulés, pour tester sans réseau
MOCK_DELAY = float(os.environ.get("CAIRN_MOCK_DELAY", "0"))  # délai simulé par cours (s), pour voir la progression
NO_PERF_CLASSES = ("Produits structurés", "Tontine", "Compte à terme")  # jamais achetés par un versement automatique
NO_TRACK_KINDS = ("Tontine", "CAT")  # tontine : valeur connue au seul dénouement ; compte à terme : capital garanti, intérêts au terme
CASH_CLASS = {"Tontine": "Tontine", "CAT": "Compte à terme"}  # classe des liquidités d'un compte selon son type (défaut : Espèces)


def cash_class(kind):
    """Une tontine ou un compte à terme n'a pas de support : son capital est saisi en liquidités mais garde sa propre classe."""
    return CASH_CLASS.get(kind, "Espèces")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id TEXT PRIMARY KEY, name TEXT, kind TEXT, avail TEXT, opened TEXT,
  track_perf INTEGER DEFAULT 1, status TEXT DEFAULT 'ok', cash REAL DEFAULT 0, note TEXT DEFAULT '', maturity TEXT,
  anniv_exit INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, name TEXT, isin TEXT, cls TEXT, source TEXT DEFAULT 'auto',
  ticker TEXT, whole_units INTEGER DEFAULT 0, note TEXT DEFAULT '', last_status TEXT DEFAULT '', maturity TEXT);
CREATE TABLE IF NOT EXISTS positions(
  account TEXT, asset TEXT, qty REAL, avg_cost REAL, PRIMARY KEY(account, asset));
CREATE TABLE IF NOT EXISTS prices(
  asset TEXT, date TEXT, price REAL, source TEXT, PRIMARY KEY(asset, date));
CREATE TABLE IF NOT EXISTS flows(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, date TEXT, amount REAL, label TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS recurring(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, amount REAL, day INTEGER,
  next_due TEXT, end TEXT, alloc TEXT DEFAULT 'prorata', active INTEGER DEFAULT 1, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS snapshots(date TEXT PRIMARY KEY, total REAL, tracked_value REAL, tracked_invested REAL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


# ---------------------------------------------------------------- utilitaires
def today():
    return os.environ.get("CAIRN_TODAY") or dt.date.today().isoformat()


def D(s):
    return dt.date.fromisoformat(s[:10])


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    # bases créées avant l'ajout des échéances, puis des sorties sans pénalité aux anniversaires (compte à terme)
    for table, col, typ in (("accounts", "maturity", "TEXT"), ("assets", "maturity", "TEXT"), ("accounts", "anniv_exit", "INTEGER DEFAULT 0")):
        if col not in [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)]:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, typ))
    return conn


def add_month(d, day):
    y, m = (d.year + (d.month // 12), d.month % 12 + 1)
    return dt.date(y, m, min(day, calendar.monthrange(y, m)[1]))


def xirr(flows):
    """flows : liste de (date, montant) ; versements négatifs, valeur finale positive."""
    if len(flows) < 2:
        return None
    flows = sorted(flows)
    d0 = flows[0][0]
    if (flows[-1][0] - d0).days < 365:
        return None  # moins d'un an : annualiser extrapole une période trop courte
    def f(r):
        return sum(a / (1 + r) ** ((d - d0).days / 365.0) for d, a in flows)
    lo, hi = -0.95, 10.0
    try:
        flo, fhi = f(lo), f(hi)
    except (OverflowError, ZeroDivisionError):
        return None
    if flo * fhi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        fm = f(mid)
        if flo * fm <= 0:
            hi = mid
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2


def latest_price(conn, asset):
    r = conn.execute("SELECT price,date,source FROM prices WHERE asset=? ORDER BY date DESC LIMIT 1", (asset,)).fetchone()
    return (r["price"], r["date"], r["source"]) if r else None


# ---------------------------------------------------------------- cours par ISIN
# Source principale : Financial Times (recherche par ISIN, puis page de cotation).
# Secours : Boursorama (recherche par ISIN, utile pour les fonds français), puis Yahoo Finance,
# qui refuse souvent les requêtes automatiques (HTTP 429).
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept": "text/html,application/json,*/*", "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"}
FT = "https://markets.ft.com/data/"
BOURSO = "https://www.boursorama.com/"
PAUSE = 0.4  # secondes entre deux actifs, pour ne pas solliciter les sites trop vite
STALE_DAYS = 45  # une cotation plus ancienne est celle d'une place abandonnée : page écartée
JUMP = 2.0  # un cours plus de 2 fois plus haut ou plus bas que le précédent est écarté (erreur d'unité ou de place)


class Rejected(RuntimeError):
    """Cours ou page écartés par un garde-fou (place abandonnée, conversion incohérente, saut de cours) : à signaler."""


class Blocked(RuntimeError):
    """Le site refuse les requêtes automatiques : inutile d'insister pendant cette actualisation."""


class YahooBlocked(Blocked):
    """Yahoo répond 429."""


def http_get(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def isin_ok(isin):
    """Format et clé de contrôle d'un ISIN (lettres converties en nombres, puis algorithme de Luhn)."""
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin or ""):
        return False
    digits = "".join(str(int(c, 36)) for c in isin)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


_fx = {}  # taux de change de l'actualisation en cours


def ft_quote(path):
    """Cours, devise, ISIN cités et nom affichés sur une page de cotation FT (ex. 'etfs/tearsheet/summary?s=IWDA:AEX:EUR')."""
    html = http_get(FT + path)
    m = re.search(r'Price \(([A-Za-z]{3})\)</span><span class="mod-ui-data-list__value">([0-9][0-9,]*(?:\.[0-9]+)?)<', html)
    if not m:
        raise RuntimeError("pas de cours sur la page FT")
    name = re.search(r'class="mod-tearsheet-overview__header__name[^"]*">([^<]+)<', html)
    return (float(m.group(2).replace(",", "")), m.group(1), set(re.findall(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b", html)),
            name.group(1).strip() if name else "")


def fx_to_eur(cur):
    """Valeur d'une unité de `cur` en euros (GBX/GBp : pence)."""
    if cur == "EUR":
        return 1.0
    if cur in ("GBX", "GBp"):
        return fx_to_eur("GBP") / 100
    if cur not in _fx:
        _fx[cur] = ft_quote("currencies/tearsheet/summary?s=%sEUR" % cur)[0]
    return _fx[cur]


# Places de cotation FT plausibles pour le pays d'un ISIN : seul garde-fou pour les actions,
# dont la page FT ne cite pas l'ISIN.
EXCHANGES = {"FR": ("PAR",), "NL": ("AEX",), "BE": ("BRU",), "PT": ("LIS",), "IE": ("ISE", "LSE"), "LU": ("LUX",),
             "DE": ("GER", "FRA", "STU", "MUN", "DUS", "HAM", "BER"), "IT": ("MIL",), "ES": ("MAD", "MCE"),
             "AT": ("VIE",), "FI": ("HEL",), "SE": ("STO",), "DK": ("CPH",), "NO": ("OSL",), "GB": ("LSE",),
             "CH": ("SWX", "VTX"), "US": ("NYQ", "NSQ", "ASQ", "PCQ"), "CA": ("TOR",), "JP": ("TYO",)}


def ft_candidates(isin):
    """Pages de cotation FT trouvées pour un ISIN : cotations en euros d'abord, puis la cotation principale."""
    j = json.loads(http_get(FT + "searchapi/searchsecurities?query=" + urllib.parse.quote(isin)))
    secs = [s for s in (j.get("data") or {}).get("security") or [] if s.get("url")]
    secs.sort(key=lambda s: (not s.get("symbol", "").endswith(":EUR"), not s.get("isPrimary")))
    return [s["url"].lstrip("~/") for s in secs]


def _nolog(msg, level="info", **kw):
    """Journal par défaut : muet. L'actualisation en passe un qui alimente le panneau ou le terminal."""


def fetch_ft(asset, log=_nolog):
    """ISIN -> page de cotation FT (mise en cache dans `ticker`, préfixe 'ft:') -> cours en euros.

    Pour un ETF ou un fonds, la page doit citer l'ISIN, sinon elle est écartée : la recherche FT renvoie
    un titre approchant quand elle ne trouve pas. Les pages d'actions ne citent pas l'ISIN : une action
    n'est retenue que si sa place de cotation correspond au pays de l'ISIN, et son nom est indiqué.
    Une page déjà retenue (ou saisie à la main dans `ticker`) est réutilisée telle quelle."""
    isin = asset["isin"]
    if not isin_ok(isin):
        raise RuntimeError("ISIN invalide (clé de contrôle incorrecte)")
    tk = asset["ticker"] or ""
    cached = tk[3:] if tk.startswith("ft:") else None
    log("FT : page mémorisée %s" % cached.split("s=")[-1] if cached else "FT : aucune page mémorisée")
    def equity_ok(path):
        exch = (path.split("s=")[-1].split(":") + [""])[1]
        return exch in EXCHANGES.get(isin[:2], ())
    found = []
    def search():  # une seule recherche par actif
        if not found:
            found.append(ft_candidates(isin)[:6])
            log("FT : recherche par ISIN, %s" % ("%d page(s) : %s" % (len(found[0]), ", ".join(p.split("s=")[-1] for p in found[0]))
                                                 if found[0] else "aucun résultat"))
        return found[0]
    tried, errs = set(), []
    for paths in (lambda: [cached] if cached else [],
                  lambda: ["funds/tearsheet/summary?s=%s:EUR" % isin],  # un fonds est souvent introuvable par la recherche
                  lambda: [p for p in search() if not p.startswith("equities/")],
                  lambda: [p for p in search() if p.startswith("equities/") and equity_ok(p)][:2]):
        for path in paths():
            if path in tried:
                continue
            tried.add(path)
            sym = path.split("s=")[-1]
            try:
                price, cur, isins, name = ft_quote(path)
                equity = path.startswith("equities/")
                if not equity and isin not in isins:
                    raise RuntimeError("page d'un autre titre")
                src = "ft:" + sym + ("" if cur == "EUR" else " (%s→EUR)" % cur)
                if equity:  # FT n'affiche pas l'ISIN des actions : le nom permet de repérer une erreur
                    src += " · %s (action : vérifie le nom)" % (name or "?")
                return price * fx_to_eur(cur), "ft:" + path, src
            except Exception as e:
                errs.append(str(e)[:60])
                log("FT : %s écartée (%s)" % (sym, str(e)[:80]), "warn")
    raise RuntimeError("titre introuvable sur FT, ou impossible à vérifier : s'il n'est coté nulle part, passe-le en source « manuel »")


def num_fr(txt):
    return float(re.sub(r"[\s\u00a0\u202f]", "", txt).replace(",", "."))


def bourso_quote(page):
    """Cours, devise, ISIN affiché, nom, symbole Boursorama, date du cours (AAAA-MM-JJ ou None) et, pour une
    cotation en devise, sa « valeur indicative » en euros calculée par Boursorama (ou None)."""
    isin = re.search(r'class="c-faceplate__isin">\s*([A-Z]{2}[A-Z0-9]{9}[0-9])', page)
    if not isin:
        raise RuntimeError("aucune page de cotation pour cet ISIN")
    price = re.search(r'data-ist-last>\s*([0-9][0-9\s\u00a0\u202f]*(?:,[0-9]+)?)\s*<', page)
    cur = re.search(r'c-faceplate__price-currency">\s*([A-Za-z]{3})', page)
    if not price or not cur:
        raise RuntimeError("pas de cours sur la page Boursorama")
    sym = re.search(r'data-ist="([^"]+)"', page)  # le premier est celui du titre affiché
    sym = sym.group(1) if sym else None
    name = re.search(r"<title>\s*([^<]*?)\s+-\s", page)
    date = None
    for m in re.finditer(r'data-ist-init="([^"]*)"', page):  # titre coté : date de la dernière transaction
        try:
            j = json.loads(html_unescape(m.group(1)))
        except ValueError:
            continue
        if sym and j.get("symbol") == sym:
            date = (j.get("tradeDate") or "")[:10] or None
            break
    if not date:  # fonds : date de la dernière valeur liquidative
        m = re.search(r"dernier cours connu au (\d{2})/(\d{2})/(\d{4})", page)
        if m:
            date = "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))
    if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        date = None
    value = num_fr(price.group(1))
    ind = re.search(r'c-faceplate__indicative-value">\s*([0-9][0-9\s\u00a0\u202f]*(?:,[0-9]+)?)\s*EUR', page)
    name = re.sub(r"\s+Cours\s.*$", "", html_unescape(name.group(1))).strip() if name else ""  # « TOTALENERGIES Cours Action TTE, … »
    return value, cur.group(1), isin.group(1), name, sym, date, num_fr(ind.group(1)) if ind else None


def fetch_bourso(asset, log=_nolog):
    """ISIN -> page de cotation Boursorama (la recherche par ISIN y mène directement) -> cours daté, en euros.

    La page doit afficher l'ISIN de l'actif, sinon elle est écartée. La date est celle de la dernière
    cotation, ou de la dernière valeur liquidative pour un fonds."""
    isin = asset["isin"]
    if not isin_ok(isin):
        raise RuntimeError("ISIN invalide (clé de contrôle incorrecte)")
    log("Boursorama : recherche par ISIN")
    try:
        page = http_get(BOURSO + "recherche/?query=" + urllib.parse.quote(isin))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("refuse les requêtes automatiques (HTTP %d)" % e.code)
        raise
    price, cur, shown, name, sym, date, indicative = bourso_quote(page)
    if shown != isin:
        raise RuntimeError("page d'un autre titre (%s)" % shown)
    log("Boursorama : %s (%s), %s %s%s" % (name or sym, sym, ("%g" % price).replace(".", ","), cur, " au %s" % date if date else ""))
    # La recherche mène parfois à une place abandonnée (ex. une cotation londonienne arrêtée depuis des années).
    if date and (D(today()) - D(date)).days > STALE_DAYS:
        raise Rejected("place de cotation %s abandonnée : dernier cours le %s" % (sym, date))
    eur = price * fx_to_eur(cur)
    if indicative and abs(eur - indicative) > 0.05 * indicative:  # unité de cotation mal lue (pence, centimes…)
        raise Rejected("conversion incohérente sur %s : %s calculés, %s affichés par Boursorama" % (sym, fmt_eur(eur), fmt_eur(indicative)))
    src = "boursorama:%s%s%s" % (sym or isin, "" if cur == "EUR" else " (%s→EUR)" % cur, " · %s" % name if name else "")
    return eur, "bourso:" + (sym or isin), src, date


def yahoo_chart(sym):
    try:
        j = json.loads(http_get("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=5d&interval=1d" % urllib.parse.quote(sym)))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise YahooBlocked("refuse les requêtes automatiques (HTTP 429)")
        raise
    meta = j["chart"]["result"][0]["meta"]
    return float(meta["regularMarketPrice"]), meta.get("currency", "EUR")


def fetch_yahoo(asset, log=_nolog):
    """Secours : ISIN -> symbole Yahoo -> cours en euros."""
    tk = asset["ticker"] or ""
    syms = [tk] if tk and not tk.startswith(("ft:", "bourso:")) else []
    log("Yahoo : symbole mémorisé %s" % syms[0] if syms else "Yahoo : recherche du symbole par ISIN")
    if not syms:
        try:
            j = json.loads(http_get("https://query2.finance.yahoo.com/v1/finance/search?q=%s&quotesCount=8&newsCount=0" % asset["isin"]))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise YahooBlocked("refuse les requêtes automatiques (HTTP 429)")
            raise
        syms = [q["symbol"] for q in j.get("quotes", []) if q.get("symbol")][:4]
        log("Yahoo : %s" % ("symboles candidats " + ", ".join(syms) if syms else "aucun symbole trouvé"))
    best = None
    for s in syms:
        try:
            p, cur = yahoo_chart(s)
        except YahooBlocked:
            raise
        except Exception as e:
            log("Yahoo : %s sans cours (%s)" % (s, str(e)[:60]), "warn")
            continue
        if cur == "EUR":
            return p, s, "yahoo:" + s
        if best is None:
            best = (p * fx_to_eur(cur), s, "yahoo:%s (%s→EUR)" % (s, cur))
    if best:
        return best
    raise RuntimeError("aucun symbole Yahoo pour cet ISIN")


def fetch_one(conn, a, state=None, log=_nolog):
    """Cherche le cours d'un actif : FT, puis Boursorama, puis Yahoo. Si Boursorama a fourni le dernier cours
    (`ticker` en 'bourso:'), il est essayé en premier. Un site qui refuse les requêtes automatiques n'est plus
    interrogé jusqu'à la fin de l'actualisation. Retourne (cours en euros, ticker, source, date du cours ou None)."""
    state = state if state is not None else {}
    if MOCK:
        time.sleep(MOCK_DELAY)
        last = latest_price(conn, a["id"])
        base = last[0] if last else 100.0
        return round(base * (1 + random.uniform(-0.01, 0.012)), 4), None, "simulé", None
    sources = [("FT", fetch_ft), ("Boursorama", fetch_bourso), ("Yahoo", fetch_yahoo)]
    if (a["ticker"] or "").startswith("bourso:"):
        sources.insert(0, sources.pop(1))
    blocked = state.setdefault("blocked", set())
    prev = conn.execute("SELECT price, date FROM prices WHERE asset=? AND date<? AND price>0 ORDER BY date DESC LIMIT 1",
                        (a["id"], today())).fetchone()
    errs = []
    for i, (label, fn) in enumerate(sources):
        if label in blocked:
            msg = "%s : non essayé, il refuse les requêtes automatiques depuis le début de l'actualisation" % label
            errs.append(msg)
            log(msg, "warn")
            continue
        try:
            r = tuple(fn(a, log))
            r += (None,) * (4 - len(r))
            if prev and not (1 / JUMP <= r[0] / prev[0] <= JUMP):
                # gardé comme proposition : l'utilisateur peut le valider en fin d'actualisation (division d'actions…)
                state.setdefault("prev", dict(price=prev[0], date=prev[1]))
                state.setdefault("candidates", []).append(dict(source=label, price=r[0], ticker=r[1], src=r[2], date=r[3]))
                raise Rejected("cours écarté : %s, contre %s le %s ; erreur d'unité ou de place de cotation, ou division "
                                   "d'actions (dans ce cas, saisis le nouveau cours à la main)" % (fmt_eur(r[0]), fmt_eur(prev[0]), prev[1]))
            return r
        except Blocked as e:
            blocked.add(label)
            state.setdefault("blocked_why", {})[label] = str(e)
            errs.append("%s : %s" % (label, e))
            log("%s %s : il ne sera plus interrogé pendant cette actualisation" % (label, e), "warn")
        except Exception as e:
            errs.append("%s : %s" % (label, str(e) if isinstance(e, Rejected) else str(e)[:120]))
            if isinstance(e, Rejected):
                state.setdefault("rejected", []).append("%s : %s" % (label, e))
            nxt = next((l for l, _ in sources[i + 1:] if l not in blocked), None)
            log("%s : échec (%s)%s" % (label, str(e)[:120], ", essai sur %s" % nxt if nxt else ""), "warn")
    raise RuntimeError(" | ".join(errs))


def fmt_eur(x):
    return "{:,.2f}".format(x).replace(",", "\u202f").replace(".", ",") + " €"


def fmt_s(x):
    return ("%.1f s" % x).replace(".", ",")


def update_prices(conn, log=_nolog):
    """Cherche les cours en ligne. Aucune écriture n'est en cours pendant les requêtes réseau :
    chaque cours est enregistré (et la base libérée) dès qu'il est reçu."""
    # issues : ce qu'il faut regarder à la fin (actifs en échec, cours obtenus après un rejet), sans relire le journal
    res = {"ok": 0, "fail": 0, "details": [], "issues": [], "blocked": []}
    _fx.clear()
    state, todo, skipped = {}, [], 0
    for a in conn.execute("SELECT * FROM assets WHERE source='auto' AND isin IS NOT NULL AND isin<>'' ORDER BY name").fetchall():
        used = conn.execute("SELECT 1 FROM positions WHERE asset=? AND qty>0", (a["id"],)).fetchone()
        recur = conn.execute("SELECT 1 FROM recurring WHERE alloc LIKE ?", ("%" + a["id"] + "%",)).fetchone()
        if used or recur:
            todo.append(a)
        else:
            skipped += 1
    log("%d actif(s) à coter%s" % (len(todo), ", %d ignoré(s) car sans position ni versement récurrent" % skipped if skipped else ""),
        done=0, total=len(todo))
    for i, a in enumerate(todo):
        if not MOCK and i:
            time.sleep(PAUSE)
        log("%s (%s)" % (a["name"], a["isin"]), "asset", current=a["name"])
        t0 = time.time()
        state["rejected"], state["candidates"] = [], []
        state.pop("prev", None)
        try:
            price, sym, src, qdate = fetch_one(conn, a, state, log)
            d = qdate if qdate and qdate <= today() else today()  # cours daté par la source (valeur liquidative d'un fonds…)
            note = "" if d == today() else " (cours du %s)" % d
            conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (a["id"], d, price, src))
            conn.execute("UPDATE assets SET last_status=?, ticker=COALESCE(?,ticker) WHERE id=?", ("ok " + today() + " " + src + note, sym, a["id"]))
            conn.commit()
            res["ok"] += 1
            if state["rejected"]:
                res["issues"].append(dict(asset=a["id"], name=a["name"], isin=a["isin"], ok=True, reasons=state["rejected"],
                                          kept="%s%s, %s" % (fmt_eur(price), note, src)))
            log("%s : %s%s (%s, %s)" % (a["name"], fmt_eur(price), note, src, fmt_s(time.time() - t0)), "ok", done=i + 1)
        except Exception as e:
            conn.execute("UPDATE assets SET last_status=? WHERE id=?", ("échec " + today() + " : " + str(e)[:300], a["id"]))
            conn.commit()
            res["fail"] += 1
            res["details"].append("%s (%s) : %s" % (a["name"], a["isin"], e))
            reasons = [r for r in str(e).split(" | ") if "non essayé" not in r]  # les sites bloqués sont signalés une seule fois
            res["issues"].append(dict(asset=a["id"], name=a["name"], isin=a["isin"], ok=False, reasons=reasons or [str(e)], kept=None,
                                      decision=price_decision(state["prev"], state["candidates"]) if state["candidates"] else None))
            log("%s : échec après %s (%s)" % (a["name"], fmt_s(time.time() - t0), str(e)[:300]), "fail", done=i + 1)
    res["blocked"] = ["%s %s" % (k, v) for k, v in sorted(state.get("blocked_why", {}).items())]
    res["issues"].sort(key=lambda x: x["ok"])  # échecs d'abord
    conn.execute("INSERT OR REPLACE INTO meta VALUES('last_price_update',?)", (dt.datetime.now().strftime("%Y-%m-%d %H:%M"),))
    conn.commit()
    return res


SPLITS = (2, 3, 4, 5, 8, 10, 20, 25, 50, 100)  # facteurs de division ou de regroupement usuels


def price_decision(prev, cands):
    """Proposition pour un cours écarté par le garde-fou de saut, à trancher par l'utilisateur : cours proposé,
    sources qui le donnent (à 2 % près), rapport au cours précédent et division (k > 1) ou regroupement (k < 1)
    d'actions probable, si ce rapport est proche (3 %, la variation du jour) d'un facteur de division usuel."""
    c = cands[0]
    agree = [x["source"] for x in cands if abs(x["price"] / c["price"] - 1) <= 0.02]
    ratio = prev["price"] / c["price"]
    split = None
    for k, inverse in ((ratio, False), (1 / ratio, True)):
        for n in SPLITS:
            if abs(k / n - 1) <= 0.03:
                split = 1.0 / n if inverse else float(n)
    return dict(price=c["price"], date=c["date"] or today(), source=c["src"], ticker=c["ticker"], sources=agree,
                prev=prev, ratio=ratio, split=split)


def accept_price(conn, aid, price, day=None, source=None, ticker=None, split=1.0, drop_wrong=False):
    """Enregistre un cours écarté par le garde-fou de saut, après décision de l'utilisateur.
    split : division d'actions (parts × split, PRU ÷ split ; < 1 pour un regroupement).
    drop_wrong : l'historique était faux ; les cours précédents incohérents avec celui-ci sont retirés."""
    day = min(day or today(), today())
    if split <= 0:
        raise ValueError("facteur de division invalide")
    if split != 1:
        conn.execute("UPDATE positions SET qty=qty*?, avg_cost=avg_cost/? WHERE asset=?", (split, split, aid))
    dropped = 0
    if drop_wrong:
        for r in conn.execute("SELECT date, price FROM prices WHERE asset=? AND date<? ORDER BY date DESC", (aid, day)).fetchall():
            if r["price"] > 0 and 1 / JUMP <= r["price"] / price <= JUMP:
                break  # premier cours cohérent : le reste de l'historique est gardé
            conn.execute("DELETE FROM prices WHERE asset=? AND date=?", (aid, r["date"]))
            dropped += 1
    how = ("division par %g" % split if split > 1 else "regroupement de %g parts en 1" % round(1 / split) if split < 1
           else ("%d cours précédents retirés" % dropped if dropped > 1 else "%d cours précédent retiré" % dropped) if drop_wrong
           else "variation confirmée")
    src = "%s (validé à la main : %s)" % (source or "manuel", how)
    conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (aid, day, price, src))
    conn.execute("UPDATE assets SET last_status=?, ticker=COALESCE(?,ticker) WHERE id=?", ("ok %s %s" % (today(), src), ticker or None, aid))
    return how


def recap_lines(res):
    """Récapitulatif texte de ce qu'il faut vérifier après une actualisation (terminal)."""
    out = []
    for x in res["issues"]:
        out.append("%s (%s) : %s" % (x["name"], x["isin"], "aucun cours" if not x["ok"] else "cours retenu après rejet, " + x["kept"]))
        out += ["    - " + r for r in x["reasons"]]
        dc = x.get("decision")
        if dc:
            out.append("    => à trancher dans le panneau d'actualisation : %s proposé par %s%s" % (
                fmt_eur(dc["price"]), " et ".join(dc["sources"]),
                ", division d'actions par %g probable" % dc["split"] if dc["split"] and dc["split"] > 1 else
                ", regroupement d'actions probable" if dc["split"] else ""))
    out += ["Site ayant refusé les requêtes : " + b for b in res["blocked"]]
    return out


# ---------------------------------------------------------------- répartition des versements
def eligible_weights(conn, acct):
    rows = conn.execute("SELECT p.asset, p.qty, a.cls FROM positions p JOIN assets a ON a.id=p.asset WHERE p.account=? AND p.qty>0", (acct,)).fetchall()
    w = {}
    for r in rows:
        if r["cls"] in NO_PERF_CLASSES:
            continue
        lp = latest_price(conn, r["asset"])
        if lp:
            w[r["asset"]] = r["qty"] * lp[0]
    tot = sum(w.values())
    return {k: v / tot for k, v in w.items()} if tot > 0 else {}


def split(conn, acct, amount, mode):
    """Retourne [(asset_id|None, montant)] ; None = liquidités du compte."""
    if mode in (None, "", "prorata"):
        w = eligible_weights(conn, acct)
        return [(k, amount * v) for k, v in w.items()] if w else [(None, amount)]
    if mode == "cash":
        return [(None, amount)]
    if mode.startswith("asset:"):
        return [(mode[6:], amount)]
    try:
        pcts = json.loads(mode)  # [{"asset": id, "pct": 10}, ...]
        tot = sum(float(p["pct"]) for p in pcts)
        return [(p["asset"], amount * float(p["pct"]) / tot) for p in pcts]
    except Exception:
        return [(None, amount)]


def apply_buy(conn, acct, asset, euro):
    if asset is None:
        conn.execute("UPDATE accounts SET cash=MAX(0,cash+?) WHERE id=?", (euro, acct))
        return
    a = conn.execute("SELECT * FROM assets WHERE id=?", (asset,)).fetchone()
    lp = latest_price(conn, asset)
    if not a or not lp or lp[0] <= 0:
        conn.execute("UPDATE accounts SET cash=MAX(0,cash+?) WHERE id=?", (euro, acct))  # pas de cours : on garde en liquidités
        return
    price = lp[0]
    pos = conn.execute("SELECT * FROM positions WHERE account=? AND asset=?", (acct, asset)).fetchone()
    qty0, cost0 = (pos["qty"], pos["avg_cost"]) if pos else (0.0, None)
    if euro >= 0:
        if a["whole_units"]:
            cash = conn.execute("SELECT cash FROM accounts WHERE id=?", (acct,)).fetchone()["cash"] + euro
            n = math.floor(cash / price + 1e-9)
            conn.execute("UPDATE accounts SET cash=? WHERE id=?", (round(cash - n * price, 6), acct))
            dq = float(n)
        else:
            dq = euro / price
        if dq <= 0:
            return
        newq = qty0 + dq
        newc = ((cost0 or price) * qty0 + price * dq) / newq
        conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (acct, asset, newq, newc if (cost0 is not None or not pos) else None))
    else:
        dq = min(qty0, -euro / price)
        conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (acct, asset, qty0 - dq, cost0))


def process_recurring(conn, upto=None, log=_nolog):
    upto = D(upto or today())
    n = 0
    for r in conn.execute("SELECT * FROM recurring WHERE active=1").fetchall():
        acct = conn.execute("SELECT * FROM accounts WHERE id=?", (r["account"],)).fetchone()
        due = D(r["next_due"])
        while due <= upto and (not r["end"] or due <= D(r["end"])):
            conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (r["account"], due.isoformat(), r["amount"], "versement mensuel (auto)"))
            if acct["status"] == "ok":
                for asset, e in split(conn, r["account"], r["amount"], r["alloc"]):
                    apply_buy(conn, r["account"], asset, e)
            log("%s : %s au %s%s" % (acct["name"], fmt_eur(r["amount"]), due.isoformat(),
                                     "" if acct["status"] == "ok" else " (compte à compléter : versé, pas d'achat)"), "ok")
            due = add_month(due, r["day"])
            n += 1
        conn.execute("UPDATE recurring SET next_due=? WHERE id=?", (due.isoformat(), r["id"]))
    conn.commit()
    return n


# ---------------------------------------------------------------- calculs
def build(conn):
    t = today()
    accounts, by_cls, by_kind, by_avail = [], {}, {}, {}
    glob_flows, tv, ti = [], 0.0, 0.0
    total = 0.0
    for a in conn.execute("SELECT * FROM accounts ORDER BY CASE kind WHEN 'PEA' THEN 1 WHEN 'AV' THEN 2 WHEN 'PER' THEN 3 WHEN 'SCPI' THEN 4 ELSE 5 END, name").fetchall():
        pos = []
        val = a["cash"] or 0.0
        if a["cash"]:
            cc = cash_class(a["kind"])
            by_cls[cc] = by_cls.get(cc, 0) + a["cash"]
        for p in conn.execute("SELECT p.*, s.name, s.isin, s.cls, s.source, s.last_status, s.maturity, s.id AS aid FROM positions p JOIN assets s ON s.id=p.asset WHERE p.account=? AND p.qty>0 ORDER BY p.qty*0", (a["id"],)).fetchall():
            lp = latest_price(conn, p["asset"]) or (0, None, None)
            v = p["qty"] * lp[0]
            val += v
            by_cls[p["cls"]] = by_cls.get(p["cls"], 0) + v
            age = (D(t) - D(lp[1])).days if lp[1] else None
            gain = (lp[0] - p["avg_cost"]) * p["qty"] if p["avg_cost"] else None
            pos.append(dict(asset=p["aid"], name=p["name"], isin=p["isin"], cls=p["cls"], source=p["source"], qty=p["qty"],
                            price=lp[0], price_date=lp[1], price_src=lp[2], value=v, avg_cost=p["avg_cost"], gain=gain,
                            stale=bool(p["source"] == "auto" and age is not None and age > 7), status=p["last_status"], maturity=p["maturity"]))
        pos.sort(key=lambda x: -x["value"])
        fl = conn.execute("SELECT date,amount,label,id FROM flows WHERE account=? ORDER BY date", (a["id"],)).fetchall()
        invested = sum(f["amount"] for f in fl)
        tracked = bool(a["track_perf"]) and a["status"] == "ok" and a["kind"] not in NO_TRACK_KINDS
        if not a["track_perf"]:
            invested = val
        gain = val - invested if (tracked or not a["track_perf"]) else None
        irr = None
        if tracked and fl:
            irr = xirr([(D(f["date"]), -f["amount"]) for f in fl] + [(D(t), val)])
        if tracked:
            tv += val
            ti += invested
            glob_flows += [(D(f["date"]), -f["amount"]) for f in fl]
        total += val
        by_kind[a["kind"]] = by_kind.get(a["kind"], 0) + val
        by_avail[a["avail"]] = by_avail.get(a["avail"], 0) + val
        rec = conn.execute("SELECT * FROM recurring WHERE account=? AND active=1", (a["id"],)).fetchall()
        accounts.append(dict(id=a["id"], name=a["name"], kind=a["kind"], avail=a["avail"], opened=a["opened"], status=a["status"],
                             track_perf=a["track_perf"], cash=a["cash"], note=a["note"], value=val, invested=invested, gain=gain,
                             gain_pct=(gain / invested if gain is not None and invested else None), irr=irr, positions=pos,
                             flows=[dict(f) for f in fl], monthly=sum(r["amount"] for r in rec), maturity=a["maturity"],
                             anniv_exit=bool(a["anniv_exit"])))
    old = sum(-a for d, a in glob_flows if (D(t) - d).days >= 365)
    allf = sum(-a for d, a in glob_flows)
    # performance globale annualisée : seulement si la moitié du capital a plus d'un an
    g_irr = xirr(glob_flows + [(D(t), tv)]) if glob_flows and allf > 0 and old / allf >= 0.5 else None
    hist = [dict(r) for r in conn.execute("SELECT * FROM snapshots ORDER BY date").fetchall()]
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM meta").fetchall() if not r["key"].startswith("settings:")}
    monthly = sum(a["monthly"] for a in accounts)
    cfg = settings(conn)
    alloc = allocation(by_cls, cfg["targets"], monthly)
    ms = milestones(accounts)
    tax = tax_estimate(accounts, cfg["tax"])
    for r in tax["rows"]:  # prochain changement de fiscalité du compte
        r["next"] = next((m for m in ms if m["account_id"] == r["id"] and m["kind"] == "fiscal"), None)
    return dict(today=t, total=total, tracked_value=tv, tracked_invested=ti, tracked_gain=tv - ti,
                tracked_gain_pct=(tv - ti) / ti if ti else None, irr=g_irr, accounts=accounts,
                by_class=by_cls, by_kind=by_kind, by_avail=by_avail, history=hist,
                monthly=monthly, meta=meta,
                incomplete=[a["name"] for a in accounts if a["status"] != "ok"],
                settings=cfg, allocation=alloc,
                projection=projection(conn, by_cls, cfg["projection"], cfg["targets"], accounts),
                tax=tax, milestones=ms)


# ---------------------------------------------------------------- objectifs : réglages
GUARANTEED = ("Livrets", "Espèces", "Fonds euros", "Compte à terme")  # pas de fourchette haute/basse en projection

# Hypothèses par défaut, modifiables dans l'interface. Taux fiscaux : loi de finances et LFSS 2026.
DEFAULTS = {
    "targets": {"targets": {}, "contrib": None},
    "projection": {"years": 20, "inflation": 2.0, "spread": 2.0, "extra": 0, "goal": 0, "goal_real": True, "reinvest": "target",
                   "returns": {"Actions": 5.0, "Obligations": 3.0, "Immobilier": 3.5, "Non coté": 5.0, "Fonds euros": 2.5,
                               "Livrets": 1.7, "Espèces": 0.0, "Produits structurés": 4.0, "Tontine": 3.0, "Compte à terme": 2.0}},
    "tax": {"ps": 18.6, "ps_av": 17.2, "ps_immo": 17.2, "pfu_ir": 12.8, "av_ir_8y": 7.5, "av_ir_8y_high": 12.8,
            "av_premium_cap": 150000, "av_abatt": 4600, "couple": False, "immo_ir": 19.0, "tmi": 30, "per_deducted": True},
}


def settings(conn):
    """Réglages stockés dans meta (clés settings:<nom>), complétés par les valeurs par défaut."""
    out = {}
    for k, dflt in DEFAULTS.items():
        r = conn.execute("SELECT value FROM meta WHERE key=?", ("settings:" + k,)).fetchone()
        try:
            stored = json.loads(r["value"]) if r else {}
        except ValueError:
            stored = {}
        c = dict(dflt, **{kk: v for kk, v in stored.items() if kk in dflt})
        if k == "projection":
            c["returns"] = dict(dflt["returns"], **(stored.get("returns") or {}))
        out[k] = c
    return out


def fnum(x, default=0.0):
    try:
        return num(x) if x not in (None, "") else default
    except ValueError:
        return default


# ---------------------------------------------------------------- allocation cible
def fill_gaps(values, weights, amount):
    """Répartit `amount` sans rien vendre pour se rapprocher des poids cibles.

    Remplissage par niveau : on cherche L tel que sum(max(0, w*L - v)) = amount ;
    les classes les plus en retard reçoivent l'argent en premier."""
    if amount <= 0 or not weights:
        return {c: 0.0 for c in weights}
    def given(L):
        return sum(max(0.0, w * L - values.get(c, 0.0)) for c, w in weights.items())
    lo, hi = 0.0, sum(values.get(c, 0.0) for c in weights) + amount
    for _ in range(100):
        mid = (lo + hi) / 2
        if given(mid) < amount:
            lo = mid
        else:
            hi = mid
    x = {c: max(0.0, w * hi - values.get(c, 0.0)) for c, w in weights.items()}
    s = sum(x.values())
    return {c: v * amount / s for c, v in x.items()} if s else x


def allocation(by_cls, cfg, monthly):
    tg = {c: fnum(v) for c, v in (cfg.get("targets") or {}).items() if fnum(v) > 0}
    if not tg:
        return None
    tsum = sum(tg.values())
    w = {c: v / tsum for c, v in tg.items()}
    vals = {c: by_cls.get(c, 0.0) for c in tg}
    base = sum(vals.values())
    amount = fnum(cfg.get("contrib"), monthly) if cfg.get("contrib") not in (None, "") else monthly
    plan = fill_gaps(vals, w, amount)
    rows = []
    for c in sorted(set(tg) | {k for k, v in by_cls.items() if v > 0.5}, key=lambda c: (c not in tg, -by_cls.get(c, 0))):
        v = by_cls.get(c, 0.0)
        if c in tg:
            rows.append(dict(cls=c, value=v, pct=v / base if base else 0.0, target=w[c], gap=w[c] * base - v,
                             plan=plan[c], after_pct=(v + plan[c]) / (base + amount) if base + amount else 0.0))
        else:
            rows.append(dict(cls=c, value=v, pct=None, target=None, gap=None, plan=None, after_pct=None))
    return dict(target_sum=tsum, base=base, amount=amount, rows=rows,
                drift=sum(abs(r["gap"]) for r in rows if r["gap"] is not None) / 2)


# ---------------------------------------------------------------- projection
def month_key(d, k):
    m = d.year * 12 + d.month - 1 + k
    return "%04d-%02d" % (m // 12, m % 12 + 1)


def projection(conn, by_cls, cfg, targets_cfg, accounts=()):
    """Projection mois par mois, par classe d'actifs : rendement annuel supposé, versements
    récurrents actifs (jusqu'à leur date de fin) et un versement mensuel supplémentaire optionnel.

    Un support ou un compte à échéance (produit structuré, tontine…) est suivi à part : à son
    échéance, son capital est réinvesti selon la cible (ou la répartition actuelle) ou laissé en liquidités."""
    years = max(1, min(50, int(fnum(cfg.get("years"), 20))))
    infl = fnum(cfg.get("inflation")) / 100
    spread = fnum(cfg.get("spread")) / 100
    rets = {c: fnum(v) / 100 for c, v in cfg["returns"].items()}
    t0 = D(today())
    contribs = []  # (mois de début, mois de fin|None, {classe: montant})
    for r in conn.execute("SELECT * FROM recurring WHERE active=1").fetchall():
        parts = {}
        for asset, e in split(conn, r["account"], r["amount"], r["alloc"]):
            a = conn.execute("SELECT cls FROM assets WHERE id=?", (asset,)).fetchone() if asset else None
            cls = a["cls"] if a else "Espèces"
            parts[cls] = parts.get(cls, 0.0) + e
        contribs.append((r["next_due"][:7], r["end"][:7] if r["end"] else None, parts))
    tg = {c: fnum(v) for c, v in (targets_cfg.get("targets") or {}).items() if fnum(v) > 0}
    if not tg:
        tg = {c: v for c, v in by_cls.items() if v > 0 and c not in NO_PERF_CLASSES} or {"Espèces": 1.0}
    s = sum(tg.values())
    weights = {c: v / s for c, v in tg.items()}
    extra = fnum(cfg.get("extra"))
    if extra > 0:
        contribs.append((month_key(t0, 1), None, {c: extra * w for c, w in weights.items()}))
    to_cash = cfg.get("reinvest") == "cash"
    base, tranches = {c: v for c, v in by_cls.items() if v}, []
    for a in accounts:
        for p in a["positions"]:
            end = p.get("maturity") or (a.get("maturity") if a["kind"] != "PER" else None)  # PER : la date marque le déblocage possible, pas une sortie
            if end and end > t0.isoformat() and p["value"] > 0:
                tranches.append(dict(name=p["name"], account=a["name"], cls=p["cls"], end=end, value=p["value"]))
                base[p["cls"]] = max(0.0, base.get(p["cls"], 0.0) - p["value"])
        end, cash = (a.get("maturity") if a["kind"] != "PER" else None), a.get("cash") or 0.0
        if end and end > t0.isoformat() and cash > 0:  # capital d'un compte à échéance saisi sans support (tontine)
            cc = cash_class(a["kind"])
            tranches.append(dict(name=a["name"], account=a["name"], cls=cc, end=end, value=cash))
            base[cc] = max(0.0, base.get(cc, 0.0) - cash)

    def rate(c, delta):
        return max(rets.get(c, 0.0) + (0 if c in GUARANTEED else delta), -0.99)

    def run(delta, events=None):
        vals, trs = dict(base), [dict(t, v=t["value"], done=False) for t in tranches]
        put = sum(vals.values()) + sum(t["v"] for t in trs)
        def snap():
            fb = dict(vals)
            for t in trs:
                if not t["done"]:
                    fb[t["cls"]] = fb.get(t["cls"], 0.0) + t["v"]
            return sum(fb.values()), fb
        tot, fb = snap()
        pts = [(0, tot, put, fb)]
        for m in range(1, years * 12 + 1):
            for c in vals:
                vals[c] *= (1 + rate(c, delta)) ** (1 / 12.0)
            key = month_key(t0, m)
            for t in trs:
                if t["done"]:
                    continue
                t["v"] *= (1 + rate(t["cls"], delta)) ** (1 / 12.0)
                if key >= t["end"][:7]:  # échéance : le capital est à réinvestir
                    for c, w in ({"Espèces": 1.0} if to_cash else weights).items():
                        vals[c] = vals.get(c, 0.0) + t["v"] * w
                    t["done"] = True
                    if events is not None:
                        events.append(dict(name=t["name"], account=t["account"], cls=t["cls"], end=t["end"], month=key,
                                           value_now=t["value"], value=t["v"]))
            for start, end, parts in contribs:
                if start <= key and (end is None or key <= end):
                    for c, e in parts.items():
                        vals[c] = vals.get(c, 0.0) + e
                        put += e
            tot, fb = snap()
            pts.append((m, tot, put, fb))
        return pts

    events = []
    mid, low, high = run(0.0, events), run(-spread), run(spread)
    released = {(e["name"], e["account"]) for e in events}
    maturities = events + [dict(name=t["name"], account=t["account"], cls=t["cls"], end=t["end"], month=None, value_now=t["value"], value=None)
                           for t in tranches if (t["name"], t["account"]) not in released]
    points = []
    for m in range(0, years * 12 + 1, 12):
        defl = (1 + infl) ** (m / 12.0)
        points.append(dict(year=t0.year + m // 12, month=month_key(t0, m), nominal=mid[m][1], real=mid[m][1] / defl,
                           low=low[m][1], high=high[m][1], contributed=mid[m][2]))
    goal, goal_real, reached = fnum(cfg.get("goal")), bool(cfg.get("goal_real")), None
    if goal > 0:
        for m, v, _, _ in mid:
            if (v / (1 + infl) ** (m / 12.0) if goal_real else v) >= goal:
                reached = month_key(t0, m)
                break
    end = mid[-1]
    # courbe mensuelle (mois, médiane, bas, haut) pour le profil de la vue d'ensemble
    curve = [[month_key(t0, m), round(mid[m][1]), round(low[m][1]), round(high[m][1])] for m in range(len(mid))]
    return dict(years=years, points=points, curve=curve, goal=goal, goal_real=goal_real, goal_reached=reached,
                maturities=sorted(maturities, key=lambda e: e["end"]), reinvest="cash" if to_cash else "target",
                monthly_contrib=sum(sum(p.values()) for s, e, p in contribs if s <= month_key(t0, 1) and (e is None or month_key(t0, 1) <= e)),
                final_by_class=end[3], final=end[1], final_real=end[1] / (1 + infl) ** years, contributed=end[2])


# ---------------------------------------------------------------- fiscalité (sortie totale aujourd'hui)
def years_between(a, b):
    n = b.year - a.year - ((b.month, b.day) < (a.month, a.day))
    return max(n, 0)


def immo_abatt(n):
    """Abattements pour durée de détention sur plus-value immobilière (IR, prélèvements sociaux)."""
    if n < 6:
        return 0.0, 0.0
    ir = min(1.0, 0.06 * min(n - 5, 16) + (0.04 if n >= 22 else 0))
    ps = min(1.0, 0.0165 * min(n - 5, 16) + (0.016 if n >= 22 else 0) + 0.09 * max(0, min(n, 30) - 22))
    return ir, ps


def tax_estimate(accounts, cfg):
    """Ce que rapporterait la clôture de chaque compte aujourd'hui, impôts et prélèvements sociaux déduits.

    Estimation simplifiée : gain = valeur - versements nets ; pas de report de moins-values."""
    P = {k: (fnum(v) / 100 if k in ("ps", "ps_av", "ps_immo", "pfu_ir", "av_ir_8y", "av_ir_8y_high", "immo_ir", "tmi") else v)
         for k, v in cfg.items()}
    t = D(today())
    mult = 2 if P["couple"] else 1
    def age(a):
        return years_between(D(a["opened"]), t) if a.get("opened") else None
    av8 = [a for a in accounts if a["kind"] == "AV" and a["track_perf"] and (age(a) or 0) >= 8]
    av8_gain = sum(max(0.0, a["value"] - a["invested"]) for a in av8)
    av8_prem = sum(max(0.0, a["invested"]) for a in av8)
    abatt = fnum(P["av_abatt"]) * mult
    low_share = min(1.0, fnum(P["av_premium_cap"]) * mult / av8_prem) if av8_prem else 1.0
    rows = []
    for a in accounts:
        val, inv, kind, n = a["value"], a["invested"], a["kind"], age(a)
        gain = val - inv if a["track_perf"] else 0.0
        g = max(gain, 0.0)
        tax, rule, warn = 0.0, "", []
        if kind == "CAT":
            rule = "Compte à terme : intérêts imposés à la flat tax (%.1f %%) quand la banque les verse, en général à l'échéance" % (
                (P["pfu_ir"] + P["ps"]) * 100)
            warn.append("intérêts courus non estimés ; une sortie avant l'échéance les réduit ou les supprime")
        elif not a["track_perf"] or kind in ("Livret", "Espèces"):
            rule = "Livret ou espèces : exonéré, ou intérêts déjà imposés chaque année"
        elif kind == "PEA":
            if n is not None and n >= 5:
                tax, rule = g * P["ps"], "PEA de plus de 5 ans : prélèvements sociaux seuls (%.1f %%)" % (P["ps"] * 100)
            else:
                tax, rule = g * (P["pfu_ir"] + P["ps"]), "PEA de moins de 5 ans : flat tax (%.1f %%), le retrait clôture le plan" % ((P["pfu_ir"] + P["ps"]) * 100)
        elif kind == "AV":
            if n is not None and n >= 8:
                share = abatt * g / av8_gain if av8_gain else 0.0
                rate = P["av_ir_8y"] * low_share + P["av_ir_8y_high"] * (1 - low_share)
                tax = max(0.0, g - share) * rate + g * P["ps_av"]
                rule = "Assurance-vie de plus de 8 ans : abattement %s € (part de ce contrat : %s €), puis %.1f %% d'impôt + %.1f %% de prélèvements sociaux" % (
                    "{:,.0f}".format(abatt).replace(",", " "), "{:,.0f}".format(share).replace(",", " "), rate * 100, P["ps_av"] * 100)
            else:
                tax = g * (P["pfu_ir"] + P["ps_av"])
                rule = "Assurance-vie de moins de 8 ans : %.1f %% d'impôt + %.1f %% de prélèvements sociaux" % (P["pfu_ir"] * 100, P["ps_av"] * 100)
            if any(p["cls"] == "Fonds euros" for p in a.get("positions", [])):
                warn.append("prélèvements sociaux déjà retenus chaque année sur le fonds euros non déduits : impôt légèrement surestimé")
        elif kind == "PER":
            cap = min(max(inv, 0.0), val) if P["per_deducted"] else 0.0
            tax = cap * P["tmi"] + g * (P["pfu_ir"] + P["ps"])
            rule = "PER, sortie en capital à la retraite : %sgains à la flat tax (%.1f %%)" % (
                "versements déduits imposés à ta tranche (%.0f %%), " % (P["tmi"] * 100) if P["per_deducted"] else "", (P["pfu_ir"] + P["ps"]) * 100)
            warn.append("déblocage avant la retraite limité à quelques cas (achat de la résidence principale, accidents de la vie)")
        elif kind == "SCPI":
            ab_ir, ab_ps = immo_abatt(n or 0)
            tax = g * P["immo_ir"] * (1 - ab_ir) + g * P["ps_immo"] * (1 - ab_ps)
            rule = "SCPI en direct : plus-value immobilière (%.0f %% + %.1f %%), abattements pour %d an(s) de détention : %.0f %% / %.0f %%" % (
                P["immo_ir"] * 100, P["ps_immo"] * 100, n or 0, ab_ir * 100, ab_ps * 100)
            warn.append("durée calculée depuis l'ouverture du compte, pas part par part ; surtaxe au-delà de 50 000 € de plus-value non comptée")
        elif kind == "Tontine":
            rule = "Tontine : fiscalité non modélisée, aucun impôt déduit"
            warn.append("non estimé")
        else:
            tax = g * (P["pfu_ir"] + P["ps"])
            rule = "Compte-titres ou autre : flat tax (%.1f %%)" % ((P["pfu_ir"] + P["ps"]) * 100)
        if n is None and kind in ("PEA", "AV", "SCPI"):
            warn.append("date d'ouverture manquante : durée de détention inconnue")
        if a["status"] != "ok":
            warn.append("compte à compléter : versements peut-être incomplets, estimation peu fiable")
        rows.append(dict(id=a["id"], name=a["name"], kind=kind, years=n, value=val, invested=inv if a["track_perf"] else None,
                         gain=gain if a["track_perf"] else None, tax=tax, net=val - tax,
                         rule=re.sub(r"(\d)\.(\d)", r"\1,\2", rule), warnings=warn))
    gross = sum(r["value"] for r in rows)
    tax = sum(r["tax"] for r in rows)
    return dict(gross=gross, tax=tax, net=gross - tax, rows=rows)


# ---------------------------------------------------------------- calendrier : échéances et seuils fiscaux
def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 février
        return d.replace(year=d.year + n, day=28)


def milestones(accounts):
    """Dates à venir où la fiscalité d'un compte change, et échéances de comptes ou de supports.
    Les échéances déjà passées d'un support encore détenu restent listées (à mettre à jour)."""
    t, out = D(today()), []
    def add(date, a, kind, title, detail, value=None):
        out.append(dict(date=date.isoformat(), account=a["name"], account_id=a["id"], kind=kind, title=title, detail=detail,
                        value=value, overdue=date <= t, days=(date - t).days))
    for a in accounts:
        op, k = (D(a["opened"]) if a.get("opened") else None), a["kind"]
        if op and k == "PEA":
            add(add_years(op, 5), a, "fiscal", "Le PEA a 5 ans",
                "Tu peux retirer sans fermer le plan, et les gains ne supportent plus que les prélèvements sociaux. "
                "Avant cette date, un retrait ferme le plan, sauf exceptions (licenciement, invalidité, mise à la retraite anticipée).")
        elif op and k == "AV":
            add(add_years(op, 8), a, "fiscal", "L'assurance-vie a 8 ans",
                "Les gains retirés profitent d'un abattement annuel de 4 600 € (9 200 € pour un couple), puis d'un impôt de 7,5 % au lieu de 12,8 %. "
                "Si tu peux attendre, évite de retirer avant.")
        elif op and k == "SCPI":
            for n, title, detail in (
                    (6, "SCPI : 6 ans de détention", "La plus-value de revente des parts commence à bénéficier d'abattements pour durée de détention."),
                    (22, "SCPI : 22 ans de détention", "La plus-value de revente est exonérée d'impôt sur le revenu ; restent les prélèvements sociaux."),
                    (30, "SCPI : 30 ans de détention", "La plus-value de revente est totalement exonérée.")):
                add(add_years(op, n), a, "fiscal", title, detail + " Durée comptée depuis l'ouverture du compte.")
        if op and k == "CAT" and a.get("anniv_exit"):  # renouvelé chaque année : prochaine sortie possible sans pénalité
            n = years_between(op, t) + 1
            d = add_years(op, n)
            if not a.get("maturity") or d < D(a["maturity"]):
                add(d, a, "retrait", "Compte à terme : %d an%s" % (n, "s" if n > 1 else ""),
                    "Anniversaire du contrat : tu peux retirer tout ou partie du capital sans pénalité, "
                    "sinon il est reconduit pour un an. Vérifie le taux de l'année suivante.", a["value"])
        if a.get("maturity"):
            d = D(a["maturity"])
            if k == "PER":
                add(d, a, "echeance", "PER : départ à la retraite",
                    "Date saisie pour ton départ à la retraite : l'épargne du PER peut alors être débloquée, en capital ou en rente.", a["value"])
            elif k == "CAT":
                add(d, a, "echeance", "Compte à terme : échéance",
                    "Le capital et les intérêts seront versés à cette date : prévois où les réinvestir.", a["value"])
            elif k == "Tontine":
                add(d, a, "echeance", "Tontine : dénouement", "Le capital sera versé à cette date : prévois où le réinvestir.", a["value"])
            else:
                add(d, a, "echeance", "Échéance du compte", "Le capital sera disponible à cette date : prévois où le réinvestir.", a["value"])
        for p in a["positions"]:
            if p.get("maturity"):
                detail = ("Date de remboursement au plus tard. Le produit peut être remboursé plus tôt (rappel anticipé) : "
                          "prévois où réinvestir ce capital." if p["cls"] == "Produits structurés" else
                          "Échéance du support : le capital sera à réinvestir.")
                add(D(p["maturity"]), a, "echeance", "Échéance : %s" % p["name"], detail, p["value"])
    keep = [m for m in out if not m["overdue"] or (m["kind"] == "echeance" and (m["value"] or 0) > 0 and m["title"] != "PER : départ à la retraite")]
    return sorted(keep, key=lambda m: m["date"])


def snapshot(conn, log=_nolog):
    o = build(conn)
    conn.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)", (today(), o["total"], o["tracked_value"], o["tracked_invested"]))
    conn.commit()
    log("Patrimoine du %s : %s" % (today(), fmt_eur(o["total"])), "ok")


# ---------------------------------------------------------------- opérations
def num(x):
    return float(str(x).replace(",", ".").replace(" ", ""))


def do_op(conn, d):
    t = d["type"]
    note = None
    acct = d.get("account")
    date = d.get("date") or today()
    if t in ("deposit", "withdrawal"):
        amt = abs(num(d["amount"])) * (1 if t == "deposit" else -1)
        conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (acct, date, amt, d.get("label") or ("versement" if amt > 0 else "retrait")))
        if conn.execute("SELECT status FROM accounts WHERE id=?", (acct,)).fetchone()["status"] == "ok":
            for asset, e in split(conn, acct, amt, d.get("mode") or "prorata"):
                apply_buy(conn, acct, asset, e)
    elif t == "income":  # dividendes, intérêts : augmentent la valeur sans compter comme versement
        conn.execute("UPDATE accounts SET cash=cash+? WHERE id=?", (num(d["amount"]), acct))
    elif t == "acceptprice":  # cours écarté par le garde-fou de saut, validé en fin d'actualisation
        how = accept_price(conn, d["asset"], num(d["price"]), d.get("date"), d.get("source"), d.get("ticker"),
                           num(d.get("split") or 1), bool(d.get("drop_wrong")))
        note = "%s enregistré : %s" % (fmt_eur(num(d["price"])), how)
    elif t == "setprice":
        conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (d["asset"], date, num(d["price"]), "manuel"))
    elif t == "statement":  # recalage sur un relevé : écrase quantités, cours, PRU
        keep = []
        for p in d["positions"]:
            q = num(p["qty"])
            keep.append(p["asset"])
            ac = p.get("avg_cost")
            conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (acct, p["asset"], q, num(ac) if ac not in (None, "") else None))
            if p.get("price") not in (None, ""):
                conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (p["asset"], date, num(p["price"]), "relevé"))
        for r in conn.execute("SELECT asset FROM positions WHERE account=?", (acct,)).fetchall():
            if r["asset"] not in keep:
                conn.execute("DELETE FROM positions WHERE account=? AND asset=?", (acct, r["asset"]))
        if d.get("cash") not in (None, ""):
            conn.execute("UPDATE accounts SET cash=? WHERE id=?", (num(d["cash"]), acct))
    elif t == "editaccount":
        for k in ("name", "kind", "avail", "status", "track_perf", "note", "opened", "maturity", "anniv_exit"):
            if k in d:
                conn.execute("UPDATE accounts SET %s=? WHERE id=?" % k, ((d[k] or None) if k == "maturity" else d[k], acct))
    elif t == "addaccount":
        conn.execute("INSERT INTO accounts(id,name,kind,avail,opened,track_perf,status,cash,note,maturity,anniv_exit) VALUES(?,?,?,?,?,?,?,0,?,?,?)",
                     (re.sub(r"\W+", "_", d["name"].lower()), d["name"], d["kind"], d["avail"], d.get("opened") or today(), int(d.get("track_perf", 1)), "ok", "",
                      d.get("maturity") or None, int(d.get("anniv_exit", 0))))
    elif t == "addasset":
        aid = d.get("isin") or re.sub(r"\W+", "_", d["name"].lower())
        conn.execute("INSERT OR REPLACE INTO assets(id,name,isin,cls,source,ticker,whole_units,note,last_status,maturity) VALUES(?,?,?,?,?,?,?,?,'',?)",
                     (aid, d["name"], d.get("isin") or "", d["cls"], d.get("source", "auto"), d.get("ticker") or None, int(d.get("whole_units", 0)), d.get("note", ""),
                      d.get("maturity") or None))
    elif t == "editasset":
        for k in ("name", "cls", "source", "ticker", "whole_units", "isin", "maturity"):
            if k in d:
                conn.execute("UPDATE assets SET %s=? WHERE id=?" % k, ((d[k] or None) if k in ("ticker", "maturity") else d[k], d["asset"]))
    elif t == "addrecurring":
        conn.execute("INSERT INTO recurring(account,amount,day,next_due,end,alloc,active,note) VALUES(?,?,?,?,?,?,1,?)",
                     (acct, num(d["amount"]), int(d["day"]), d["next_due"], d.get("end") or None, d.get("alloc") or "prorata", d.get("note", "")))
    elif t == "editrecurring":
        for k in ("amount", "day", "next_due", "end", "alloc", "active"):
            if k in d:
                conn.execute("UPDATE recurring SET %s=? WHERE id=?" % k, (d[k] or None if k == "end" else d[k], d["id"]))
    elif t == "deleteflow":
        conn.execute("DELETE FROM flows WHERE id=?", (d["id"],))
    elif t == "deleterecurring":
        conn.execute("DELETE FROM recurring WHERE id=?", (d["id"],))
    elif t == "settings":  # réglages : allocation cible, hypothèses de projection, paramètres fiscaux
        if d.get("key") not in DEFAULTS or not isinstance(d.get("value"), dict):
            raise ValueError("réglage inconnu : %s" % d.get("key"))
        conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("settings:" + d["key"], json.dumps(d["value"], ensure_ascii=False)))
    else:
        raise ValueError("opération inconnue : %s" % t)
    conn.commit()
    snapshot(conn)
    return note


# ---------------------------------------------------------------- initialisation
TABLES = ("accounts", "assets", "positions", "prices", "flows", "recurring", "snapshots", "meta")
FORMAT = "cairn-export"
LEGACY_FORMATS = ("patrimoine-export",)
FORMAT_VERSION = 1


def _db_empty(conn):
    return not conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"]


def _load_seed(conn, s):
    """Format 'seed' : saisie simplifiée (voir examples/exemple.json)."""
    for a in s["accounts"]:
        conn.execute("INSERT INTO accounts(id,name,kind,avail,opened,track_perf,status,cash,note,maturity,anniv_exit) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (a["id"], a["name"], a["kind"], a["avail"], a.get("opened"), a.get("track_perf", 1), a.get("status", "ok"), a.get("cash", 0), a.get("note", ""), a.get("maturity"),
                      int(a.get("anniv_exit", 0))))
    for a in s["assets"]:
        conn.execute("INSERT INTO assets(id,name,isin,cls,source,ticker,whole_units,note,maturity) VALUES(?,?,?,?,?,?,?,?,?)",
                     (a["id"], a["name"], a.get("isin", ""), a["cls"], a.get("source", "auto"), a.get("ticker"), a.get("whole_units", 0), a.get("note", ""), a.get("maturity")))
    for p in s.get("positions", []):
        conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (p["account"], p["asset"], p["qty"], p.get("avg_cost")))
        conn.execute("INSERT OR IGNORE INTO prices VALUES(?,?,?,?)", (p["asset"], p["price_date"], p["price"], "relevé"))
    for f in s.get("flows", []):
        conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (f["account"], f["date"], f["amount"], f.get("label", "")))
    for r in s.get("recurring", []):
        conn.execute("INSERT INTO recurring(account,amount,day,next_due,end,alloc,active,note) VALUES(?,?,?,?,?,?,1,?)",
                     (r["account"], r["amount"], r["day"], r["next_due"], r.get("end"), r.get("alloc", "prorata"), r.get("note", "")))


def _load_full(conn, s):
    """Format 'export' : restauration fidèle de toutes les tables (ids compris)."""
    cols = {t: [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % t)] for t in TABLES}
    for t in TABLES:
        for row in s.get(t, []):
            ks = [k for k in row if k in cols[t]]  # colonnes inconnues ignorées : tolérant aux versions
            conn.execute("INSERT OR REPLACE INTO %s(%s) VALUES(%s)" % (t, ",".join(ks), ",".join("?" * len(ks))),
                         [row[k] for k in ks])


def import_json(path, replace=False):
    """Charge un export complet ou un seed. Base non vide : refuse, sauf --replace (sauvegarde .bak d'abord)."""
    s = json.load(open(path, encoding="utf-8"))
    if "accounts" not in s:
        sys.exit("Fichier non reconnu : clé 'accounts' absente.")
    conn = connect()
    if not _db_empty(conn):
        if not replace:
            sys.exit("La base contient déjà des données (%s).\n"
                     "Ajoute --replace pour la remplacer (une copie .bak est faite avant)." % DB)
        conn.close()
        bak = DB + ".bak-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(DB, bak)
        print("Copie de sécurité :", bak)
        os.remove(DB)
        conn = connect()
    if s.get("format") in (FORMAT,) + LEGACY_FORMATS:
        if s.get("version", 0) > FORMAT_VERSION:
            sys.exit("Export créé par une version plus récente de l'outil : mets l'outil à jour.")
        _load_full(conn, s)
        kind = "export complet"
    else:
        _load_seed(conn, s)
        kind = "seed"
    conn.commit()
    snapshot(conn)
    n = {t: conn.execute("SELECT COUNT(*) c FROM %s" % t).fetchone()["c"] for t in ("accounts", "assets", "positions", "flows", "recurring")}
    print("Import (%s) dans %s : %s" % (kind, DB, ", ".join("%d %s" % (v, k) for k, v in n.items())))


def export_json(path):
    conn = connect()
    out = {"format": FORMAT, "version": FORMAT_VERSION, "exported": today()}
    for t in TABLES:
        out[t] = [dict(r) for r in conn.execute("SELECT * FROM %s" % t).fetchall()]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("Export écrit :", path)


def update_all(log=_nolog):
    conn = connect()
    try:
        log("Versements récurrents", "step")
        n = process_recurring(conn, log=log)
        if not n:
            log("Aucun versement dû")
        log("Cours", "step")
        res = update_prices(conn, log)
        log("Photo du jour", "step")
        snapshot(conn, log)
    finally:
        conn.close()
    return dict(recurring_added=n, prices=res)


# ---------------------------------------------------------------- actualisation en arrière-plan
# Une seule à la fois ; l'interface suit sa progression via GET /api/refresh.
JOB = dict(id=0, running=False, started=None, finished=None, step=None, done=0, total=0, current=None, log=[], result=None, error=None)
JOB_LOCK = threading.Lock()


def job_resolve(asset, note):
    """Marque une décision prise dans le récapitulatif de la dernière actualisation."""
    with JOB_LOCK:
        for x in ((JOB.get("result") or {}).get("prices") or {}).get("issues", []):
            if x["asset"] == asset:
                x["resolved"] = note


def job_status():
    with JOB_LOCK:
        return json.loads(json.dumps(JOB))


def _job_log(msg, level="info", **kw):
    with JOB_LOCK:
        JOB["log"].append(dict(t=dt.datetime.now().strftime("%H:%M:%S"), level=level, msg=msg))
        del JOB["log"][:-500]
        if level == "step":
            JOB["step"] = msg
        for k in ("done", "total", "current"):
            if k in kw:
                JOB[k] = kw[k]


def _run_job():
    t0 = time.time()
    try:
        r, err = update_all(_job_log), None
        _job_log("Terminé en %s" % fmt_s(time.time() - t0), "done")
    except Exception as e:
        r, err = None, str(e)
        _job_log("Interrompu : %s" % e, "fail")
    with JOB_LOCK:
        JOB.update(running=False, finished=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), current=None, result=r, error=err)


def start_refresh():
    """Lance une actualisation si aucune n'est en cours. Retourne True si elle vient d'être lancée."""
    with JOB_LOCK:
        if JOB["running"]:
            return False
        JOB.update(id=JOB["id"] + 1, running=True, started=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), finished=None,
                   step=None, done=0, total=0, current=None, log=[], result=None, error=None)
    threading.Thread(target=_run_job, daemon=True).start()
    return True


# ---------------------------------------------------------------- serveur web
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(HERE, "index.html"), "rb").read(), "text/html; charset=utf-8")
        if self.path == "/api/overview":
            conn = connect()
            try:
                return self._send(200, json.dumps(build(conn)))
            finally:
                conn.close()
        if self.path == "/api/refresh":
            return self._send(200, json.dumps(job_status()))
        if self.path == "/api/assets":
            conn = connect()
            rows = []
            for a in conn.execute("SELECT * FROM assets ORDER BY cls, name").fetchall():
                lp = latest_price(conn, a["id"])
                rows.append(dict(dict(a), price=lp[0] if lp else None, price_date=lp[1] if lp else None, price_src=lp[2] if lp else None))
            rec = [dict(r) for r in conn.execute("SELECT r.*, a.name AS account_name FROM recurring r JOIN accounts a ON a.id=r.account ORDER BY a.name").fetchall()]
            return self._send(200, json.dumps(dict(assets=rows, recurring=rec)))
        self._send(404, "{}")

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n) or b"{}")
            conn = connect()
            try:
                if self.path == "/api/op":
                    note = do_op(conn, d)
                    if d.get("type") == "acceptprice":
                        job_resolve(d["asset"], note)
                    return self._send(200, json.dumps({"ok": True}))
                if self.path == "/api/refresh":
                    launched = start_refresh()
                    return self._send(200, json.dumps(dict(job_status(), ok=True, launched=launched)))
                self._send(404, "{}")
            finally:
                conn.close()
        except Exception as e:
            self._send(400, json.dumps({"ok": False, "error": str(e)}))


def serve(port, open_browser=True):
    conn = connect()
    process_recurring(conn)  # rattrape les versements dus à l'ouverture
    snapshot(conn)
    conn.close()
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)  # écoute uniquement en local
    url = "http://127.0.0.1:%d" % port
    print("Tableau de bord : %s   (Ctrl+C pour arrêter)" % url)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("init"); p.add_argument("fichier", nargs="?")
    p = sub.add_parser("import"); p.add_argument("fichier"); p.add_argument("--replace", action="store_true")
    p = sub.add_parser("serve"); p.add_argument("--port", type=int, default=8765); p.add_argument("--no-browser", action="store_true")
    sub.add_parser("update")
    p = sub.add_parser("export"); p.add_argument("path", nargs="?", default=os.path.join(HERE, "data", "export-%s.json" % today()))
    a = ap.parse_args()
    if a.cmd == "init":
        if a.fichier:
            import_json(a.fichier)
        else:
            connect(); print("Base vide créée :", DB)
    elif a.cmd == "import":
        import_json(a.fichier, a.replace)
    elif a.cmd == "serve":
        serve(a.port, not a.no_browser)
    elif a.cmd == "update":
        def cli_log(msg, level="info", **kw):
            mark = {"step": "\n== ", "asset": "\n  ", "ok": "    ok  ", "fail": "    !!  ", "warn": "    ..  "}.get(level, "    ")
            print(mark + msg, flush=True)
        r = update_all(cli_log)
        print("\nVersements ajoutés : %d | cours mis à jour : %d | échecs : %d" % (r["recurring_added"], r["prices"]["ok"], r["prices"]["fail"]))
        lines = recap_lines(r["prices"])
        print("\n== À vérifier\n" + "\n".join("  " + l for l in lines) if lines else "Rien à vérifier.")
    elif a.cmd == "export":
        export_json(a.path)
    else:
        ap.print_help()

#!/usr/bin/env python3
"""Cairn — suivi de patrimoine local : base SQLite, cours par ISIN, versements récurrents.

Aucune dépendance (bibliothèque standard Python 3.8+). Aucune donnée ne quitte
ton ordinateur, sauf les requêtes de cours (ISIN -> prix) vers des sites publics.

Aide : python3 cairn.py --help, ou python3 cairn.py help <commande>.
"""
import argparse, base64, bisect, calendar, difflib, getpass, hashlib, hmac, shutil, datetime as dt, json, math, os, random, re, sqlite3, subprocess, sys
import unicodedata
import threading, time, urllib.error, urllib.parse, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from html import unescape as html_unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("CAIRN_DB", os.path.join(HERE, "data", "cairn.db"))
PORT = int(os.environ.get("CAIRN_PORT") or 8765)  # port par défaut du tableau de bord
PORT_TRIES = 20  # sans --port : ports essayés à la suite si le premier est déjà pris
MOCK = os.environ.get("CAIRN_MOCK") == "1"  # cours simulés, pour tester sans réseau
MOCK_DELAY = float(os.environ.get("CAIRN_MOCK_DELAY", "0"))  # délai simulé par cours (s), pour voir la progression
NO_PERF_CLASSES = ("Produits structurés", "Tontine", "Compte à terme")  # jamais achetés par un versement automatique
ACCOUNT_KINDS = ("PEA", "AV", "PER", "CTO", "SCPI", "Livret", "CAT", "Espèces", "Tontine")
NO_TRACK_KINDS = ("Tontine", "CAT")  # tontine : valeur connue au seul dénouement ; compte à terme : capital garanti, intérêts au terme
CASH_CLASS = {"Tontine": "Tontine", "CAT": "Compte à terme"}  # classe des liquidités d'un compte selon son type (défaut : Espèces)


def cash_class(kind):
    """Une tontine ou un compte à terme n'a pas de support : son capital est saisi en liquidités mais garde sa propre classe."""
    return CASH_CLASS.get(kind, "Espèces")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id TEXT PRIMARY KEY, name TEXT, kind TEXT, avail TEXT, opened TEXT,
  track_perf INTEGER DEFAULT 1, status TEXT DEFAULT 'ok', cash REAL DEFAULT 0, note TEXT DEFAULT '', maturity TEXT,
  anniv_exit INTEGER DEFAULT 0, ceiling TEXT, institution TEXT, guarantee TEXT, holder TEXT, joint_share REAL, fee REAL, rate REAL, closed TEXT);
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, name TEXT, isin TEXT, cls TEXT, source TEXT DEFAULT 'auto',
  ticker TEXT, whole_units INTEGER DEFAULT 0, note TEXT DEFAULT '', last_status TEXT DEFAULT '', maturity TEXT, terms TEXT,
  fee REAL, fee_auto REAL, fee_date TEXT);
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
CREATE TABLE IF NOT EXISTS properties(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, usage TEXT, value REAL, value_date TEXT, share REAL DEFAULT 100, bought TEXT, price REAL);
CREATE TABLE IF NOT EXISTS loans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, kind TEXT, rate REAL, payment REAL, amount REAL, first TEXT, end TEXT,
  insurance REAL DEFAULT 0, share REAL DEFAULT 100, property INTEGER, steps TEXT);
CREATE TABLE IF NOT EXISTS benchmark(date TEXT PRIMARY KEY, price REAL);
CREATE TABLE IF NOT EXISTS incomes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, date TEXT, amount REAL, kind TEXT, dest TEXT, asset TEXT);
CREATE TABLE IF NOT EXISTS account_history(
  date TEXT, account TEXT, value REAL, est INTEGER DEFAULT 0, market REAL, PRIMARY KEY(date, account));
CREATE TABLE IF NOT EXISTS undo(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, label TEXT, diff TEXT);
"""


# ---------------------------------------------------------------- utilitaires
def today():
    return os.environ.get("CAIRN_TODAY") or dt.date.today().isoformat()


def D(s):
    return dt.date.fromisoformat(s[:10])


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    return prepare(sqlite3.connect(DB))


def prepare(conn):
    """Crée les tables manquantes et met à niveau une base d'une version précédente."""
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    # bases créées avant l'ajout des échéances, puis des conditions des produits structurés,
    # puis des sorties sans pénalité aux anniversaires (compte à terme), puis du plafond réglementaire (vide : deviné du nom),
    # puis de l'établissement et de la garantie en cas de faillite (vide : déduite du type), puis du titulaire et de sa part d'un compte joint,
    # puis de la date de clôture (vide : compte ouvert)
    for table, col, typ in (("accounts", "maturity", "TEXT"), ("assets", "maturity", "TEXT"), ("assets", "terms", "TEXT"),
                            ("accounts", "anniv_exit", "INTEGER DEFAULT 0"), ("accounts", "ceiling", "TEXT"),
                            ("accounts", "institution", "TEXT"), ("accounts", "guarantee", "TEXT"),
                            ("accounts", "holder", "TEXT"), ("accounts", "joint_share", "REAL"), ("accounts", "fee", "REAL"), ("accounts", "rate", "REAL"), ("accounts", "closed", "TEXT"),
                            ("assets", "fee", "REAL"), ("assets", "fee_auto", "REAL"), ("assets", "fee_date", "TEXT"), ("loans", "steps", "TEXT")):
        if col not in [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)]:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, typ))
    return conn


def add_months(d, n):
    """Même jour, n mois plus tard (ramené au dernier jour du mois si besoin)."""
    m = d.year * 12 + d.month - 1 + n
    y, m = m // 12, m % 12 + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def months_between(a, b):
    return (b.year - a.year) * 12 + b.month - a.month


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
# Secours : Boursorama (recherche par ISIN, utile pour les fonds français), Euodia (supports d'assurance vie
# non cotés : SCI, SC), puis Yahoo Finance,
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
_fees = {}  # ISIN -> frais annuels (%) lus pendant l'actualisation


def ft_quote(path):
    """Cours, devise, ISIN cités, nom et frais courants (ou None) affichés sur une page de cotation FT (ex. 'etfs/tearsheet/summary?s=IWDA:AEX:EUR')."""
    html = http_get(FT + path)
    m = re.search(r'Price \(([A-Za-z]{3})\)</span><span class="mod-ui-data-list__value">([0-9][0-9,]*(?:\.[0-9]+)?)<', html)
    if not m:
        raise RuntimeError("pas de cours sur la page FT")
    name = re.search(r'class="mod-tearsheet-overview__header__name[^"]*">([^<]+)<', html)
    return (float(m.group(2).replace(",", "")), m.group(1), set(re.findall(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b", html)),
            name.group(1).strip() if name else "", ft_fee(html))


def ft_fee(html):
    m = re.search(r"Ongoing charge</th><td>\s*([0-9.]+)%", html)
    return float(m.group(1)) if m else None


def bourso_fee(page):
    """Frais courants d'un fonds, ou frais de gestion maximum d'un ETF, affichés par Boursorama (% par an, ou None)."""
    txt = re.sub(r"\s+", " ", html_unescape(re.sub(r"<[^>]+>", " ", page)))
    m = (re.search(r"Frais courants?(?: dont frais de gestion)? ([0-9]+(?:,[0-9]+)?) ?%", txt)
         or re.search(r"Frais de gestion maximum ([0-9]+(?:,[0-9]+)?) ?%", txt))
    return num_fr(m.group(1)) if m else None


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
                price, cur, isins, name, fee = ft_quote(path)
                equity = path.startswith("equities/")
                if not equity and isin not in isins:
                    raise RuntimeError("page d'un autre titre")
                _fees[isin] = fee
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
    _fees[isin] = bourso_fee(page)
    log("Boursorama : %s (%s), %s %s%s" % (name or sym, sym, ("%g" % price).replace(".", ","), cur, " au %s" % date if date else ""))
    # La recherche mène parfois à une place abandonnée (ex. une cotation londonienne arrêtée depuis des années).
    if date and (D(today()) - D(date)).days > STALE_DAYS:
        raise Rejected("place de cotation %s abandonnée : dernier cours le %s" % (sym, date))
    eur = price * fx_to_eur(cur)
    if indicative and abs(eur - indicative) > 0.05 * indicative:  # unité de cotation mal lue (pence, centimes…)
        raise Rejected("conversion incohérente sur %s : %s calculés, %s affichés par Boursorama" % (sym, fmt_eur(eur), fmt_eur(indicative)))
    src = "boursorama:%s%s%s" % (sym or isin, "" if cur == "EUR" else " (%s→EUR)" % cur, " · %s" % name if name else "")
    return eur, "bourso:" + (sym or isin), src, date


EUODIA = "https://www.euodia.fr/assurance-vie/support-"


def euodia_quote(page):
    """Valeur liquidative, date (AAAA-MM-JJ), ISIN affiché et nom d'une fiche de support d'assurance vie Euodia."""
    isin = re.search(r"<div>Code ISIN</div>\s*<div>\s*([A-Z]{2}[A-Z0-9]{9}[0-9])\s*</div>", page)
    if not isin:
        raise RuntimeError("aucune fiche de support pour cet ISIN")
    m = re.search(r'Valeur liquidative</div>\s*<div>\s*au (\d{2})/(\d{2})/(\d{4})\s*</div>\s*<div class="value">\s*'
                  r'([0-9][0-9\s\u00a0\u202f]*(?:,[0-9]+)?)\s*(?:&nbsp;)?\s*€', page)
    if not m:
        raise RuntimeError("pas de valeur liquidative sur la fiche Euodia")
    name = re.search(r"<title>\s*Support Assurance-vie\s+([^<]*?)\s+-\s+Euodia", page)
    date = "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))
    return num_fr(m.group(4)), date, isin.group(1), html_unescape(name.group(1)).strip() if name else ""


def fetch_euodia(asset, log=_nolog):
    """Secours pour les supports d'assurance vie non cotés (SCI, SC, fonds réservés aux assureurs) :
    ISIN -> fiche Euodia (adresse construite sur l'ISIN) -> dernière valeur liquidative en euros, datée.
    La fiche doit afficher l'ISIN de l'actif ; un ISIN inconnu renvoie vers une page de liste, sans ISIN."""
    isin = asset["isin"]
    if not isin_ok(isin):
        raise RuntimeError("ISIN invalide (clé de contrôle incorrecte)")
    log("Euodia : fiche du support %s" % isin)
    try:
        page = http_get(EUODIA + urllib.parse.quote(isin) + "/")
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("refuse les requêtes automatiques (HTTP %d)" % e.code)
        raise
    price, date, shown, name = euodia_quote(page)
    if shown != isin:
        raise RuntimeError("fiche d'un autre support (%s)" % shown)
    log("Euodia : %s, %s € au %s" % (name or isin, ("%g" % price).replace(".", ","), date))
    if (D(today()) - D(date)).days > STALE_DAYS:
        raise Rejected("valeur liquidative trop ancienne sur Euodia : %s" % date)
    return price, "euodia:" + isin, "euodia:%s%s" % (isin, " · %s" % name if name else ""), date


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
    syms = [tk] if tk and not tk.startswith(("ft:", "bourso:", "euodia:")) else []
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


SGX = "https://api.sgx.com/indices/v1.0/"


def fetch_sgx(asset, log=_nolog):
    """Niveau d'un indice publié par SGX (indices iEdge, sous-jacents de produits structurés) : `ticker` en 'sgx:CODE'.
    C'est un niveau d'indice en points, pas un cours en euros."""
    code = (asset["ticker"] or "")[4:].strip().upper()
    log("SGX : niveau de l'indice %s" % code)
    try:
        j = json.loads(http_get(SGX + "pid/%s/" % urllib.parse.quote(code)))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("refuse les requêtes automatiques (HTTP %d)" % e.code)
        raise
    r = next((x for x in j.get("data") or [] if x.get("lp") is not None), None)
    if not r:
        raise RuntimeError("indice %s inconnu de SGX" % code)
    if (r.get("pid") or code).upper() != code:
        raise RuntimeError("niveau d'un autre indice (%s)" % r.get("pid"))
    t = str(r.get("trading_time") or "")
    # L'API date chaque clôture de la veille (le niveau de base 900 de l'EZMS10DG, fixé le 12/05/2026, y est daté
    # du 11/05 ; les clôtures du vendredi y sont datées du jeudi) : un jour est ajouté.
    date = (D("%s-%s-%s" % (t[:4], t[4:6], t[6:8])) + dt.timedelta(days=1)).isoformat() if re.match(r"\d{8}", t) else None
    log("SGX : %s, %s points%s" % (r.get("n") or code, ("%g" % r["lp"]).replace(".", ","), " au %s" % date if date else ""))
    return float(r["lp"]), None, "sgx:%s%s" % (code, " · %s" % r["n"] if r.get("n") else ""), date


ECB = "https://data-api.ecb.europa.eu/service/data/"


def fetch_ecb(asset, log=_nolog):
    """Dernière valeur d'une série de l'API de données de la BCE (`ticker` en 'ecb:FLUX/CLÉ'), par exemple
    l'Euribor 12 mois en moyenne mensuelle. Datée du dernier jour de la période."""
    key = (asset["ticker"] or "")[4:].strip()
    log("BCE : série %s" % key)
    try:
        txt = http_get(ECB + "%s?lastNObservations=1&format=csvdata" % urllib.parse.quote(key, safe="/._"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise Blocked("refuse les requêtes automatiques (HTTP %d)" % e.code)
        raise RuntimeError("série %s inconnue de la BCE (HTTP %d)" % (key, e.code))
    import csv, io
    rows = [r for r in csv.DictReader(io.StringIO(txt)) if r.get("OBS_VALUE")]
    if not rows:
        raise RuntimeError("série %s sans valeur" % key)
    r = rows[-1]
    per = r["TIME_PERIOD"]
    if re.match(r"^\d{4}-\d{2}$", per):  # mois : dernier jour du mois
        y, m = int(per[:4]), int(per[5:7])
        per = dt.date(y, m, calendar.monthrange(y, m)[1]).isoformat()
    title = r.get("TITLE") or key
    log("BCE : %s, %s au %s" % (title, ("%g" % float(r["OBS_VALUE"])).replace(".", ","), per))
    return float(r["OBS_VALUE"]), None, "ecb:%s · %s" % (key.split(".")[-2] if "." in key else key, title), per[:10]


def find_fee(a, price_src, state, log=_nolog):
    """Frais annuels d'un support : lus sur la page qui a donné le cours, sinon cherchés sur Boursorama (une fois par mois).
    Retourne (frais en % ou None, vrai si la recherche a eu lieu)."""
    if MOCK or not a["isin"] or a["cls"] in FEE_FREE or "equities/" in (a["ticker"] or "") or "(action :" in (price_src or ""):
        return None, False
    if _fees.get(a["isin"]) is not None:
        return _fees[a["isin"]], True
    if a["fee_date"] and (D(today()) - D(a["fee_date"])).days < 30:
        return None, False
    if (price_src or "").startswith("boursorama:") or "Boursorama" in state.get("blocked", ()):
        return None, True
    try:
        page = http_get(BOURSO + "recherche/?query=" + urllib.parse.quote(a["isin"]))
        shown = re.search(r'class="c-faceplate__isin">\s*([A-Z0-9]{12})', page)
        fee = bourso_fee(page) if shown and shown.group(1) == a["isin"] else None
    except Exception as e:
        log("Frais de %s : non trouvés (%s)" % (a["name"], str(e)[:60]))
        return None, True
    return fee, True


def fetch_one(conn, a, state=None, log=_nolog):
    """Cherche le cours d'un actif : FT, puis Boursorama, Euodia et Yahoo. Si Boursorama ou Euodia a fourni le
    dernier cours (`ticker` en 'bourso:' ou 'euodia:'), il est essayé en premier. Un site qui refuse les requêtes automatiques n'est plus
    interrogé jusqu'à la fin de l'actualisation. Retourne (cours en euros, ticker, source, date du cours ou None)."""
    state = state if state is not None else {}
    if MOCK:
        time.sleep(MOCK_DELAY)
        last = latest_price(conn, a["id"])
        base = last[0] if last else 100.0
        return round(base * (1 + random.uniform(-0.01, 0.012)), 4), None, "simulé", None
    sources = [("FT", fetch_ft), ("Boursorama", fetch_bourso), ("Euodia", fetch_euodia), ("Yahoo", fetch_yahoo)]
    if (a["ticker"] or "").startswith("sgx:"):  # indice SGX : pas d'ISIN, une seule source
        sources = [("SGX", fetch_sgx)]
    elif (a["ticker"] or "").startswith("ecb:"):  # taux publié par la BCE
        sources = [("BCE", fetch_ecb)]
    elif (a["ticker"] or "").startswith("bourso:"):
        sources.insert(0, sources.pop(1))
    elif (a["ticker"] or "").startswith("euodia:"):  # support non coté : Euodia a fourni le dernier cours
        sources.insert(0, sources.pop(2))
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


def fr_date(s):
    return D(s).strftime("%d/%m/%Y")


def fmt_eur(x):
    return "{:,.2f}".format(x).replace(",", "\u202f").replace(".", ",") + " €"


def euros(x):
    """Montant rond pour un texte affiché, sans coupure de ligne possible."""
    return "{:,.0f}".format(x).replace(",", "\u202f") + "\u00a0€"


def public_eur(x):
    """Montant public (plafond, abattement) : le caractère invisible avant l'espace évite qu'il soit masqué avec les montants
    personnels (hid dans index.html, txt dans mobile/app.js)."""
    return euros(x).replace("\u00a0€", "\u2060\u00a0€")


def fmt_s(x):
    return ("%.1f s" % x).replace(".", ",")


def quote_of(conn, asset):
    """Dernier cours connu d'un actif et parts détenues, tous comptes confondus."""
    lp = latest_price(conn, asset)
    qty = conn.execute("SELECT COALESCE(SUM(qty),0) FROM positions WHERE asset=?", (asset,)).fetchone()[0]
    return dict(price=lp[0] if lp else None, date=lp[1] if lp else None, qty=qty)


def update_prices(conn, log=_nolog):
    """Cherche les cours en ligne. Aucune écriture n'est en cours pendant les requêtes réseau :
    chaque cours est enregistré (et la base libérée) dès qu'il est reçu."""
    # issues : ce qu'il faut regarder à la fin (actifs en échec, cours obtenus après un rejet), sans relire le journal
    res = {"ok": 0, "fail": 0, "details": [], "issues": [], "blocked": []}
    _fx.clear()
    _fees.clear()
    state, todo, skipped = {}, [], 0
    under = underlyings_in_use(conn)
    for a in conn.execute("SELECT * FROM assets WHERE source='auto' AND ((isin IS NOT NULL AND isin<>'') OR ticker LIKE 'sgx:%' OR ticker LIKE 'ecb:%') "
                          "ORDER BY name").fetchall():
        used = a["id"] in under or conn.execute("SELECT 1 FROM positions WHERE asset=? AND qty>0", (a["id"],)).fetchone()
        recur = conn.execute("SELECT 1 FROM recurring WHERE alloc LIKE ?", ("%" + a["id"] + "%",)).fetchone()
        if used or recur:
            todo.append(a)
        else:
            skipped += 1
    log("%d actif(s) à coter%s" % (len(todo), ", %d ignoré(s) car sans position ni versement récurrent" % skipped if skipped else ""),
        done=0, total=len(todo), items=[
            dict(asset=a["id"], name=a["name"], state="wait", before=quote_of(conn, a["id"]), after=None,  # pour montrer ce qui a changé
                 unit="%" if (a["ticker"] or "").startswith("ecb:") else "pts" if (a["ticker"] or "").startswith("sgx:") else "€") for a in todo])
    for i, a in enumerate(todo):
        if not MOCK and i:
            time.sleep(PAUSE)
        log("%s (%s)" % (a["name"], a["isin"] or a["ticker"]), "asset", current=a["name"], item=dict(asset=a["id"], state="run"))
        t0 = time.time()
        state["rejected"], state["candidates"] = [], []
        state.pop("prev", None)
        try:
            price, sym, src, qdate = fetch_one(conn, a, state, log)
            d = qdate if qdate and qdate <= today() else today()  # cours daté par la source (valeur liquidative d'un fonds…)
            note = "" if d == today() else " (cours du %s)" % d
            conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (a["id"], d, price, src))
            conn.execute("UPDATE assets SET last_status=?, ticker=COALESCE(?,ticker) WHERE id=?", ("ok " + today() + " " + src + note, sym, a["id"]))
            if src.startswith("sgx:") and " · " in src and a["name"] == "Indice " + a["ticker"][4:]:  # indice créé avec son seul code
                conn.execute("UPDATE assets SET name=? WHERE id=?", (src.split(" · ", 1)[1], a["id"]))
            conn.commit()
            fee, looked = find_fee(a, src, state, log)
            if looked:
                conn.execute("UPDATE assets SET fee_auto=COALESCE(?,fee_auto), fee_date=? WHERE id=?", (fee, today(), a["id"]))
                conn.commit()
            res["ok"] += 1
            if state["rejected"]:
                res["issues"].append(dict(asset=a["id"], name=a["name"], isin=a["isin"], ok=True, reasons=state["rejected"],
                                          kept="%s%s, %s" % (fmt_eur(price), note, src)))
            log("%s : %s%s (%s, %s)" % (a["name"], fmt_eur(price), note, src, fmt_s(time.time() - t0)), "ok", done=i + 1,
                item=dict(asset=a["id"], state="ok", after=quote_of(conn, a["id"])))
        except Exception as e:
            conn.execute("UPDATE assets SET last_status=? WHERE id=?", ("échec " + today() + " : " + str(e)[:300], a["id"]))
            conn.commit()
            res["fail"] += 1
            res["details"].append("%s (%s) : %s" % (a["name"], a["isin"] or a["ticker"], e))
            reasons = [r for r in str(e).split(" | ") if "non essayé" not in r]  # les sites bloqués sont signalés une seule fois
            res["issues"].append(dict(asset=a["id"], name=a["name"], isin=a["isin"], ok=False, reasons=reasons or [str(e)], kept=None,
                                      decision=price_decision(state["prev"], state["candidates"]) if state["candidates"] else None))
            log("%s : échec après %s (%s)" % (a["name"], fmt_s(time.time() - t0), str(e)[:300]), "fail", done=i + 1,
                item=dict(asset=a["id"], state="fail"))
    res["blocked"] = ["%s %s" % (k, v) for k, v in sorted(state.get("blocked_why", {}).items())]
    res["issues"].sort(key=lambda x: x["ok"])  # échecs d'abord
    conn.execute("INSERT OR REPLACE INTO meta VALUES('last_price_update',?)", (dt.datetime.now().strftime("%Y-%m-%d %H:%M"),))
    conn.commit()
    return res


# ---------------------------------------------------------------- indice de référence
# ETF capitalisant coté en euros : ses dividendes sont réinvestis et ses frais (0,20 % par an) déjà dans son cours.
BENCH = {"name": "MSCI World", "etf": "iShares Core MSCI World (IWDA)", "isin": "IE00B4L5Y983", "xid": "21219650"}
MONTHS_EN = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def ft_history(xid, start, end):
    """Clôtures quotidiennes [(AAAA-MM-JJ, cours)] d'un titre FT entre deux dates, dans l'ordre."""
    j = json.loads(http_get(FT + "equities/ajax/get-historical-prices?startDate=%s&endDate=%s&symbol=%s" % (
        start.replace("-", "/"), end.replace("-", "/"), xid), timeout=40))
    out = {}
    for row in re.findall(r"<tr>(.*?)</tr>", j.get("html") or "", re.S):
        d = re.search(r">\w{3}, (\w{3}) (\d{1,2}), (\d{4})<", row)
        cells = re.findall(r"<td>([0-9][0-9,]*(?:\.[0-9]+)?)</td>", row)  # ouverture, plus haut, plus bas, clôture
        if d and d.group(1) in MONTHS_EN and len(cells) >= 4 and float(cells[3].replace(",", "")) > 0:
            out["%s-%02d-%02d" % (d.group(3), MONTHS_EN[d.group(1)], int(d.group(2)))] = float(cells[3].replace(",", ""))
    return sorted(out.items())


def mock_history(start, end):
    d, out = D(start), []
    while d <= D(end):
        out.append((d.isoformat(), round(50 * 1.07 ** ((d - dt.date(2015, 1, 1)).days / 365.25), 4)))
        d += dt.timedelta(days=1)
    return out


def update_benchmark(conn, log=_nolog):
    """Complète l'historique de l'indice, depuis le premier versement suivi. Un échec n'arrête pas l'actualisation."""
    first = conn.execute("SELECT MIN(f.date) d FROM flows f JOIN accounts a ON a.id=f.account WHERE a.track_perf=1 AND f.date<=?", (today(),)).fetchone()["d"]
    if not first:
        return
    start = (D(first) - dt.timedelta(days=10)).isoformat()
    have = {r["date"]: r["price"] for r in conn.execute("SELECT * FROM benchmark").fetchall()}
    m = conn.execute("SELECT value FROM meta WHERE key='benchmark_from'").fetchone()
    full = not have or not m or start < m["value"]
    get = (lambda a, b: mock_history(a, b)) if MOCK else (lambda a, b: ft_history(BENCH["xid"], a, b))
    try:
        rows = get(start if full else (D(max(have)) - dt.timedelta(days=10)).isoformat(), today())
        # la veille d'une clôture peut être corrigée ; un écart sur les jours précédents révèle une division des parts : tout est repris
        if not full and any(d in have and d < max(have) and abs(p / have[d] - 1) > 0.02 for d, p in rows):
            full, rows = True, get(min(start, m["value"]), today())
        if not rows:
            raise RuntimeError("historique vide")
    except Exception as e:
        log("Indice %s : échec (%s) ; la comparaison garde le dernier historique connu" % (BENCH["name"], str(e)[:100]), "warn")
        return
    if full:
        conn.execute("DELETE FROM benchmark")
        conn.execute("INSERT OR REPLACE INTO meta VALUES('benchmark_from',?)", (start,))
    conn.executemany("INSERT OR REPLACE INTO benchmark VALUES(?,?)", rows)
    conn.commit()
    log("Indice %s : %s au %s" % (BENCH["name"], fmt_eur(rows[-1][1]), rows[-1][0]), "ok")


# Livret A et LDDS : même taux, net d'impôts. (date d'effet, % par an) ; à compléter à chaque révision, avec LIVRET_UNTIL.
LIVRET_RATES = [("1998-06-16", 3.0), ("1999-08-01", 2.25), ("2000-07-01", 3.0), ("2003-08-01", 2.25), ("2005-08-01", 2.0), ("2006-02-01", 2.25),
                ("2006-08-01", 2.75), ("2007-08-01", 3.0), ("2008-02-01", 3.5), ("2008-08-01", 4.0), ("2009-02-01", 2.5), ("2009-05-01", 1.75),
                ("2009-08-01", 1.25), ("2010-08-01", 1.75), ("2011-02-01", 2.0), ("2011-08-01", 2.25), ("2013-02-01", 1.75), ("2013-08-01", 1.25),
                ("2014-08-01", 1.0), ("2015-08-01", 0.75), ("2020-02-01", 0.5), ("2022-02-01", 1.0), ("2022-08-01", 2.0), ("2023-02-01", 3.0),
                ("2025-02-01", 2.4), ("2025-08-01", 1.7), ("2026-02-01", 1.5), ("2026-08-01", 1.7)]
LIVRET_UNTIL = "2027-01-31"  # dernier jour couvert par le dernier taux ; ensuite, il est prolongé et l'interface le dit


def livret_growth(start, end):
    """Ce que devient 1 € laissé sur un Livret A entre deux dates : intérêts au jour le jour (la règle des quinzaines est
    ignorée), capitalisés chaque 31 décembre. Avant le premier taux connu, celui-ci est prolongé."""
    def simple(a, b):  # intérêts simples de a à b
        cuts = [D(d) for d, r in LIVRET_RATES[1:]] + [dt.date.max]
        lo, out = a, 0.0
        for (d, r), hi in zip(LIVRET_RATES, cuts):
            if hi > lo:
                out += r / 100 * max(0, (min(hi, b) - lo).days) / 365
                lo = min(hi, b)
        return out
    x = 1.0
    for y in range(start.year, end.year):
        turn = dt.date(y, 12, 31)
        x *= 1 + simple(start, turn)
        start = turn
    return x * (1 + simple(start, end))


def compare_periods(conn, accounts, points, years):
    """Gains des comptes suivis, face au même argent placé aux mêmes dates sur un Livret A ou sur l'ETF de référence.
    Une période par année dont le gain est connu, plus 'all', depuis l'ouverture des comptes. Une année part de la valeur des
    comptes au 31 décembre précédent. L'ETF vaut None s'il manque un cours. Un compte clôturé s'arrête à sa clôture."""
    rows = conn.execute("SELECT date, price FROM benchmark ORDER BY date").fetchall()
    dates, prices = [r["date"] for r in rows], [r["price"] for r in rows]
    t = D(today())
    accs = {a["id"]: a for a in accounts if a["track_perf"] and a["gain"] is not None and a["kind"] not in CASH_KINDS and a["flows"]}
    memo = {}

    def price(d):
        if not dates or d >= t:
            return prices[-1] if dates else None
        i = bisect.bisect_right(dates, d.isoformat()) - 1
        return prices[i] if i >= 0 and (d - D(dates[i])).days <= 10 else None

    def growth(k, d, day):
        if k == "index":
            a, b = price(d), price(day)
            return b / a if a and b else None
        if (d, day) not in memo:
            memo[d, day] = livret_growth(d, day)
        return memo[d, day]

    # mouvements d'un compte : (date, montant, versement ou revenu sorti)
    moves = {i: [(D(f["date"]), f["amount"], True) for f in a["flows"]] + [(D(r["date"]), -r["amount"], False) for r in a["incomes"] if r["dest"] == "out"]
             for i, a in accs.items()}

    def scenario(k, i, start, v0, day):
        """(valeur, gain) du compte i dans le scénario k, parti de v0 le jour start (None : de zéro)."""
        day = min(day, D(accs[i]["closed"])) if accs[i]["closed"] else day
        mv = ([(start, v0, True)] if start and v0 else []) + [m for m in moves[i] if (not start or m[0] > start) and m[0] <= day]
        g = [growth(k, d, day) for d, e, own in mv]
        if any(x is None for x in g):
            return None
        val = sum(e * x for (d, e, own), x in zip(mv, g))
        return val, val - sum(e for d, e, own in mv)

    def total(k, ids, start, v0, day):
        xs = [scenario(k, i, start, v0.get(i), day) for i in ids]
        return None if any(x is None for x in xs) else (sum(x[0] for x in xs), sum(x[1] for x in xs))

    def curve(ids, start, v0, end, last):
        """[date, gain, gain livret, gain ETF, estimé] : seulement les jours où la valeur de tous les comptes est connue."""
        def cash(day):
            return sum(e for i in ids for d, e, own in moves[i] if own and d <= day)
        out = [[start.isoformat(), 0.0, 0.0, 0.0, False]] if start else []
        base = sum(v0.values()) - sum(e for i in ids for d, e, own in moves[i] if d <= start) if start else 0.0
        use = [p for p in points if (not start or D(p["date"]) > start) and D(p["date"]) < end and abs(cash(D(p["date"])) - p["invested"]) < 1]
        step = max(1, math.ceil(len(use) / 120))
        for p in use[::step]:
            day = D(p["date"])
            a, b = total("livret", ids, start, v0, day), total("index", ids, start, v0, day)
            out.append([p["date"], round(p["value"] + p["paid"] - p["invested"] - base, 2), round(a[1], 2), round(b[1], 2) if b else None, bool(p["est"])])
        out.append([end.isoformat()] + last + [False])
        if any(r[3] is None for r in out):
            out = [r[:3] + [None, r[4]] for r in out]
        return out if len(out) > 1 else []

    def period(year, start, end, mine):
        """mine : {compte: (valeur de départ, gain)}"""
        ids, v0 = list(mine), {i: v for i, (v, g) in mine.items()}
        gain = sum(g for v, g in mine.values())
        flows = [(d, -e) for i in ids for d, e, own in moves[i]]
        net = sum(e for i in ids for d, e, own in moves[i] if own)
        old = net > 0 and sum(e for i in ids for d, e, own in moves[i] if own and (t - d).days >= 365) / net >= 0.5
        base = None
        if start:
            base = sum(v0.values()) + sum(e * (end - d).days / (end - start).days for i in ids for d, e, own in moves[i] if own and start < d <= end)

        def side(k):
            x = total(k, ids, start, v0, end)
            if x is None:
                return None
            return dict(gain=x[1], diff=gain - x[1], rate=(x[1] / base if base > 1 else None) if start else xirr(flows + [(t, x[0])]) if old else None)
        livret, index = side("livret"), side("index")
        one = lambda k, i: (scenario(k, i, start, v0.get(i), end) or (None, None))[1]
        rate = (gain / base if base > 1 else None) if start else xirr(flows + [(t, sum(accs[i]["value"] for i in ids))]) if old else None
        return dict(year=year, gain=gain, rate=rate, livret=livret, index=index,
                    base=sum(v0.values()) + max(0.0, sum(e for i in ids for d, e, own in moves[i] if own and (not start or start < d <= end))),
                    rows=sorted((dict(id=i, name=accs[i]["name"], closed=bool(accs[i]["closed"]), gain=mine[i][1], livret=one("livret", i), index=one("index", i)) for i in ids),
                                key=lambda r: -accs[r["id"]]["value"]),
                    curve=curve(ids, start, v0, end, [round(gain, 2), round(livret["gain"], 2), round(index["gain"], 2) if index else None]))

    out = []
    if accs:
        out.append(period(None, None, t, {i: (0.0, a["gain"]) for i, a in accs.items()}))
        for y in years:
            mine = {r["id"]: (r["start"], r["gain"]) for r in y["accounts"] if r["tracked"] and r["id"] in accs}
            if y["gain"] is not None and mine:
                p = period(y["year"], dt.date(y["year"] - 1, 12, 31), min(dt.date(y["year"], 12, 31), t), mine)
                out.append(dict(p, est=y["est"], partial=y["partial"]))
    return out


def class_mix(a, returns):
    """Répartition d'un compte par classe : [(part, rendement annuel)], None pour les actions, qui suivent l'indice."""
    by = {}
    for p in a["positions"]:
        by[p["cls"]] = by.get(p["cls"], 0.0) + max(0.0, p["value"])
    if a["cash"] and a["cash"] > 0:
        by["Espèces"] = by.get("Espèces", 0.0) + a["cash"]
    tot = sum(by.values())
    return [(v / tot, None if c == "Actions" else fnum(returns.get(c)) / 100) for c, v in by.items() if v > 0] if tot > 0 else []


def compare_benchmark(conn, accounts, history, returns):
    """Valeur qu'auraient les mêmes versements et retraits, aux mêmes dates, placés sur l'indice ; par compte suivi et au total.
    Un compte clôturé compte dans le total, sans ligne à lui.
    'mix' : même calcul avec la répartition actuelle de chaque compte, la part d'actions sur l'indice et les autres classes à
    leur rendement supposé (réglages de projection). C'est l'écart à regarder : l'indice seul est composé à 100 % d'actions."""
    rows = conn.execute("SELECT date, price FROM benchmark ORDER BY date").fetchall()
    dates, prices = [r["date"] for r in rows], [r["price"] for r in rows]
    t = D(today())
    out = dict(name=BENCH["name"], etf=BENCH["etf"], date=dates[-1] if dates else None, missing=[])

    def at(d):  # dernière clôture connue à cette date, si elle est récente
        i = bisect.bisect_right(dates, d) - 1
        return prices[i] if i >= 0 and (D(d) - D(dates[i])).days <= 10 else None

    used = []  # (compte, mouvements)
    for a in accounts:
        if a["gain"] is None or not a["track_perf"] or not a["flows"]:
            continue
        # (date, montant, cours, versement ou revenu) : un revenu versé hors du compte est aussi retiré de l'indice
        moves = [(f["date"][:10], f["amount"], True) for f in a["flows"]] + [(r["date"], -r["amount"], False) for r in a["incomes"] if r["dest"] == "out"]
        buys = [(D(d), e, at(d), own) for d, e, own in moves]
        if any(p is None for d, e, p, own in buys):
            out["missing"].append(a["name"])
        else:
            used.append((a, buys))
    opened = [(a, buys) for a, buys in used if not a.get("closed")]
    flows = [f for a, buys in used for f in buys]
    net = sum(e for d, e, p, own in flows if own)
    # même règle que la performance globale : la moitié du capital placée depuis plus d'un an
    old = net > 0 and sum(e for d, e, p, own in flows if own and (t - d).days >= 365) / net >= 0.5
    pts = []  # courbe : seulement les jours où la photo compte les mêmes versements
    if opened and not out["missing"]:
        for h in history:
            d = D(h["date"])
            if at(h["date"]) and h["tracked_value"] and abs(sum(f[1] for f in flows if f[3] and f[0] <= d) - (h["tracked_invested"] or 0)) < 1:
                pts.append(h)
        step = max(1, math.ceil(len(pts) / 150))
        pts = [x for i, x in enumerate(pts) if i % step == 0 or i == len(pts) - 1]

    def worth(buys, mix, day, price):
        return sum(e * sum(s * (price / p if r is None else (1 + r) ** ((day - d).days / 365.25)) for s, r in mix) for d, e, p, own in buys if d <= day)

    def versus(mixes):
        res, vals = [], [worth(buys, m, t, prices[-1]) for (a, buys), m in zip(used, mixes)]
        for (a, buys), idx in zip(used, vals):
            if not a.get("closed"):
                res.append(dict(id=a["id"], name=a["name"], kind=a["kind"], invested=a["invested"], value=a["value"], index_value=idx, diff=a["value"] - idx,
                                irr=a["irr"], index_irr=xirr([(d, -e) for d, e, p, own in buys] + [(t, idx)]) if a["irr"] is not None else None))
        if not res:
            return dict(rows=[], total=None, curve=[])
        val, idx, cash = sum(a["value"] for a, buys in used), sum(vals), [(d, -e) for d, e, p, own in flows]
        return dict(rows=res, total=dict(invested=net, value=val, index_value=idx, diff=val - idx, irr=xirr(cash + [(t, val)]) if old else None,
                                         index_irr=xirr(cash + [(t, idx)]) if old else None),
                    curve=[[h["date"], round(h["tracked_value"], 2),
                            round(sum(worth(buys, m, D(h["date"]), at(h["date"])) for (a, buys), m in zip(used, mixes)), 2)] for h in pts])

    pure = [(1.0, None)]
    out.update(versus([pure] * len(used)))
    tot = sum(a["value"] for a, buys in opened)
    mine = {a["id"]: class_mix(a, returns) or pure for a, buys in opened}
    whole = [(s * a["value"] / tot, r) for a, buys in opened for s, r in mine[a["id"]]] if tot > 0 else pure  # comptes clôturés, vides : celle de l'ensemble
    out["mix"] = dict(versus([mine.get(a["id"], whole) for a, buys in used]), share=sum(s for s, r in whole if r is None))
    return out


# ---------------------------------------------------------------- frais annuels
FEE_FREE = ("Fonds euros", "Livrets", "Espèces", "Compte à terme", "Tontine", "Produits structurés", "Indice", "Taux")  # pas de frais de support à saisir


def fees(accounts, returns, years, monthly):
    """Frais annuels des supports (déjà déduits de leurs cours) et des contrats, et leur effet au bout de l'horizon.
    Les frais du contrat ne s'appliquent pas au fonds euros, dont le rendement est annoncé net de frais, ni aux liquidités."""
    assets, accs, base, growth = {}, [], 0.0, 0.0
    for a in accounts:
        k = a["fee"] or 0.0
        inv = sum(p["value"] for p in a["positions"])
        units = sum(p["value"] for p in a["positions"] if p["cls"] != "Fonds euros")
        base += inv
        if inv > 0:
            accs.append(dict(id=a["id"], name=a["name"], kind=a["kind"], fee=a["fee"], base=units, cost=units * k / 100,
                             missing=a["fee"] is None and a["kind"] in ("AV", "PER") and units > 0))
        for p in a["positions"]:
            growth += p["value"] * fnum(returns.get(p["cls"])) / 100
            free = p["cls"] in FEE_FREE or p["single"]
            fee = p["fee"] if p["fee"] is not None else p["fee_auto"]
            if free and p["fee"] is None:
                continue
            x = assets.setdefault(p["asset"], dict(id=p["asset"], name=p["name"], cls=p["cls"], value=0.0, fee=fee, fee_auto=p["fee_auto"],
                                                   manual=p["fee"] is not None, missing=fee is None, cost=0.0))
            x["value"] += p["value"]
            x["cost"] += p["value"] * (fee or 0.0) / 100
    support, contract = sum(x["cost"] for x in assets.values()), sum(x["cost"] for x in accs)
    rate = (support + contract) / base if base else 0.0

    def end(g):  # valeur finale : placements actuels et versements mensuels, au rendement annuel g
        m = (1 + g) ** (1 / 12.0) - 1
        n = years * 12
        return base * (1 + g) ** years + monthly * (n if abs(m) < 1e-12 else ((1 + m) ** n - 1) / m)
    g = max(-0.99, growth / base) if base else 0.0
    return dict(yearly=support + contract, support=support, contract=contract, base=base, rate=rate, years=years,
                impact=end(g) - end((1 + g) * (1 - min(rate, 0.99)) - 1), accounts=accs, assets=sorted(assets.values(), key=lambda x: -x["cost"]),
                missing=[x["name"] for x in assets.values() if x["missing"]] + ["contrat " + x["name"] for x in accs if x["missing"]])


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


def withdraw(conn, acct, amount, mode):
    """Retire amount (positif) : des supports au prorata puis des liquidités, des seules liquidités, ou d'un actif précis.
    Refuse un montant supérieur à ce qui s'y trouve : le retrait serait noté en entier et fausserait la plus-value."""
    cash = conn.execute("SELECT cash FROM accounts WHERE id=?", (acct,)).fetchone()["cash"] or 0.0
    held = {r["asset"]: r["qty"] * (latest_price(conn, r["asset"]) or (0,))[0]
            for r in conn.execute("SELECT asset, qty FROM positions WHERE account=? AND qty>0", (acct,)).fetchall()}
    hint = ""
    if mode == "cash":
        parts, where = [], "dans les liquidités du compte"
    elif mode.startswith("asset:"):
        parts, cash, where = [(mode[6:], held.get(mode[6:], 0.0))], 0.0, "sur cet actif dans ce compte"
    else:
        parts, where = [(k, held[k]) for k in eligible_weights(conn, acct)], "sur ce compte"
        if sum(held.values()) - sum(v for k, v in parts) >= 0.005:
            hint = " sans toucher aux produits structurés, à la tontine ou au compte à terme, à choisir comme actif précis"
    have = sum(v for k, v in parts)
    if amount > have + cash + 0.005:
        raise FieldError("amount", None, "retrait trop grand : il n'y a que %s à retirer %s%s. Si sa valeur a changé, saisis d'abord un relevé"
                         % (fmt_eur(have + cash), where, hint))
    sold = min(amount, have)
    for k, v in parts:
        if v > 0:
            # tout retiré : un peu plus que la valeur (apply_buy s'arrête à zéro), sinon un arrondi laisse une part infime
            apply_buy(conn, acct, k, -(v + 1 if sold > have - 0.005 else sold * v / have))
    if amount > sold:
        apply_buy(conn, acct, None, sold - amount)


# Un versement échu est d'abord investi au dernier cours connu, peut-être ancien. Ces achats restent provisoires (meta 'achats')
# jusqu'à l'actualisation, qui les refait à la clôture du jour du versement (settle_buys).
# {compte: {"buys": [achat, dans l'ordre], "state": parts et liquidités laissées par ces achats}}
BUY_TRIES = 3  # actualisations sans aucun historique de cours avant de garder l'achat tel quel


def buys_state(conn, acct, buys):
    """Parts des actifs achetés et, si l'un s'achète en parts entières, liquidités du compte."""
    qty = {r["asset"]: r["qty"] for r in conn.execute("SELECT asset, qty FROM positions WHERE account=?", (acct,))}
    out = {b["asset"]: qty.get(b["asset"], 0.0) for b in buys}
    if any(b["whole"] for b in buys):
        out[""] = conn.execute("SELECT cash FROM accounts WHERE id=?", (acct,)).fetchone()["cash"]
    return out


def pending_buys(conn):
    """Achats encore provisoires. Un compte dont les parts ont changé depuis (relevé, retrait, division d'actions…) en sort :
    la saisie de l'utilisateur prime. De même pour un achat déjà couvert par un relevé."""
    m = conn.execute("SELECT value FROM meta WHERE key='achats'").fetchone()
    out = {}
    for acct, p in (json.loads(m["value"]) if m else {}).items():
        if not conn.execute("SELECT 1 FROM accounts WHERE id=? AND closed IS NULL", (acct,)).fetchone():
            continue
        now = buys_state(conn, acct, p["buys"])
        if any(abs(now.get(k, 0.0) - v) > 1e-6 for k, v in p["state"].items()):
            continue
        seen = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta WHERE key LIKE 'releve:%'")}
        buys = [b for b in p["buys"] if seen.get("releve:%s:%s" % (acct, b["asset"]), "") < b["date"]]
        if buys:
            out[acct] = buys
    return out


def save_buys(conn, pending):
    data = {k: dict(buys=b, state=buys_state(conn, k, b)) for k, b in pending.items() if b}
    if data:
        conn.execute("INSERT OR REPLACE INTO meta VALUES('achats',?)", (json.dumps(data),))
    else:
        conn.execute("DELETE FROM meta WHERE key='achats'")


def recurring_buy(conn, acct, asset, euro, day):
    """Achat d'un versement récurrent. Retourne de quoi le refaire au cours du jour du versement, ou None s'il est définitif."""
    a = conn.execute("SELECT * FROM assets WHERE id=?", (asset,)).fetchone() if asset else None
    lp = latest_price(conn, asset) if a else None
    held = lambda: (conn.execute("SELECT qty FROM positions WHERE account=? AND asset=?", (acct, asset)).fetchone() or (0.0,))[0]
    cash, before = conn.execute("SELECT cash FROM accounts WHERE id=?", (acct,)).fetchone()["cash"] or 0.0, held() if a else 0.0
    apply_buy(conn, acct, asset, euro)
    if not lp or lp[0] <= 0 or euro <= 0 or lp[1] == day or a["source"] != "auto" or not a["isin"]:
        return None
    return dict(asset=asset, date=day, whole=bool(a["whole_units"]), money=cash + euro if a["whole_units"] else euro,
                price=lp[0], qty=held() - before, tries=0)


def settle_buys(conn, log=_nolog):
    """Refait les achats provisoires à la clôture du jour du versement (la dernière connue si la bourse était fermée).
    Aucune écriture n'est en cours pendant les requêtes réseau. Sans cours passés, l'achat garde son cours."""
    since = {}
    for buys in pending_buys(conn).values():
        for b in buys:
            since[b["asset"]] = min(b["date"], since.get(b["asset"], b["date"]))
    exact = {(r["asset"], r["date"]): r["price"] for r in conn.execute("SELECT asset, date, price FROM prices WHERE price>0")}
    closes = {}
    for asset, first in since.items():
        if all((asset, b["date"]) in exact for buys in pending_buys(conn).values() for b in buys if b["asset"] == asset):
            continue  # cours du jour déjà enregistré : rien à demander
        a, lp = conn.execute("SELECT * FROM assets WHERE id=?", (asset,)).fetchone(), latest_price(conn, asset)
        if a and lp:
            closes[asset] = past_closes(dict(a, price=lp[0]), (D(first) - dt.timedelta(days=10)).isoformat())
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        pending, redone = pending_buys(conn), {}  # relu : une opération a pu passer pendant les requêtes
        for acct, buys in pending.items():
            name, shift, left = conn.execute("SELECT name FROM accounts WHERE id=?", (acct,)).fetchone()["name"], 0.0, []
            for b in buys:
                rows, price = closes.get(b["asset"]) or [], exact.get((b["asset"], b["date"]))
                if not price and rows and rows[0][0] <= b["date"] <= rows[-1][0]:
                    price = step_at(rows, b["date"])
                if price and not 1 / JUMP <= price / b["price"] <= JUMP:
                    price, b["tries"] = None, BUY_TRIES  # erreur d'unité ou division d'actions : ne rien toucher
                elif not price and not rows:
                    b["tries"] += 1
                new = price or b["price"]
                if b["whole"]:  # parts entières : le reste passe à l'achat suivant, par les liquidités
                    b["money"] += shift
                    qty = float(max(0, math.floor(b["money"] / new + 1e-9))) if price or shift else b["qty"]
                    shift += b["qty"] * b["price"] - qty * new
                else:
                    qty = b["money"] / new
                if price or qty != b["qty"]:
                    p = conn.execute("SELECT qty, avg_cost FROM positions WHERE account=? AND asset=?", (acct, b["asset"])).fetchone()
                    q0, c0 = (p["qty"], p["avg_cost"]) if p else (0.0, new)
                    q = max(0.0, q0 + qty - b["qty"])
                    cost = c0 if c0 is None or q <= 1e-9 else max(0.0, c0 * q0 - b["qty"] * b["price"] + qty * new) / q
                    if p or q:
                        conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (acct, b["asset"], q, cost))
                if price and abs(price / b["price"] - 1) > 1e-6:
                    redone.setdefault(name, []).append(b["date"])
                b.update(price=new, qty=qty)
                # clôture pas encore publiée (versement du jour, valeur liquidative tardive) : on réessaiera
                if not price and b["tries"] < BUY_TRIES and (not rows or (D(today()) - D(b["date"])).days <= STALE_DAYS):
                    left.append(b)
            if shift:
                conn.execute("UPDATE accounts SET cash=MAX(0,ROUND(cash+?,6)) WHERE id=?", (shift, acct))
            pending[acct] = left
        save_buys(conn, pending)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    for name, days in redone.items():  # une ligne par compte : un versement peut acheter des dizaines de supports
        due = [fr_date(d) for d in sorted(set(days))]
        log("%s : %d achat%s au cours du jour du versement (%s)" % (
            name, len(days), "s refaits" if len(days) > 1 else " refait", ", ".join(due) if len(due) < 4 else "du %s au %s" % (due[0], due[-1])), "ok")
    return sum(map(len, redone.values()))


def process_recurring(conn, upto=None, log=_nolog):
    upto = D(upto or today())
    n = 0
    pending = pending_buys(conn)
    for r in conn.execute("SELECT * FROM recurring WHERE active=1").fetchall():
        acct = conn.execute("SELECT * FROM accounts WHERE id=?", (r["account"],)).fetchone()
        due = D(r["next_due"])
        while due <= upto and (not r["end"] or due <= D(r["end"])):
            conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (r["account"], due.isoformat(), r["amount"], "versement mensuel (auto)"))
            if acct["status"] == "ok":
                for asset, e in split(conn, r["account"], r["amount"], r["alloc"]):
                    b = recurring_buy(conn, r["account"], asset, e, due.isoformat())
                    if b:
                        pending.setdefault(r["account"], []).append(b)
            log("%s : %s au %s%s" % (acct["name"], fmt_eur(r["amount"]), due.isoformat(),
                                     "" if acct["status"] == "ok" else " (compte à compléter : versé, pas d'achat)"), "ok")
            due = add_month(due, r["day"])
            n += 1
        conn.execute("UPDATE recurring SET next_due=? WHERE id=?", (due.isoformat(), r["id"]))
    save_buys(conn, pending)
    conn.commit()
    return n


# ---------------------------------------------------------------- calculs
INCOME_KINDS = {"dividend": "Dividendes", "interest": "Intérêts", "scpi": "Revenus de SCPI", "coupon": "Coupons", "other": "Autres revenus"}
# cash : ajouté aux liquidités du compte ; out : versé hors du compte ; in : déjà compris dans la valeur du compte
INCOME_DESTS = ("cash", "out", "in")


def add_income(conn, d):
    """Enregistre un revenu perçu (montant reçu) et, s'il reste sur le compte, l'ajoute aux liquidités."""
    a = conn.execute("SELECT id FROM accounts WHERE id=?", (d.get("account"),)).fetchone()
    if not a:
        raise ValueError("compte inconnu")
    amount = _pos(d, "amount", "montant", True)
    date = _date(d, "date", "date") or today()
    kind, dest, asset = d.get("kind") or "other", d.get("dest") or "cash", d.get("asset") or None
    if date > today():
        raise FieldError("date", None, "la date du revenu est dans le futur")
    if kind not in INCOME_KINDS or dest not in INCOME_DESTS:
        raise ValueError("type ou destination du revenu inconnu")
    if asset and not conn.execute("SELECT 1 FROM assets WHERE id=?", (asset,)).fetchone():
        raise ValueError("actif inconnu")
    conn.execute("INSERT INTO incomes(account,date,amount,kind,dest,asset) VALUES(?,?,?,?,?,?)", (a["id"], date, amount, kind, dest, asset))
    if dest == "cash":
        conn.execute("UPDATE accounts SET cash=COALESCE(cash,0)+? WHERE id=?", (amount, a["id"]))


def edit_income(conn, d):
    """Corrige un revenu dans l'historique. Comme pour une suppression, les liquidités du compte ne changent pas : un revenu
    ajouté aux liquidités y reste donc, et ne peut pas devenir « hors du compte » (il serait compté deux fois), ni l'inverse."""
    r = conn.execute("SELECT i.*, a.closed FROM incomes i JOIN accounts a ON a.id=i.account WHERE i.id=?", (d.get("id"),)).fetchone()
    if not r:
        raise ValueError("revenu introuvable : recharge la page")
    amount, date = _pos(d, "amount", "montant", True), _date(d, "date", "date", True)
    kind, dest, asset = d.get("kind") or r["kind"], d.get("dest") or r["dest"], d["asset"] or None if "asset" in d else r["asset"]
    if date > today():
        raise FieldError("date", None, "la date du revenu est dans le futur")
    if r["closed"] and date > r["closed"]:
        raise FieldError("date", None, "le compte est clôturé depuis le %s : la date doit être antérieure" % fr_date(r["closed"]))
    if kind not in INCOME_KINDS or dest not in INCOME_DESTS:
        raise ValueError("type ou destination du revenu inconnu")
    if dest != r["dest"] and "cash" in (dest, r["dest"]):
        raise ValueError("ce changement toucherait aux liquidités du compte : supprime le revenu et ressaisis-le")
    if asset and not conn.execute("SELECT 1 FROM assets WHERE id=?", (asset,)).fetchone():
        raise ValueError("actif inconnu")
    conn.execute("UPDATE incomes SET date=?, amount=?, kind=?, dest=?, asset=? WHERE id=?", (date, amount, kind, dest, asset, r["id"]))


def edit_flow(conn, d):
    """Corrige un versement (montant positif) ou un retrait (négatif) dans l'historique ; le contenu du compte ne change pas."""
    f = conn.execute("SELECT f.*, a.closed FROM flows f JOIN accounts a ON a.id=f.account WHERE f.id=?", (d.get("id"),)).fetchone()
    if not f:
        raise ValueError("versement introuvable : recharge la page")
    amount, date = _num(d, "amount"), _date(d, "date", "date", True)
    if not amount:
        raise FieldError("amount", "montant", "la valeur ne peut pas être nulle")
    if date > today():
        raise FieldError("date", None, "la date du mouvement est dans le futur")
    if f["closed"] and date > f["closed"]:
        raise FieldError("date", None, "le compte est clôturé depuis le %s : la date doit être antérieure" % fr_date(f["closed"]))
    label = str(d.get("label", f["label"]) or "").strip()
    if label in ("", "versement", "retrait"):  # libellé par défaut : il suit le sens
        label = "versement" if amount > 0 else "retrait"
    conn.execute("UPDATE flows SET date=?, amount=?, label=? WHERE id=?", (date, amount, label, f["id"]))


def close_account(conn, d):
    """Clôture : le montant retiré est noté comme un retrait, le compte est vidé et ses versements récurrents mis en pause.
    L'écart entre ce montant et la valeur connue devient un gain ou une perte. L'historique est conservé."""
    acct = d.get("account")
    a = conn.execute("SELECT * FROM accounts WHERE id=?", (acct,)).fetchone()
    if not a:
        raise ValueError("compte inconnu")
    date, amount = _date(d, "date", "date de clôture", True), _num(d, "amount")
    if amount < 0:
        raise FieldError("amount", "montant retiré", "la valeur ne peut pas être négative")
    if date > today():
        raise FieldError("date", None, "la date de clôture est dans le futur")
    if a["opened"] and date < a["opened"][:10]:
        raise FieldError("date", None, "la date de clôture précède l'ouverture du compte (%s)" % fr_date(a["opened"][:10]))
    last = conn.execute("SELECT MAX(d) d FROM (SELECT date d FROM flows WHERE account=? UNION ALL SELECT date FROM incomes WHERE account=?)", (acct, acct)).fetchone()["d"]
    if last and last[:10] > date:
        raise ValueError("un mouvement est daté du %s, après la clôture : corrige-le ou supprime-le d'abord" % fr_date(last[:10]))
    if amount:
        conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (acct, date, -amount, "clôture du compte"))
    conn.execute("DELETE FROM positions WHERE account=?", (acct,))
    conn.execute("UPDATE recurring SET active=0 WHERE account=?", (acct,))
    conn.execute("UPDATE accounts SET cash=0, closed=? WHERE id=?", (date, acct))


def reopen_account(conn, acct):
    """Rouvre un compte, vide : le retrait de clôture reste dans l'historique et les versements récurrents en pause."""
    a = conn.execute("SELECT closed FROM accounts WHERE id=?", (acct,)).fetchone()
    if not a or not a["closed"]:
        raise ValueError("ce compte n'est pas clôturé")
    # la courbe garde le compte à zéro depuis sa clôture
    conn.execute("DELETE FROM account_history WHERE account=? AND date>=?", (acct, a["closed"]))
    if conn.execute("SELECT 1 FROM account_history WHERE account=?", (acct,)).fetchone():
        conn.execute("INSERT INTO account_history VALUES(?,?,0,0,NULL)", (a["closed"], acct))
    conn.execute("UPDATE accounts SET closed=NULL WHERE id=?", (acct,))


def income_summary(accounts):
    """Revenus perçus : par année et par type, sur douze mois glissants, et par compte."""
    t = D(today())
    since = add_months(t, -12).isoformat()
    years, rows, last12 = {}, [], 0.0
    for a in accounts:
        if not a["incomes"]:
            continue
        for r in a["incomes"]:
            y = years.setdefault(r["date"][:4], dict(year=int(r["date"][:4]), total=0.0, kinds={}))
            y["total"] += r["amount"]
            y["kinds"][r["kind"]] = y["kinds"].get(r["kind"], 0) + r["amount"]
        recent = sum(r["amount"] for r in a["incomes"] if r["date"] > since)
        last12 += recent
        first = min([r["date"] for r in a["incomes"] + a["flows"]] + ([a["opened"]] if a["opened"] else []))
        # rendement : seulement si le compte a plus d'un an, sinon douze mois de revenus ne sont pas encore connus
        rows.append(dict(id=a["id"], name=a["name"], total=sum(r["amount"] for r in a["incomes"]), last12=recent, value=a["value"],
                         rate=recent / a["value"] if a["value"] > 0 and first[:10] <= since else None))
    return dict(labels=INCOME_KINDS, last12=last12, total=sum(r["total"] for r in rows), paid_out=sum(a["paid_out"] for a in accounts),
                years=sorted(years.values(), key=lambda y: -y["year"]), accounts=sorted(rows, key=lambda r: -r["last12"]))


def build(conn):
    t = today()
    # closed : comptes clôturés, vides ; hors des listes et repères, mais leurs mouvements comptent dans la performance globale
    accounts, closed, by_cls, by_kind, by_avail = [], [], {}, {}, {}
    glob_flows, glob_out, tv, ti = [], [], 0.0, 0.0
    total = 0.0
    for a in conn.execute("SELECT * FROM accounts ORDER BY CASE kind WHEN 'PEA' THEN 1 WHEN 'AV' THEN 2 WHEN 'PER' THEN 3 WHEN 'SCPI' THEN 4 ELSE 5 END, name").fetchall():
        pos = []
        val = a["cash"] or 0.0
        if a["cash"]:
            cc = cash_class(a["kind"])
            by_cls[cc] = by_cls.get(cc, 0) + a["cash"]
        for p in conn.execute("SELECT p.*, s.name, s.isin, s.cls, s.source, s.last_status, s.maturity, s.terms, s.ticker, s.fee, s.fee_auto, s.id AS aid FROM positions p JOIN assets s ON s.id=p.asset WHERE p.account=? AND p.qty>0 ORDER BY p.qty*0", (a["id"],)).fetchall():
            lp = latest_price(conn, p["asset"]) or (0, None, None)
            v = p["qty"] * lp[0]
            val += v
            by_cls[p["cls"]] = by_cls.get(p["cls"], 0) + v
            age = (D(t) - D(lp[1])).days if lp[1] else None
            gain = (lp[0] - p["avg_cost"]) * p["qty"] if p["avg_cost"] else None
            pos.append(dict(asset=p["aid"], name=p["name"], isin=p["isin"], cls=p["cls"], source=p["source"], qty=p["qty"],
                            price=lp[0], price_date=lp[1], price_src=lp[2], value=v, avg_cost=p["avg_cost"], gain=gain, fee=p["fee"], fee_auto=p["fee_auto"],
                            single=bool((p["ticker"] or "").startswith("ft:equities/") or p["cls"] in SINGLE_CLASSES),
                            stale=bool(p["source"] == "auto" and age is not None and age > 7), status=p["last_status"], maturity=p["maturity"],
                            struct=structured_status(conn, p["aid"], p["terms"], p["maturity"]) if p["terms"] else None))
        pos.sort(key=lambda x: -x["value"])
        fl = conn.execute("SELECT date,amount,label,id FROM flows WHERE account=? ORDER BY date", (a["id"],)).fetchall()
        invested = sum(f["amount"] for f in fl)
        tracked = bool(a["track_perf"]) and a["status"] == "ok" and a["kind"] not in NO_TRACK_KINDS
        if not a["track_perf"]:
            invested = val
        incomes = [dict(r) for r in conn.execute("SELECT * FROM incomes WHERE account=? ORDER BY date, id", (a["id"],)).fetchall()]
        # revenus versés hors du compte : un gain, bien qu'ils ne soient plus dans sa valeur
        paid = [(D(r["date"]), r["amount"]) for r in incomes if r["dest"] == "out"] if tracked else []
        paid_out = sum(e for d, e in paid)
        gain = val + paid_out - invested if (tracked or not a["track_perf"]) else None
        irr = None
        if tracked and fl:
            irr = xirr([(D(f["date"]), -f["amount"]) for f in fl] + paid + [(D(a["closed"] or t), val)])  # clôturé : la durée s'arrête là
        if tracked:
            tv += val
            ti += invested
            glob_flows += [(D(f["date"]), -f["amount"]) for f in fl]
            glob_out += paid
        total += val
        if not a["closed"]:
            by_kind[a["kind"]] = by_kind.get(a["kind"], 0) + val
            by_avail[a["avail"]] = by_avail.get(a["avail"], 0) + val
        rec = conn.execute("SELECT * FROM recurring WHERE account=? AND active=1", (a["id"],)).fetchall()
        (closed if a["closed"] else accounts).append(dict(id=a["id"], name=a["name"], kind=a["kind"], closed=a["closed"], avail=a["avail"], opened=a["opened"], status=a["status"],
                             track_perf=a["track_perf"], cash=a["cash"], note=a["note"], value=val, invested=invested, gain=gain,
                             gain_pct=(gain / invested if gain is not None and invested else None), irr=irr, positions=pos,
                             flows=[dict(f) for f in fl], incomes=incomes, paid_out=paid_out, monthly=sum(r["amount"] for r in rec), maturity=a["maturity"],
                             anniv_exit=bool(a["anniv_exit"]), ceiling=a["ceiling"], institution=a["institution"], guarantee=a["guarantee"], holder=a["holder"], joint_share=a["joint_share"], fee=a["fee"], rate=a["rate"], deposits=sum(f["amount"] for f in fl if f["amount"] > 0)))
    old = sum(-a for d, a in glob_flows if (D(t) - d).days >= 365)
    allf = sum(-a for d, a in glob_flows)
    # performance globale annualisée : seulement si la moitié du capital a plus d'un an
    g_irr = xirr(glob_flows + glob_out + [(D(t), tv)]) if glob_flows and allf > 0 and old / allf >= 0.5 else None
    tgain = tv + sum(e for d, e in glob_out) - ti
    hist = [dict(r) for r in conn.execute("SELECT * FROM snapshots ORDER BY date").fetchall()]
    full = with_gaps(conn, hist, accounts + closed)
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM meta").fetchall() if not r["key"].startswith("settings:")}
    monthly = sum(a["monthly"] for a in accounts)
    cfg = settings(conn)
    for a in accounts:
        a["rate_net"] = net_rate(a, cfg["tax"])
    alloc = allocation(by_cls, cfg["targets"])
    bench = benchmarks(accounts, by_cls, cfg["targets"])
    bench["concentration"] = concentration(accounts, by_cls, cfg["targets"])
    bench["ceilings"] = ceilings(accounts, cfg["limits"])
    bench["guarantees"] = guarantees(accounts, cfg["limits"])
    loans = loan_rows(conn)
    ms = milestones(accounts, loans, cfg["tax"])
    tax = tax_estimate(accounts, cfg["tax"])
    for r in tax["rows"]:  # prochain changement de fiscalité du compte
        r["next"] = next((m for m in ms if m["account_id"] == r["id"] and m["kind"] == "fiscal"), None)
    proj = projection(conn, by_cls, cfg["projection"], cfg["targets"], accounts)
    evo, years = evolution(conn, accounts + closed), yearly(conn, accounts + closed)
    compare = dict(compare_benchmark(conn, accounts + closed, full, cfg["projection"]["returns"]),
                   livret_rate=LIVRET_RATES[-1][1], livret_until=LIVRET_UNTIL, periods=compare_periods(conn, accounts + closed, evo["points"], years))
    return dict(today=t, total=total, tracked_value=tv, tracked_invested=ti, tracked_gain=tgain,
                tracked_gain_pct=tgain / ti if ti > 0 else None, irr=g_irr, accounts=accounts, closed=sorted(closed, key=lambda a: a["closed"], reverse=True),
                by_class=by_cls, by_kind=by_kind, by_avail=by_avail, history=full,
                month=month_change(hist, t, total, tv, ti, [(d, -a) for d, a in glob_flows], glob_out),
                monthly=monthly, meta=meta,
                incomplete=[a["name"] for a in accounts if a["status"] != "ok"],
                settings=cfg, rates=rates_review(cfg["tax"], accounts), allocation=alloc, scheduled=scheduled(conn, cfg["targets"]), benchmarks=bench,
                projection=proj, retirement=retirement(conn, by_cls, cfg, accounts, proj, bench["horizon"]), wealth=wealth(conn, total, loans, proj, cfg), compare=compare,
                fees=fees(accounts, cfg["projection"]["returns"], proj["years"], monthly), income=income_summary(accounts + closed), evolution=evo, years=years, tax=tax, milestones=ms)


# ---------------------------------------------------------------- objectifs : réglages
GUARANTEED = ("Livrets", "Espèces", "Fonds euros", "Compte à terme")  # pas de fourchette haute/basse en projection

# Hypothèses par défaut, modifiables dans l'interface. Taux fiscaux : loi de finances et LFSS 2026.
DEFAULTS = {
    # band_abs / band_rel : seuil de rééquilibrage « 5/25 » ; expenses : dépenses mensuelles (épargne de précaution, règle des 4 %) ;
    # cushion_months : mois de dépenses à garder disponibles ; horizon : année où l'argent investi servira (vide : échéance du PER)
    # line_max / unlisted_max : part maximale du patrimoine sur une seule ligne non diversifiée, et sur le non coté
    "targets": {"targets": {}, "contrib": None, "band_abs": 5.0, "band_rel": 25.0, "expenses": 0, "cushion_months": 6, "horizon": None,
                "line_max": 10.0, "unlisted_max": 10.0},
    "projection": {"years": 20, "inflation": 2.0, "spread": 2.0, "extra": 0, "goal": 0, "goal_real": True, "reinvest": "target",
                   "goal_mode": "amount", "swr": 4.0, "property_growth": 1.0,
                   # retraite, montants mensuels nets en euros d'aujourd'hui : année de départ (vide : PER, puis horizon), dépenses
                   # (vide : celles des repères), pension, année où elle commence (vide : au départ), autres revenus dès le départ,
                   # durée à couvrir en années, rendement après le départ
                   "retire_year": None, "retire_spend": None, "pension": 0, "pension_year": None, "retire_income": 0, "retire_years": 30, "retire_return": 3.0,
                   "returns": {"Actions": 5.0, "Obligations": 3.0, "Immobilier": 3.5, "Non coté": 5.0, "Fonds euros": 2.5,
                               "Livrets": 1.7, "Espèces": 0.0, "Produits structurés": 4.0, "Tontine": 3.0, "Compte à terme": 2.0}},
    "tax": {"ps": 18.6, "ps_av": 17.2, "ps_immo": 17.2, "pfu_ir": 12.8, "av_ir_8y": 7.5, "av_ir_8y_high": 12.8,
            "av_premium_cap": 150000, "av_abatt": 4600, "couple": False, "immo_ir": 19.0, "tmi": 30, "per_deducted": True,
            "checked": None},  # date de la dernière vérification du barème par l'utilisateur
    # plafonds de versement, puis garanties par personne et par établissement (g_*), en euros
    "limits": {"livretA": 22950, "ldds": 12000, "lep": 10000, "enfant": 1600, "pea": 150000, "peapme": 225000,
               "g_depots": 100000, "g_livrets": 100000, "g_titres": 70000, "g_fgap": 70000},
}
RATES_DATE = "2026-12-29"  # dernière vérification des valeurs "tax" et "limits" ci-dessus : à changer avec elles


# Valeurs acceptées pour chaque réglage chiffré : (libellé, minimum, maximum, unité). « ans » : nombre entier ;
# « année » : quatre chiffres.
_PCT, _EUR = (0, 100, "%"), (0, 1e12, "€")
_RATE, _YEAR = (-50, 50, "%"), (1900, 2200, "année")
SETTING_RULES = {
    "targets": {"contrib": ("Versement",) + _EUR, "band_abs": ("Écart en points", 0, 100, "points"), "band_rel": ("Écart relatif",) + _PCT,
                "expenses": ("Dépenses par mois",) + _EUR, "cushion_months": ("Mois à garder", 0, 120, "mois"), "horizon": ("Année du besoin",) + _YEAR,
                "line_max": ("Part par ligne",) + _PCT, "unlisted_max": ("Part du non coté",) + _PCT},
    "projection": {"years": ("Horizon", 1, 50, "ans"), "inflation": ("Inflation",) + _RATE, "spread": ("Fourchette", 0, 50, "points"),
                   "extra": ("Versement en plus",) + _EUR, "goal": ("Objectif",) + _EUR, "swr": ("Retrait annuel", 0.1, 100, "%"),
                   "property_growth": ("Évolution des biens",) + _RATE, "retire_year": ("Année de départ",) + _YEAR,
                   "retire_spend": ("Dépenses à la retraite",) + _EUR, "pension": ("Pension",) + _EUR, "pension_year": ("Pension à partir de",) + _YEAR,
                   "retire_income": ("Autres revenus",) + _EUR, "retire_years": ("Durée à couvrir", 1, 60, "ans"),
                   "retire_return": ("Rendement après le départ",) + _RATE},
    "tax": {"ps": ("Prélèvements sociaux",) + _PCT, "ps_av": ("Prélèvements sociaux sur assurance-vie",) + _PCT,
            "ps_immo": ("Prélèvements sociaux sur immobilier",) + _PCT, "pfu_ir": ("Impôt flat tax",) + _PCT,
            "av_ir_8y": ("Impôt assurance-vie après 8 ans",) + _PCT, "av_ir_8y_high": ("Impôt assurance-vie au-delà du seuil",) + _PCT,
            "av_premium_cap": ("Seuil du taux réduit",) + _EUR, "av_abatt": ("Abattement assurance-vie",) + _EUR,
            "immo_ir": ("Impôt plus-value immobilière",) + _PCT, "tmi": ("Tranche marginale",) + _PCT},
    "limits": {k: ("Plafond ou garantie",) + _EUR for k in DEFAULTS["limits"]},
}


class FieldError(ValueError):
    """Saisie refusée. field : clé de l'opération en cause ; item : ligne concernée (actif d'un relevé, palier d'un crédit) ;
    short : la raison sans le nom du champ, pour l'afficher juste dessous."""
    def __init__(self, field, label, why, item=None):
        super().__init__("%s : %s" % (label, why) if label else why)
        self.field, self.short, self.item = field, why, item


def check_number(v, label, lo, hi, unit):
    """Refuse un réglage chiffré illisible ou hors bornes. L'erreur est affichée telle quelle, sous le champ."""
    try:
        x = (money if unit == "€" else num)(v)
    except Ambiguous as e:
        raise FieldError(None, label, str(e))
    except ValueError:
        raise FieldError(None, label, "« %s » n'est pas un nombre, écris par exemple %s" % (str(v).strip()[:40], {"année": "2050", "ans": "20", "€": "1500"}.get(unit, "2,5")))
    if unit == "année" and not (x == int(x) and lo <= x <= hi):
        raise FieldError(None, label, "quatre chiffres, par exemple 2050")
    if x < 0 and lo == 0:
        raise FieldError(None, label, "la valeur ne peut pas être négative")
    if not lo <= x <= hi:
        if unit == "€":
            raise FieldError(None, label, "montant trop élevé")
        raise FieldError(None, label, ("entre %g et %g %s" % (lo, hi, unit)).replace(".", ",").replace("-", "−"))
    if unit == "ans" and x != int(x):
        raise FieldError(None, label, "un nombre entier d'années")


def check_settings(key, value, old):
    """Contrôle les valeurs qui changent (une ancienne valeur invalide ne bloque pas les autres réglages).
    Champ vidé : retour à la valeur par défaut."""
    for k, rule in SETTING_RULES[key].items():
        if k not in value or value[k] == old.get(k):
            continue
        if value[k] is None or not str(value[k]).strip():
            value[k] = DEFAULTS[key][k]
        else:
            check_number(value[k], *rule)
    group, label, bounds = {"targets": ("targets", "Cible %s", _PCT), "projection": ("returns", "Rendement %s", _RATE)}.get(key, (None,) * 3)
    if group and value.get(group) is not None:
        if not isinstance(value[group], dict):
            raise ValueError("réglage inconnu : %s" % group)
        for c, v in list(value[group].items()):
            if v == (old.get(group) or {}).get(c):
                continue
            if v is None or not str(v).strip():
                del value[group][c]
            else:
                check_number(v, label % c, *bounds)


def changed_only(key, value):
    """Réglages différents des valeurs par défaut : les autres suivront le barème d'une prochaine version de Cairn."""
    def same(v, dflt):
        if v is None or v == dflt:
            return True
        return dflt is not None and not isinstance(dflt, bool) and fnum(v, None) == dflt
    return {k: v for k, v in value.items() if k in DEFAULTS[key] and not same(v, DEFAULTS[key][k])}


def rates_review(tax, accounts):
    """Barème à revoir ? 'year' : une année a commencé depuis la dernière vérification (impôts, plafonds, garanties) ;
    'livrets' : une date de révision des livrets réglementés (1er février, 1er août) est passée, si un compte en dépend."""
    since, t = max(RATES_DATE, tax.get("checked") or ""), today()
    due = change = None
    if t[:4] > since[:4]:
        due, change = "year", t[:4] + "-01-01"
    elif any(guess_ceiling(a) in TAX_FREE_CEILINGS for a in accounts):
        change = max((d for d in (t[:4] + "-02-01", t[:4] + "-08-01") if since < d <= t), default=None)
        due = "livrets" if change else None
    return dict(checked=since, due=due, change=change)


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


def scheduled(conn, cfg):
    """Où vont les versements récurrents actifs et non terminés, par classe d'actifs et par mois.

    pct : part du total programmé ; target_pct : part des seules classes ciblées, comparable à la cible."""
    by = {}
    for r in conn.execute("SELECT r.*, a.kind FROM recurring r JOIN accounts a ON a.id=r.account WHERE r.active=1").fetchall():
        if r["end"] and r["next_due"] > r["end"]:
            continue  # terminé
        for asset, e in split(conn, r["account"], r["amount"], r["alloc"]):
            s = conn.execute("SELECT cls FROM assets WHERE id=?", (asset,)).fetchone() if asset else None
            cls = s["cls"] if s else cash_class(r["kind"])
            by[cls] = by.get(cls, 0.0) + e
    tg = {c: fnum(v) for c, v in (cfg.get("targets") or {}).items() if fnum(v) > 0}
    tsum, total = sum(tg.values()), sum(by.values())
    base = sum(v for c, v in by.items() if c in tg)
    rows = [dict(cls=c, amount=by.get(c, 0.0), pct=by.get(c, 0.0) / total if total else 0.0,
                 target=tg[c] / tsum if c in tg else None,
                 target_pct=by.get(c, 0.0) / base if c in tg and base else None)
            for c in sorted(set(by) | set(tg), key=lambda c: (-by.get(c, 0.0), c))]
    return dict(total=total, targeted=base, rows=rows)


def allocation(by_cls, cfg):
    """Écart aux cibles et répartition d'un versement ponctuel (`contrib`, vide : aucun). Les versements
    récurrents n'entrent pas dans ce montant : ils sont déjà fléchés (voir scheduled)."""
    tg = {c: fnum(v) for c, v in (cfg.get("targets") or {}).items() if fnum(v) > 0}
    if not tg:
        return None
    tsum = sum(tg.values())
    w = {c: v / tsum for c, v in tg.items()}
    vals = {c: by_cls.get(c, 0.0) for c in tg}
    base = sum(vals.values())
    amount = max(0.0, fnum(cfg.get("contrib")))
    plan = fill_gaps(vals, w, amount)
    b_abs, b_rel = fnum(cfg.get("band_abs"), 5.0) / 100, fnum(cfg.get("band_rel"), 25.0) / 100
    rows = []
    for c in sorted(set(tg) | {k for k, v in by_cls.items() if v > 0.5}, key=lambda c: (c not in tg, -by_cls.get(c, 0))):
        v = by_cls.get(c, 0.0)
        if c in tg:
            pct = v / base if base else 0.0
            band = band_width(w[c], b_abs, b_rel)
            rows.append(dict(cls=c, value=v, pct=pct, target=w[c], gap=w[c] * base - v, band=band,
                             out=bool(base) and band is not None and abs(pct - w[c]) > band + 1e-9,
                             plan=plan[c], after_pct=(v + plan[c]) / (base + amount) if base + amount else 0.0))
        else:
            rows.append(dict(cls=c, value=v, pct=None, target=None, gap=None, band=None, out=False, plan=None, after_pct=None))
    # versement minimal pour être pile sur la cible sans rien vendre : la classe la plus en avance fixe le total
    needed = max(0.0, max(vals[c] / w[c] for c in w) - base)
    return dict(target_sum=tsum, base=base, amount=amount, needed=needed, rows=rows, band_abs=b_abs, band_rel=b_rel,
                out=[r["cls"] for r in rows if r["out"]],
                drift=sum(abs(r["gap"]) for r in rows if r["gap"] is not None) / 2)


def band_width(target, b_abs, b_rel):
    """Tolérance autour d'une cible, règle « 5/25 » : 5 points, ou 25 % de la cible si c'est moins
    (une cible de 10 % tolère ±2,5 points). Un seuil à 0 est ignoré ; les deux à 0 : pas de seuil."""
    lims = [x for x in (b_abs, b_rel * target) if x > 0]
    return min(lims) if lims else None


# ---------------------------------------------------------------- repères usuels
RISKY = ("Actions", "Non coté")  # part « actions » au sens des profils de gestion
# Part d'actions usuelle selon le temps avant d'avoir besoin de l'argent (profils des gestions pilotées).
HORIZON_BANDS = ((3, 0.0, 0.2, "prudent"), (8, 0.3, 0.6, "équilibré"), (None, 0.6, 1.0, "dynamique"))


SINGLE_CLASSES = ("Non coté", "Produits structurés")  # une ligne = un seul émetteur, comme une action en direct

# Plafonds réglementaires, montants dans DEFAULTS["limits"]. "balance" : sur le solde, hors intérêts capitalisés ; "deposits" : sur les versements.
CEILINGS = {"livretA": ("Livret A", "balance"), "ldds": ("LDDS", "balance"), "lep": ("LEP", "balance"),
            "enfant": ("Livret Enfant", "balance"),  # plafond fixé par la banque (Crédit Mutuel), pas par la loi
            "pea": ("PEA", "deposits"), "peapme": ("PEA-PME", "deposits")}  # le plafond du PEA-PME vaut aussi pour PEA + PEA-PME


def guess_ceiling(acc):
    """Plafond d'un compte : celui choisi dans sa fiche, sinon deviné d'après son type et son nom."""
    c = acc.get("ceiling")
    if c:
        return None if c == "none" else c
    n = " %s " % re.sub(r"[^a-z0-9éè]+", " ", (acc.get("name") or "").lower())
    if acc.get("kind") == "PEA":
        return "peapme" if " pme" in n else "pea"
    if acc.get("kind") == "Livret":
        if " ldds " in n or "développement durable" in n:
            return "ldds"
        if " lep " in n or "épargne populaire" in n:
            return "lep"
        if " livret enfant " in n:
            return "enfant"
        if " livret a " in n or " livret bleu " in n or n.strip() == "a":  # Livret Bleu : le Livret A du Crédit Mutuel
            return "livretA"
    return None


TAX_FREE_CEILINGS = ("livretA", "ldds", "lep")


def net_rate(acc, tax):
    """Taux annuel propre à un livret (%), après flat tax sauf s'il est exonéré. None : aucun taux saisi, celui de la classe vaut."""
    if acc.get("kind") != "Livret" or acc.get("rate") is None:
        return None
    if guess_ceiling(acc) in TAX_FREE_CEILINGS:
        return acc["rate"]
    return acc["rate"] * (1 - (fnum(tax["pfu_ir"]) + fnum(tax["ps"])) / 100)


def ceilings(accounts, limits=DEFAULTS["limits"]):
    """Comptes plafonnés : montant retenu, place restante, et date où les versements récurrents atteindront le plafond."""
    t = D(today())
    rows = []
    for a in accounts:
        c = guess_ceiling(a)
        if c not in CEILINGS:
            continue
        (label, base), cap = CEILINGS[c], limits[c]
        used = a["value"] if base == "balance" else a["deposits"]
        left = cap - used
        when = None
        if left > 0 and a.get("monthly", 0) > 0:
            when = add_months(t, int(-(-left // a["monthly"]))).isoformat()  # arrondi au mois supérieur
        rows.append(dict(id=a["id"], name=a["name"], ceiling=c, label=label, cap=cap, base=base, used=used, left=left,
                         monthly=a.get("monthly", 0), full=left <= 0, when=when, guessed=not a.get("ceiling")))
    peas = [r for r in rows if r["ceiling"] in ("pea", "peapme")]
    combined = None
    if any(r["ceiling"] == "peapme" for r in peas):
        used = sum(r["used"] for r in peas)
        combined = dict(cap=limits["peapme"], used=used, left=limits["peapme"] - used, full=used >= limits["peapme"])
    # livrets sans plafond reconnu : signalés, pour ne pas laisser croire qu'ils ont été vérifiés
    unknown = [a["name"] for a in accounts if a.get("kind") == "Livret" and not a.get("ceiling") and not guess_ceiling(a)]
    return dict(rows=rows, pea_combined=combined, unknown=unknown)


# Garanties en cas de faillite de l'établissement, par personne et par établissement ; montants dans DEFAULTS["limits"] (g_*).
GUARANTEES = {"depots": "FGDR, dépôts", "livrets": "FGDR, Livret A, LDDS et LEP", "titres": "FGDR, titres", "fgap": "FGAP, assurance"}
DEPOSIT_KINDS = ("Livret", "Espèces", "CAT")
DEPOSIT_CLASSES = ("Livrets", "Espèces", "Compte à terme")
INSURANCE_KINDS = ("AV", "PER", "Tontine")  # PER : assurantiel par défaut ; un PER bancaire se règle « FGDR » dans sa fiche


def guarantee_of(acc):
    """Régime d'un compte : 'fgap' (contrat d'assurance), 'fgdr' (banque : espèces en dépôts, titres à part) ou None."""
    g = acc.get("guarantee")
    if g:
        return None if g == "none" else g
    if acc.get("kind") in INSURANCE_KINDS:
        return "fgap"
    if acc.get("kind") in ("SCPI",):
        return None
    return "fgdr"


# Titulaire d'un compte (vide : toi). Un compte joint ou un contrat co-souscrit est réparti à parts égales,
# sauf si la convention prévoit une autre clé (joint_share : ta part, en %) :
# chaque moitié s'ajoute aux comptes personnels de chacun chez le même établissement, avec son propre plafond.
HOLDERS = ("partner", "joint")
PEOPLE = (("me", "toi"), ("partner", "ton conjoint"))


def shares(acc):
    """Part de chaque personne dans un compte."""
    h = acc.get("holder")
    if h == "joint":
        js = acc.get("joint_share")
        mine = 0.5 if js in (None, "") else min(1.0, max(0.0, fnum(js) / 100))
        return {k: v for k, v in (("me", mine), ("partner", 1.0 - mine)) if v > 0}
    return {"partner": 1.0} if h == "partner" else {"me": 1.0}


def joint_label(acc):
    """« (joint) », ou « (joint, 70/30) » quand la répartition n'est pas égale."""
    mine = round(shares(acc).get("me", 0.0) * 100)
    return " (joint)" if mine == 50 else " (joint, %d/%d)" % (mine, 100 - mine)


def guarantees(accounts, limits=DEFAULTS["limits"]):
    """Montants couverts par garantie et par établissement, et part au-delà du plafond, calculée par personne
    (le plafond s'applique à chacun). Un compte sans établissement saisi est compté seul, sous son propre nom."""
    groups, missing = {}, []
    for a in accounts:
        g = guarantee_of(a)
        if not g or a["value"] <= 0:
            continue
        inst = (a.get("institution") or "").strip()
        if not inst:
            missing.append(a["name"])
        parts = {}
        if g == "fgap":
            parts["fgap"] = a["value"]
        elif guess_ceiling(a) in TAX_FREE_CEILINGS:
            parts["livrets"] = a["value"]
        else:
            if a.get("kind") in DEPOSIT_KINDS:  # tout le compte est un dépôt, même saisi comme un actif « livret »
                cash = a["value"]
            else:
                cash = (a.get("cash") or 0.0) + sum(p["value"] for p in a.get("positions") or () if p.get("cls") in DEPOSIT_CLASSES)
            parts["depots"] = cash
            parts["titres"] = a["value"] - cash
        for k, v in parts.items():
            if v <= 0.5:
                continue
            key = (k, inst.lower() or "compte:" + a["id"])
            x = groups.setdefault(key, dict(scheme=k, label=GUARANTEES[k], cap=limits["g_" + k], institution=inst or a["name"],
                                            known=bool(inst), value=0.0, accounts=[], by={}))
            x["value"] += v
            x["accounts"].append(a["name"] + (joint_label(a) if a.get("holder") == "joint" else ""))
            for who, f in shares(a).items():
                x["by"][who] = x["by"].get(who, 0.0) + v * f
    rows = sorted(groups.values(), key=lambda x: (list(GUARANTEES).index(x["scheme"]), -x["value"]))
    for x in rows:
        x["people"] = [dict(who=who, label=lab, value=x["by"][who], excess=max(0.0, x["by"][who] - x["cap"]))
                       for who, lab in PEOPLE if who in x["by"]]
        x["cap_total"] = x["cap"] * len(x["people"])
        x["excess"] = sum(p["excess"] for p in x["people"])
        del x["by"]
    return dict(rows=rows, missing=missing,
                over=[x for x in rows if x["excess"] > 0.5 and x["scheme"] != "titres"])


def concentration(accounts, by_cls, cfg):
    """Lignes non diversifiées (action en direct, non coté, produit structuré) au-delà de line_max % du patrimoine,
    tous comptes confondus, et part du non coté au-delà de unlisted_max %."""
    total = sum(by_cls.values())
    lmax, umax = fnum(cfg.get("line_max"), 10.0) / 100, fnum(cfg.get("unlisted_max"), 10.0) / 100
    lines = {}
    for a in accounts:
        for p in a["positions"]:
            if p.get("single") and p["value"] > 0:
                x = lines.setdefault(p["asset"], dict(asset=p["asset"], name=p["name"], cls=p["cls"], value=0.0, accounts=[]))
                x["value"] += p["value"]
                x["accounts"].append(a["name"])
    for x in lines.values():
        x["pct"] = x["value"] / total if total else 0.0
    over = sorted((x for x in lines.values() if lmax > 0 and x["pct"] > lmax), key=lambda x: -x["pct"])
    unl = by_cls.get("Non coté", 0.0) / total if total else 0.0
    return dict(line_max=lmax, unlisted_max=umax, lines=over, top=max(lines.values(), key=lambda x: x["pct"], default=None),
                unlisted=unl, unlisted_over=umax > 0 and unl > umax)


def benchmarks(accounts, by_cls, cfg):
    """Repères : épargne de précaution en mois de dépenses (comptes à disponibilité immédiate)
    et part d'actions usuelle selon l'horizon (année saisie, sinon échéance du PER la plus proche)."""
    t = D(today())
    cushion = sum(a["value"] for a in accounts if a["avail"] == "Immédiat")
    exp, keep = fnum(cfg.get("expenses")), max(0.0, fnum(cfg.get("cushion_months"), 6.0))
    year, source = None, None
    if fnum(cfg.get("horizon")) > 0:
        year, source = int(fnum(cfg.get("horizon"))), "réglage"
    else:
        pers = sorted(a["maturity"] for a in accounts if a["kind"] == "PER" and a["maturity"] and D(a["maturity"]) > t)
        if pers:
            year, source = D(pers[0]).year, "PER"
    hz = None
    if year:
        yrs = max(0, year - t.year)
        lo, hi, name = next((lo, hi, n) for lim, lo, hi, n in HORIZON_BANDS if lim is None or yrs < lim)
        hz = dict(year=year, years=yrs, source=source, low=lo, high=hi, profile=name)
    total = sum(by_cls.values())
    tg = {c: fnum(v) for c, v in (cfg.get("targets") or {}).items() if fnum(v) > 0}
    return dict(cushion=dict(value=cushion, expenses=exp, months=cushion / exp if exp > 0 else None,
                             keep_months=keep, keep=keep * exp if exp > 0 else None,  # à garder ; surplus : déplaçable
                             surplus=max(0.0, cushion - keep * exp) if exp > 0 else None),
                horizon=hz, risky=sum(by_cls.get(c, 0.0) for c in RISKY) / total if total else None,
                risky_target=sum(tg.get(c, 0.0) for c in RISKY) / sum(tg.values()) if tg else None)


# ---------------------------------------------------------------- produits structurés
# Conditions d'un produit, en JSON dans assets.terms.
# Niveaux et barrières : en % du niveau initial du sous-jacent (indice, action), ou en valeur absolue
# (level_mode 'absolute' : un taux comme l'Euribor, comparé directement à la barrière).
# Athena : gain (coupon_month × mois écoulés depuis `start`) versé seulement à la sortie (rappel ou échéance).
# Phoenix : coupon à chaque observation où le sous-jacent est au-dessus (ou en dessous, selon `coupon_condition`)
# de `coupon_barrier`, avec ou sans mémoire ; `fixed_coupons` premiers coupons inconditionnels ; remboursement
# anticipé si la barrière de rappel est atteinte, ou dès que la somme des coupons versés atteint `target` (%).
TERMS = dict(type="athena", nominal=1000.0, underlying=None, level_mode="relative", initial_level=None, start=None,
             first_obs=None, obs_every=1, autocall=100.0, step_down=0.0, autocall_floor=None, coupon_month=0.0,
             coupon_barrier=None, coupon_condition="above", memory=True, fixed_coupons=0, target=None, paid_so_far=0.0,
             final_date=None, final_coupon_barrier=None, protection=None, decrement_points=0.0, decrement_pct=0.0)
TERMS_NUM = ("nominal", "initial_level", "obs_every", "autocall", "step_down", "autocall_floor", "coupon_month",
             "coupon_barrier", "fixed_coupons", "target", "paid_so_far", "final_coupon_barrier", "protection",
             "decrement_points", "decrement_pct")
TERMS_DATES = ("start", "first_obs", "final_date")
TERMS_SIGNED = ("autocall", "step_down", "autocall_floor", "coupon_barrier", "final_coupon_barrier", "protection")  # un taux peut être négatif
TERMS_NAMES = dict(nominal="nominal", initial_level="niveau initial", obs_every="intervalle entre observations (mois)", autocall="barrière de rappel",
                   step_down="baisse par observation", autocall_floor="plancher", coupon_month="gain par mois", coupon_barrier="barrière de coupon",
                   fixed_coupons="coupons garantis", target="objectif de coupons", paid_so_far="coupons déjà reçus",
                   final_coupon_barrier="barrière du gain à l'échéance", protection="barrière de protection",
                   decrement_points="décrément (points)", decrement_pct="décrément (%)")
TERMS_LABELS = dict(underlying="sous-jacent", initial_level="niveau initial", start="date de départ des gains",
                    first_obs="première observation", final_date="date d'évaluation finale", maturity="échéance")
# Taux publiés par la BCE (moyenne mensuelle) : code saisi -> série de l'API de données de la BCE
ECB_RATES = {"EURIBOR12M": ("FM/M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA", "Euribor 12 mois"),
             "EURIBOR6M": ("FM/M.U2.EUR.RT.MM.EURIBOR6MD_.HSTA", "Euribor 6 mois"),
             "EURIBOR3M": ("FM/M.U2.EUR.RT.MM.EURIBOR3MD_.HSTA", "Euribor 3 mois")}


def parse_terms(raw):
    """Conditions saisies (JSON ou dict) -> dict complet et typé, ou None si rien n'est saisi.
    Une barrière de rappel laissée vide signifie : pas de rappel sur le niveau du sous-jacent."""
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    t = dict(TERMS)
    for k, v in raw.items():
        if k not in TERMS:
            continue
        if k in TERMS_NUM:
            v = fnum(v, None) if v not in (None, "") else None
        elif k == "memory":
            v = v not in (False, 0, "0", "false", "non")
        elif k == "type":
            v = "phoenix" if str(v).lower() == "phoenix" else "athena"
        elif k == "level_mode":
            v = "absolute" if str(v).lower() == "absolute" else "relative"
        elif k == "coupon_condition":
            v = "below" if str(v).lower() == "below" else "above"
        else:
            v = (str(v).strip() or None) if v is not None else None
        t[k] = v
    for k in ("nominal", "obs_every", "step_down", "coupon_month", "decrement_points", "decrement_pct", "fixed_coupons", "paid_so_far"):
        if t[k] is None:
            t[k] = TERMS[k]
    t["obs_every"] = max(1, int(t["obs_every"]))
    t["fixed_coupons"] = max(0, int(t["fixed_coupons"]))
    return t


def _bad_date(x):
    try:
        D(x)
        return False
    except (TypeError, ValueError):
        return True


def terms_missing(t, maturity):
    """Ce qui manque pour simuler le produit (liste vide si tout y est)."""
    need = ("underlying", "start", "first_obs") + (("initial_level",) if t["level_mode"] == "relative" else ())
    miss = [TERMS_LABELS[k] for k in ("underlying", "initial_level", "start", "first_obs") if k in need and
            (not t.get(k) or (k in TERMS_DATES and _bad_date(t[k])) or (k == "initial_level" and t[k] <= 0))]
    if t["final_date"] and _bad_date(t["final_date"]):
        miss.append(TERMS_LABELS["final_date"])
    return miss + ([TERMS_LABELS["maturity"]] if not maturity or _bad_date(maturity) else [])


def final_coupon_barrier(t):
    """Barrière du gain à l'échéance : saisie, sinon la barrière de coupon (Phoenix) ou la dernière de rappel."""
    if t["final_coupon_barrier"] is not None:
        return t["final_coupon_barrier"]
    if t["type"] == "phoenix":
        return t["coupon_barrier"]
    return t["autocall_floor"] if t["autocall_floor"] is not None else t["autocall"]


def final_date(t, maturity):
    """Date d'évaluation finale : souvent quelques jours avant l'échéance (date de paiement)."""
    return t["final_date"] or maturity


def observations(t, maturity):
    """Dates d'observation avant l'évaluation finale : (date, barrière de rappel ou None, mois écoulés depuis `start`)."""
    first, start, end = D(t["first_obs"]), D(t["start"]), D(final_date(t, maturity))
    floor = t["autocall_floor"] if t["autocall_floor"] is not None else -1e9
    out = []
    for k in range(1200):
        d = add_months(first, k * t["obs_every"])
        if d >= end:
            break
        bar = None if t["autocall"] is None else max(t["autocall"] - k * t["step_down"], floor)
        out.append((d, bar, months_between(start, d)))
    return out


def fixed_coupon_dates(t):
    """Coupons inconditionnels : un par période après `start`, (date, mois écoulés)."""
    start = D(t["start"])
    return [(add_months(start, (k + 1) * t["obs_every"]), (k + 1) * t["obs_every"]) for k in range(t["fixed_coupons"])]


def level_path(level, level_date, growth, t, until, shift=0.0):
    """Trajectoire mensuelle supposée du sous-jacent. Indice ou action : croissance annuelle `growth` (dividendes
    compris), moins le décrément en points et en % par an. Taux (valeur absolue) : constant, décalé de `shift` points.
    Retourne une fonction date -> niveau."""
    if t["level_mode"] == "absolute":
        return lambda d: level + shift
    d0 = D(level_date)
    n = max(0, months_between(d0, D(until))) + 1
    lv, L = [level], level
    for _ in range(n):
        L = L * (1 + growth) ** (1 / 12.0) - t["decrement_points"] / 12.0
        L = max(0.0, L * (1 - t["decrement_pct"] / 100.0) ** (1 / 12.0))
        lv.append(L)
    return lambda d: lv[min(max(0, months_between(d0, d)), len(lv) - 1)]


def structured_outcome(t, maturity, level_at, after):
    """Déroule le produit sur une trajectoire du sous-jacent, à partir des observations postérieures à `after`
    (les précédentes ont eu lieu : pas de rappel, coupons conditionnels passés comptés dans `paid_so_far`).
    Retourne dict(kind='rappel'|'objectif'|'échéance'|'perte', date, ratio, pct (sortie, en % du nominal),
    payments=[(date, %)])."""
    after = D(after)
    rel = t["level_mode"] == "relative"
    ratio = (lambda d: 100.0 * level_at(d) / t["initial_level"]) if rel else level_at
    meets = (lambda r, b: b is not None and (r <= b if t["coupon_condition"] == "below" else r >= b))
    period = t["coupon_month"] * t["obs_every"]
    pays, cum, prev_m = [], t["paid_so_far"], 0
    for d, m in fixed_coupon_dates(t):
        cum += period
        prev_m = m
        if d > after:
            pays.append((d, period))
    obs = observations(t, maturity)
    past = [o for o in obs if o[0] <= after]
    if past:
        prev_m = past[-1][2]
    last_paid = prev_m  # mémoire : coupons des observations passées supposés réglés
    for d, bar, m in obs:
        if d <= after:
            continue
        r = ratio(d)
        if t["type"] == "phoenix":
            if meets(r, t["coupon_barrier"]):
                c = t["coupon_month"] * (m - (last_paid if t["memory"] else prev_m))
                pays.append((d, c))
                cum += c
                last_paid = m
            prev_m = m
            if bar is not None and r >= bar:
                pays.append((d, 100.0))
                return dict(kind="rappel", date=d.isoformat(), ratio=r, barrier=bar, pct=100.0, payments=pays)
            if t["target"] is not None and cum >= t["target"] - 1e-9:
                pays.append((d, 100.0))
                return dict(kind="objectif", date=d.isoformat(), ratio=r, barrier=bar, pct=100.0, payments=pays)
        elif bar is not None and r >= bar:
            pct = 100.0 + t["coupon_month"] * m
            pays.append((d, pct))
            return dict(kind="rappel", date=d.isoformat(), ratio=r, barrier=bar, pct=pct, payments=pays)
    fd, pay = D(final_date(t, maturity)), D(maturity)
    m = months_between(D(t["start"]), fd)
    r = ratio(fd)
    gain = 0.0
    if t["type"] == "athena" and r >= final_coupon_barrier(t):
        gain = t["coupon_month"] * m
    elif t["type"] == "phoenix" and meets(r, final_coupon_barrier(t)):
        gain = t["coupon_month"] * (m - (last_paid if t["memory"] else prev_m))
    capital = 100.0 if t["protection"] is None or not rel or r >= t["protection"] else r
    pays.append((pay, capital + gain))
    return dict(kind="perte" if capital < 100 else "échéance", date=pay.isoformat(), ratio=r,
                barrier=final_coupon_barrier(t), pct=capital + gain, payments=pays)


def underlyings_in_use(conn):
    """Sous-jacents des produits structurés détenus : leur niveau est actualisé même sans position."""
    out = set()
    for r in conn.execute("SELECT s.terms FROM assets s JOIN positions p ON p.asset=s.id WHERE p.qty>0 AND s.terms IS NOT NULL"):
        t = parse_terms(r["terms"])
        if t and t["underlying"]:
            out.add(t["underlying"])
    return out


def structured_status(conn, asset_id, terms, maturity):
    """Où en est le produit aujourd'hui : niveau du sous-jacent, prochaine observation, gain en cas de rappel."""
    t = parse_terms(terms)
    if not t:
        return None
    miss = terms_missing(t, maturity)
    lp = latest_price(conn, t["underlying"]) if t["underlying"] else None
    if t["underlying"] and not lp:
        miss.append("niveau du sous-jacent (actualise les cours)")
    st = dict(type=t["type"], missing=miss, terms=t)
    u = conn.execute("SELECT name, ticker, cls FROM assets WHERE id=?", (t["underlying"],)).fetchone() if t["underlying"] else None
    st["underlying_name"], st["underlying_cls"] = (u["name"], u["cls"]) if u else (None, None)
    tk = (u["ticker"] or "") if u else ""
    st["underlying_code"] = (tk[4:] if tk.startswith("sgx:") else
                             next((k for k, (s, _) in ECB_RATES.items() if tk == "ecb:" + s), t["underlying"]))
    if miss:
        return st
    tday = D(today())
    rel = t["level_mode"] == "relative"
    ratio = 100.0 * lp[0] / t["initial_level"] if rel else lp[0]
    period = t["coupon_month"] * t["obs_every"]
    paid = t["paid_so_far"] + sum(period for d, m in fixed_coupon_dates(t) if d <= tday)
    nxt = next(((d, b, m) for d, b, m in observations(t, maturity) if d > tday), None)
    nfix = next((d for d, m in fixed_coupon_dates(t) if d > tday), None)
    st.update(level=lp[0], level_date=lp[1], ratio=ratio, relative=rel, maturity=maturity, final_barrier=final_coupon_barrier(t),
              protection=t["protection"] if rel else None, coupons_paid=paid if t["type"] == "phoenix" else None,
              maturity_pct=100.0 + (t["coupon_month"] * months_between(D(t["start"]), D(final_date(t, maturity)))
                                    if t["type"] == "athena" else 0.0),
              next_fixed=nfix.isoformat() if nfix else None, fixed_pct=period)
    if nxt:
        below = t["coupon_condition"] == "below"
        coupon = t["type"] == "phoenix" and t["coupon_barrier"] is not None and (
            ratio <= t["coupon_barrier"] if below else ratio >= t["coupon_barrier"])
        st.update(next_obs=nxt[0].isoformat(), next_barrier=nxt[1],
                  next_pct=100.0 + t["coupon_month"] * nxt[2] if t["type"] == "athena" else 100.0,
                  next_likely=nxt[1] is not None and ratio >= nxt[1], next_coupon=coupon)
    return st


def pc(x):
    return ("%.1f %%" % x).replace(".", ",")


def pc2(x):
    return ("%.2f %%" % x).replace(".", ",")


# ---------------------------------------------------------------- projection
def month_key(d, k):
    m = d.year * 12 + d.month - 1 + k
    return "%04d-%02d" % (m // 12, m % 12 + 1)


RATE_SHIFT = 1.0  # scénarios bas et haut d'un produit sur taux : taux actuel ± 1 point


def projection(conn, by_cls, cfg, targets_cfg, accounts=()):
    """Projection mois par mois, par classe d'actifs : rendement annuel supposé, versements
    récurrents actifs (jusqu'à leur date de fin) et un versement mensuel supplémentaire optionnel.

    Un support ou un compte à échéance (produit structuré, tontine…) est suivi à part : à son
    échéance, son capital est réinvesti selon la cible (ou la répartition actuelle) ou laissé en liquidités.
    Un produit structuré dont les conditions sont saisies suit son sous-jacent : celui-ci progresse au rendement
    de la classe Actions (± l'écart), moins son décrément ; le produit sort au premier rappel ou à l'échéance,
    selon ses barrières. Sa valeur reste celle d'aujourd'hui jusqu'à sa sortie.
    Un livret dont le taux est saisi suit ce taux, net d'impôt, jusqu'à son échéance s'il en a une."""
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
            st = p.get("struct")
            if st and not st["missing"] and p.get("qty"):
                tranches.append(dict(name=p["name"], account=a["name"], cls=p["cls"], end=st["maturity"], value=p["value"],
                                     struct=st, units=p["qty"]))
                base[p["cls"]] = max(0.0, base.get(p["cls"], 0.0) - p["value"])
            elif p["value"] > 0 and (end > t0.isoformat() if end else a.get("rate_net") is not None):
                tranches.append(dict(name=p["name"], account=a["name"], cls=p["cls"], end=end, value=p["value"], rate=a.get("rate_net")))
                base[p["cls"]] = max(0.0, base.get(p["cls"], 0.0) - p["value"])
        end, cash = (a.get("maturity") if a["kind"] != "PER" else None), a.get("cash") or 0.0
        if end and end > t0.isoformat() and cash > 0:  # capital d'un compte à échéance saisi sans support (tontine)
            cc = cash_class(a["kind"])
            tranches.append(dict(name=a["name"], account=a["name"], cls=cc, end=end, value=cash))
            base[cc] = max(0.0, base.get(cc, 0.0) - cash)

    def rate(c, delta):
        return max(rets.get(c, 0.0) + (0 if c in GUARANTEED else delta), -0.99)

    def outcome(st, growth, shift=0.0):
        tm = st["terms"]
        path = level_path(st["level"], st["level_date"], growth, tm, st["maturity"], shift)
        return structured_outcome(tm, st["maturity"], path, max(st["level_date"], t0.isoformat()))

    def total(o):
        return sum(p for d, p in o["payments"])

    for t in tranches:  # sortie du produit selon le scénario : central, bas, haut, et sans aucune hausse des actions
        st = t.get("struct")
        if not st:
            continue
        if st["relative"]:
            t["scen"] = {"mid": rate("Actions", 0), "low": rate("Actions", -spread), "high": rate("Actions", spread), "flat": 0.0}
            t["outcomes"] = {k: outcome(st, g) for k, g in t["scen"].items()}
        else:  # taux : constant, ou décalé d'un point ; le scénario bas est celui qui rapporte le moins
            a, b = outcome(st, 0, -RATE_SHIFT), outcome(st, 0, RATE_SHIFT)
            (lo, slo), (hi, shi) = sorted(((a, -RATE_SHIFT), (b, RATE_SHIFT)), key=lambda x: total(x[0]))
            t["scen"] = {"mid": 0.0, "low": slo, "high": shi, "flat": 0.0}
            t["outcomes"] = {"mid": outcome(st, 0), "low": lo, "high": hi, "flat": outcome(st, 0)}
        t["end"] = t["outcomes"]["mid"]["date"]

    def run(delta, events=None, scen="mid"):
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
                out = None
                if t.get("struct"):  # produit structuré : coupons et remboursement selon ses conditions
                    o = t["outcomes"][scen]
                    for d, pct in o["payments"]:
                        if d.isoformat()[:7] == key:
                            cash = t["units"] * t["struct"]["terms"]["nominal"] * pct / 100.0
                            if d.isoformat() == o["date"]:  # sortie (et coupon du même jour)
                                out = (out or 0.0) + cash
                            else:  # coupon d'un Phoenix : à réinvestir
                                for c, w in ({"Espèces": 1.0} if to_cash else weights).items():
                                    vals[c] = vals.get(c, 0.0) + cash * w
                else:
                    own = t.get("rate")
                    t["v"] *= (1 + (rate(t["cls"], delta) if own is None else own / 100)) ** (1 / 12.0)
                    if t["end"] and key >= t["end"][:7]:
                        out = t["v"]
                if out is not None:  # échéance ou rappel : le capital est à réinvestir
                    t["v"] = out
                    for c, w in ({"Espèces": 1.0} if to_cash else weights).items():
                        vals[c] = vals.get(c, 0.0) + out * w
                    t["done"] = True
                    if events is not None:
                        events.append(dict(name=t["name"], account=t["account"], cls=t["cls"], end=t["end"], month=key,
                                           value_now=t["value"], value=out))
            for start, end, parts in contribs:
                if start <= key and (end is None or key <= end):
                    for c, e in parts.items():
                        vals[c] = vals.get(c, 0.0) + e
                        put += e
            tot, fb = snap()
            pts.append((m, tot, put, fb))
        return pts

    events = []
    mid, low, high = run(0.0, events), run(-spread, scen="low"), run(spread, scen="high")
    released = {(e["name"], e["account"]) for e in events}
    maturities = events + [dict(name=t["name"], account=t["account"], cls=t["cls"], end=t["end"], month=None, value_now=t["value"], value=None)
                           for t in tranches if t["end"] and (t["name"], t["account"]) not in released]
    for m in maturities:  # issues du produit structuré selon le scénario, en euros
        t = next(t for t in tranches if (t["name"], t["account"]) == (m["name"], m["account"]))
        if t.get("struct"):
            u = t["units"] * t["struct"]["terms"]["nominal"] / 100.0
            m["struct"] = {k: dict(kind=o["kind"], date=o["date"], ratio=o["ratio"], pct=o["pct"], value=o["pct"] * u,
                                   coupons=sum(p for d, p in o["payments"][:-1]) * u)
                           for k, o in t["outcomes"].items()}
            m["relative"] = t["struct"]["relative"]
            m["level"] = t["struct"]["level"]
            m["growth"] = {k: g * 100 if m["relative"] else g for k, g in t["scen"].items()}
    points = []
    for m in range(0, years * 12 + 1, 12):
        defl = (1 + infl) ** (m / 12.0)
        points.append(dict(year=t0.year + m // 12, month=month_key(t0, m), nominal=mid[m][1], real=mid[m][1] / defl,
                           low=low[m][1], high=high[m][1], contributed=mid[m][2]))
    goal, goal_real, reached = fnum(cfg.get("goal")), bool(cfg.get("goal_real")), None
    goal_mode = "swr" if cfg.get("goal_mode") == "swr" else "amount"
    if goal_mode == "swr":  # règle des 4 % : capital dont on retire chaque année swr % pour couvrir ses dépenses
        swr, exp = fnum(cfg.get("swr"), 4.0), fnum((targets_cfg or {}).get("expenses"))
        goal, goal_real = (exp * 12 * 100 / swr if swr > 0 and exp > 0 else 0.0), True
    if goal > 0:
        for m, v, _, _ in mid:
            if (v / (1 + infl) ** (m / 12.0) if goal_real else v) >= goal:
                reached = month_key(t0, m)
                break
    end = mid[-1]
    # courbe mensuelle (mois, médiane, bas, haut) pour le profil de la vue d'ensemble
    curve = [[month_key(t0, m), round(mid[m][1]), round(low[m][1]), round(high[m][1])] for m in range(len(mid))]
    return dict(years=years, points=points, curve=curve, goal=goal, goal_real=goal_real, goal_reached=reached, goal_mode=goal_mode,
                maturities=sorted(maturities, key=lambda e: e["end"]), reinvest="cash" if to_cash else "target",
                monthly_contrib=sum(sum(p.values()) for s, e, p in contribs if s <= month_key(t0, 1) and (e is None or month_key(t0, 1) <= e)),
                final_by_class=end[3], final=end[1], final_real=end[1] / (1 + infl) ** years, contributed=end[2])


RETIRE_CRASH = 0.3  # test de résistance : baisse de toute l'épargne au moment du départ
RETIRE_MAX = 60  # au-delà de ce nombre d'années, l'épargne est dite tenir sans limite utile


def retire_accounts(conn, accounts, cfg, months):
    """(taux, comptes au départ). Taux d'impôt moyen d'un retrait, réparti entre tous les comptes selon leur valeur : chaque compte progresse au
    rendement de ses classes et reçoit ses versements récurrents. L'abattement annuel de l'assurance-vie n'est pas déduit."""
    P, t0 = tax_rates(cfg["tax"]), D(today())
    rets = {c: fnum(v) / 100 for c, v in cfg["projection"]["returns"].items()}
    end = D(month_key(t0, months) + "-01")
    rows = []
    for a in accounts:
        by = {}
        for p in a["positions"]:
            by[p["cls"]] = by.get(p["cls"], 0.0) + p["value"]
        if a["cash"]:
            by[cash_class(a["kind"])] = by.get(cash_class(a["kind"]), 0.0) + a["cash"]
        rec = [(r["next_due"][:7], r["end"][:7] if r["end"] else None, r["amount"])
               for r in conn.execute("SELECT * FROM recurring WHERE active=1 AND account=?", (a["id"],)).fetchall()]
        s = sum(by.values())
        rate = sum(v * rets.get(c, 0.0) for c, v in by.items()) / s if s > 0 else 0.0
        val, inv, q = a["value"], a["invested"], (1 + max(rate, -0.99)) ** (1 / 12.0)
        for m in range(1, months + 1):
            key = month_key(t0, m)
            put = sum(x for start, stop, x in rec if start <= key and (stop is None or key <= stop))
            val, inv = val * q + put, inv + put
        rows.append(dict(name=a["name"], maturity=a["maturity"], kind=a["kind"], track_perf=a["track_perf"], value=val, invested=inv,
                         age=years_between(D(a["opened"]), end) if a.get("opened") else None))
    extra = fnum(cfg["projection"].get("extra"))
    if extra > 0 and months:  # versement en plus, sans compte désigné : imposé comme un compte-titres
        tg = {c: fnum(v) for c, v in (cfg["targets"].get("targets") or {}).items() if fnum(v) > 0} or {"Actions": 1.0}
        q = (1 + max(sum(w * rets.get(c, 0.0) for c, w in tg.items()) / sum(tg.values()), -0.99)) ** (1 / 12.0)
        val = 0.0
        for m in range(months):
            val = val * q + extra
        rows.append(dict(name=None, maturity=None, kind="CTO", track_perf=1, value=val, invested=extra * months, age=None))
    low = av_low_share(P, sum(max(0.0, r["invested"]) for r in rows if r["kind"] == "AV" and (r["age"] or 0) >= 8))
    total = sum(r["value"] for r in rows if r["value"] > 0)
    rows = [dict(r, share=r["value"] / total) for r in rows if r["value"] > 0]
    return min(0.95, sum(exit_tax(r, r["value"], r["age"], P, 0.0, low) for r in rows) / total) if rows else 0.0, rows


def retirement(conn, by_cls, cfg, accounts, proj, horizon):
    """Phase de retraite : l'épargne projetée jusqu'au départ, puis entamée chaque mois. Tout est en euros d'aujourd'hui :
    dépenses et pension suivent l'inflation. Les scénarios bas et haut partent de ceux de la projection et décalent aussi le
    rendement d'après ; « crash » retire 30 % à l'épargne le jour du départ. None sans année de départ.
    Départ anticipé : la pension peut commencer plus tard, et un compte bloqué (PER, tontine, compte à terme) ne sert qu'à
    partir de sa date ; l'épargne ne tient plus dès qu'un retrait dépasse ce qui est disponible."""
    c, t0 = cfg["projection"], D(today())
    pers = sorted(a["maturity"] for a in accounts if a["kind"] == "PER" and a["maturity"] and D(a["maturity"]) > t0)
    year, source = int(fnum(c.get("retire_year"))), "réglage"
    if year <= 0:
        year, source = (D(pers[0]).year, "PER") if pers else (horizon["year"], "horizon") if horizon else (0, None)
    if not year:
        return None
    month = next((D(m).month for m in pers if D(m).year == year), 1)  # au mois de déblocage du PER, sinon en janvier
    m0 = max(0, min(600, (year - t0.year) * 12 + month - t0.month))
    years = max(1, min(RETIRE_MAX, int(fnum(c.get("retire_years"), 30))))
    n = years * 12
    infl, spread, ret = (max(-0.99, fnum(c.get(k)) / 100) for k in ("inflation", "spread", "retire_return"))
    if m0 >= len(proj["curve"]):
        proj = projection(conn, by_cls, dict(c, years=-(-m0 // 12)), cfg["targets"], accounts)
    curve = proj["curve"]
    real = lambda m, k: curve[m][k] / (1 + infl) ** (m / 12.0)
    spend = fnum(c.get("retire_spend")) or fnum(cfg["targets"].get("expenses"))
    pension, other = max(0.0, fnum(c.get("pension"))), max(0.0, fnum(c.get("retire_income")))
    py = int(fnum(c.get("pension_year")))
    wait = max(0, min(RETIRE_MAX * 12, (py - t0.year) * 12 + 1 - t0.month - m0)) if pension > 0 and py > year else 0  # mois sans pension
    tax, rows = retire_accounts(conn, accounts, cfg, m0)
    draw = (max(0.0, spend - other) / (1 - tax), max(0.0, spend - other - pension) / (1 - tax))  # retrait mensuel avant impôts, sans puis avec pension
    d0 = D(month_key(t0, m0) + "-01")
    locked = []  # (mois après le départ, part de l'épargne, compte)
    for r in rows:
        if r["kind"] in ("PER", "Tontine", "CAT") and r["maturity"]:
            k = (D(r["maturity"]).year - d0.year) * 12 + D(r["maturity"]).month - d0.month
            if k > 0:
                locked.append((k, r["share"], r["name"]))
    free = max(0.0, 1.0 - sum(p for k, p, x in locked))
    stops = sorted({k for k, p, x in locked if k < n} | {n})  # ce qui est disponible doit suffire jusqu'à chaque déblocage, puis jusqu'au bout
    scen, paths = {}, {}
    for name, k, delta, keep in (("mid", 1, 0, 1), ("low", 2, -spread, 1), ("high", 3, spread, 1), ("crash", 1, 0, 1 - RETIRE_CRASH)):
        q = (max(0.01, 1 + ret + delta) / (1 + infl)) ** (1 / 12.0)
        start = real(m0, k) * keep
        b, held = start * free, [[x, start * p] for x, p, _ in locked]
        path, lasts, stuck = [start], None, 0.0
        for m in range(RETIRE_MAX * 12):  # retrait en début de mois
            b += sum(v for x, v in held if x == m)
            held = [[x, v] for x, v in held if x > m]
            need = draw[m >= wait]
            if b < need - 0.005 and lasts is None:
                lasts, stuck = m, sum(v for x, v in held)
            b = max(0.0, b - need) * q
            held = [[x, v * q] for x, v in held]
            path.append(b + sum(v for x, v in held))
        pv = [0.0]  # valeur au départ d'un euro retiré chaque mois pendant m mois
        for m in range(n):
            pv.append(pv[-1] + q ** -m)
        possible, short = [], []
        for x in stops:
            have, before = start * (free + sum(p for u, p, _ in locked if u < x)), pv[min(x, wait)]
            alone = have * (1 - tax) / before if before else float("inf")  # dépense possible si la pension la couvre ensuite
            possible.append(alone if alone <= pension else (have * (1 - tax) + pension * (pv[x] - before)) / pv[x])
            short.append(draw[0] * before + draw[1] * (pv[x] - before) - have)
        scen[name] = dict(start=start, months=lasts, until=None if lasts is None else month_key(t0, m0 + lasts), covers=lasts is None or lasts >= n,
                          stuck=stuck, spend=min(possible) + other, needed=start + max(short))
        paths[name] = path
    before = [dict(m=m, month=month_key(t0, m), mid=real(m, 1), low=real(m, 2), high=real(m, 3), crash=None) for m in range(0, m0, 12)]
    after = [dict({k: p[m] for k, p in paths.items()}, m=m0 + m, month=month_key(t0, m0 + m)) for m in range(0, n + 1, 12)]
    return dict(year=year, source=source, start=month_key(t0, m0), now=m0 == 0, months=m0, years=years, spend=spend, pension=pension, income=other,
                pension_start=month_key(t0, m0 + wait), wait=wait, tax=tax, draw=draw, scenarios=scen, points=before + after, max_years=RETIRE_MAX,
                locked=[dict(name=x, month=month_key(t0, m0 + k), value=real(m0, 1) * p) for k, p, x in sorted(locked)],
                undated=[r["name"] for r in rows if r["kind"] == "PER" and not r["maturity"]])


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


def tax_rates(cfg):
    """Réglages de fiscalité, taux en fractions."""
    return {k: (fnum(v) / 100 if k in ("ps", "ps_av", "ps_immo", "pfu_ir", "av_ir_8y", "av_ir_8y_high", "immo_ir", "tmi") else v)
            for k, v in cfg.items()}


def av_low_share(P, premiums):
    """Part des gains d'assurances-vie de plus de 8 ans au taux réduit, d'après le total versé."""
    return min(1.0, fnum(P["av_premium_cap"]) * (2 if P["couple"] else 1) / premiums) if premiums else 1.0


def exit_tax(a, gross, n, P, abatt=0.0, low=1.0):
    """Impôt sur un retrait de gross euros d'un compte ouvert depuis n ans : la part de gains du retrait est celle du compte.
    abatt : abattement assurance-vie disponible pour ce retrait ; low : part au taux réduit (av_low_share)."""
    val, kind = a["value"], a["kind"]
    if not a["track_perf"] or kind in ("CAT", "Livret", "Espèces", "Tontine") or val <= 0:
        return 0.0
    part = gross / val
    g = max(val - a["invested"], 0.0) * part
    if kind == "PEA":
        return g * (P["ps"] if n is not None and n >= 5 else P["pfu_ir"] + P["ps"])
    if kind == "AV":
        if n is None or n < 8:
            return g * (P["pfu_ir"] + P["ps_av"])
        return max(0.0, g - abatt) * (P["av_ir_8y"] * low + P["av_ir_8y_high"] * (1 - low)) + g * P["ps_av"]
    if kind == "PER":
        cap = min(max(a["invested"], 0.0), val) * part if P["per_deducted"] else 0.0
        return cap * P["tmi"] + g * (P["pfu_ir"] + P["ps"])
    if kind == "SCPI":
        ab_ir, ab_ps = immo_abatt(n or 0)
        return g * P["immo_ir"] * (1 - ab_ir) + g * P["ps_immo"] * (1 - ab_ps)
    return g * (P["pfu_ir"] + P["ps"])


def tax_estimate(accounts, cfg):
    """Ce que rapporterait la clôture de chaque compte aujourd'hui, impôts et prélèvements sociaux déduits.

    Estimation simplifiée : gain = valeur - versements nets ; pas de report de moins-values."""
    P = tax_rates(cfg)
    t = D(today())
    mult = 2 if P["couple"] else 1
    def age(a):
        return years_between(D(a["opened"]), t) if a.get("opened") else None
    av8 = [a for a in accounts if a["kind"] == "AV" and a["track_perf"] and (age(a) or 0) >= 8]
    av8_gain = sum(max(0.0, a["value"] - a["invested"]) for a in av8)
    av8_prem = sum(max(0.0, a["invested"]) for a in av8)
    abatt = fnum(P["av_abatt"]) * mult
    low_share = av_low_share(P, av8_prem)
    rows = []
    for a in accounts:
        val, inv, kind, n = a["value"], a["invested"], a["kind"], age(a)
        gain = val - inv if a["track_perf"] else 0.0
        g = max(gain, 0.0)
        share = abatt * g / av8_gain if av8_gain else 0.0
        tax, rule, warn = exit_tax(a, val, n, P, share, low_share), "", []
        if kind == "CAT":
            rule = "Compte à terme : intérêts imposés à la flat tax (%.1f %%) quand la banque les verse, en général à l'échéance" % (
                (P["pfu_ir"] + P["ps"]) * 100)
            warn.append("intérêts courus non estimés ; une sortie avant l'échéance les réduit ou les supprime")
        elif not a["track_perf"] or kind in ("Livret", "Espèces"):
            rule = "Livret ou espèces : exonéré, ou intérêts déjà imposés chaque année"
        elif kind == "PEA":
            if n is not None and n >= 5:
                rule = "PEA de plus de 5 ans : prélèvements sociaux seuls (%.1f %%)" % (P["ps"] * 100)
            else:
                rule = "PEA de moins de 5 ans : flat tax (%.1f %%), le retrait clôture le plan" % ((P["pfu_ir"] + P["ps"]) * 100)
        elif kind == "AV":
            if n is not None and n >= 8:
                rate = P["av_ir_8y"] * low_share + P["av_ir_8y_high"] * (1 - low_share)
                rule = "Assurance-vie de plus de 8 ans : abattement %s (part de ce contrat : %s), puis %.1f %% d'impôt + %.1f %% de prélèvements sociaux" % (
                    public_eur(abatt), euros(share), rate * 100, P["ps_av"] * 100)
            else:
                rule = "Assurance-vie de moins de 8 ans : %.1f %% d'impôt + %.1f %% de prélèvements sociaux" % (P["pfu_ir"] * 100, P["ps_av"] * 100)
            if any(p["cls"] == "Fonds euros" for p in a.get("positions", [])):
                warn.append("prélèvements sociaux déjà retenus chaque année sur le fonds euros non déduits : impôt légèrement surestimé")
        elif kind == "PER":
            rule = "PER, sortie en capital à la retraite : %sgains à la flat tax (%.1f %%)" % (
                "versements déduits imposés à ta tranche (%.0f %%), " % (P["tmi"] * 100) if P["per_deducted"] else "", (P["pfu_ir"] + P["ps"]) * 100)
            warn.append("déblocage avant la retraite limité à quelques cas (achat de la résidence principale, accidents de la vie)")
        elif kind == "SCPI":
            ab_ir, ab_ps = immo_abatt(n or 0)
            rule = "SCPI en direct : plus-value immobilière (%.0f %% + %.1f %%), abattements pour %d an%s de détention : %.0f %% / %.0f %%" % (
                P["immo_ir"] * 100, P["ps_immo"] * 100, n or 0, "s" if (n or 0) > 1 else "", ab_ir * 100, ab_ps * 100)
            warn.append("durée calculée depuis l'ouverture du compte, pas part par part ; surtaxe au-delà de %s de plus-value non comptée" % public_eur(50000))
        elif kind == "Tontine":
            rule = "Tontine : fiscalité non modélisée, aucun impôt déduit"
            warn.append("non estimé")
        else:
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


TAX_STEPS = {"PEA": (5,), "AV": (8,), "SCPI": (6, 22, 30)}  # anniversaires où la fiscalité d'un retrait s'adoucit


def withdrawal(o, amount):
    """Pour obtenir amount euros nets aujourd'hui : ce que chaque compte demanderait. o : résultat de build.
    gross : à retirer ; tax : impôt, None s'il n'est pas estimé ; missing : ce qu'il manque si le compte ne suffit pas ;
    locked : épargne qu'on ne peut en principe pas retirer ; wait : impôt pour le même montant net au prochain seuil fiscal."""
    P, t, year = tax_rates(o["settings"]["tax"]), D(today()), today()[:4]
    abatt, cushion = fnum(P["av_abatt"]) * (2 if P["couple"] else 1), o["benchmarks"]["cushion"]
    age = lambda a: years_between(D(a["opened"]), t) if a.get("opened") else None
    av8 = [a for a in o["accounts"] if a["kind"] == "AV" and a["track_perf"] and (age(a) or 0) >= 8]
    av_used = any(f["amount"] < 0 and f["date"][:4] == year for a in av8 for f in a["flows"])
    rows = []
    for a in o["accounts"]:
        val, kind, n = a["value"], a["kind"], age(a)
        if val < 0.01:
            continue
        low = av_low_share(P, sum(max(0.0, x["invested"]) for x in av8 if x is not a) + max(0.0, a["invested"]))
        def solve(n):
            """(retrait, impôt) pour obtenir amount net ; tout le compte s'il ne suffit pas."""
            tax = lambda w: exit_tax(a, w, n, P, abatt, low)
            if val - tax(val) <= amount:
                return val, tax(val)
            lo, hi = 0.0, val  # le net croît avec le retrait : dichotomie
            for _ in range(60):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if mid - tax(mid) < amount else (lo, mid)
            return hi, tax(hi)
        closes = kind == "PEA" and (n is None or n < 5)
        gross, tax = (val, exit_tax(a, val, n, P, abatt, low)) if closes else solve(n)
        net = gross - tax
        ripe = bool(a["maturity"]) and D(a["maturity"]) <= t
        locked = not ripe and (kind in ("PER", "Tontine", "CAT") or a["avail"] == "Bloqué")
        known = kind in ("Livret", "Espèces") or (a["track_perf"] and kind not in ("CAT", "Tontine"))
        notes, wait = [], None
        if closes:
            notes.append("un retrait avant 5 ans ferme le plan, sauf exceptions : tu recevrais tout, %s nets" % euros(net))
        elif kind == "PEA":
            notes.append("le plan reste ouvert, mais un retrait ne libère pas de place sous le plafond de versement")
        if kind == "AV" and n is not None and n >= 8:
            notes.append("abattement annuel de %s compté en entier%s" % (public_eur(abatt), " ; tu as déjà fait un retrait cette année, il est peut-être entamé" if av_used else ""))
        if kind == "PER":
            notes.append("déblocage avant la retraite limité à quelques cas (résidence principale, accidents de la vie)" if locked else "imposé à ta tranche : un gros retrait peut te faire changer de tranche")
        elif kind == "CAT":
            notes.append("intérêts non estimés" + (" ; une sortie avant l'échéance les réduit ou les supprime" if locked else ""))
        elif kind == "Tontine":
            notes.append("fiscalité non estimée" + (" ; bloquée jusqu'au dénouement" if locked else ""))
        elif kind == "SCPI":
            notes.append("se vend par parts entières, et la vente peut prendre du temps")
        elif not known:
            notes.append("plus-value non suivie : impôt non estimé")
        elif kind not in ("PEA", "AV", "Livret", "Espèces"):
            notes.append("part de gains prise sur tout le compte : elle dépend en réalité des titres vendus")
        if locked and kind not in ("PER", "CAT", "Tontine"):
            notes.append("compte indiqué comme bloqué")
        if any(p["cls"] == "Produits structurés" for p in a["positions"]):
            notes.append("un produit structuré revendu avant son échéance peut valoir moins que le cours affiché")
        if a["avail"] == "Immédiat" and cushion["keep"] and cushion["value"] - gross < cushion["keep"] - 0.5:
            left = max(0.0, cushion["value"] - gross) / cushion["expenses"]
            notes.append("ta réserve descendrait à %s mois de dépenses, pour %s visés" % tuple(("%.1f" % x).replace(".0", "").replace(".", ",") for x in (left, cushion["keep_months"])))
        if a["status"] != "ok":
            notes.append("compte à compléter : estimation peu fiable")
        step = next((s for s in TAX_STEPS.get(kind, ()) if n is not None and n < s), None)
        if step and a["track_perf"] and not locked:
            g2, t2 = solve(step)
            if tax - t2 >= 1 and g2 - t2 >= min(amount, net) - 0.01:
                wait = dict(date=add_years(D(a["opened"]), step).isoformat(), years=step, tax=t2)
        rows.append(dict(id=a["id"], name=a["name"], kind=kind, gross=gross, tax=tax if known else None, net=net, left=val - gross,
                         missing=max(0.0, amount - net) if amount - net >= 0.01 else 0.0, closes=closes, locked=locked, notes=notes, wait=wait))
    rows.sort(key=lambda r: (r["locked"], r["missing"] > 0, r["closes"], r["tax"] is None, round(r["tax"] or 0), -r["left"]))
    return dict(amount=amount, rows=rows)


# ---------------------------------------------------------------- calendrier : échéances et seuils fiscaux
def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 février
        return d.replace(year=d.year + n, day=28)


def fdate_fr(s):
    return "%s/%s/%s" % (s[8:10], s[5:7], s[:4]) if s else "?"


# ---------------------------------------------------------------- biens immobiliers et crédits
# Hors placements : 'total', l'allocation, les repères et l'objectif ne portent que sur les comptes. 'wealth' ajoute les
# biens et retranche les crédits, pour le patrimoine net. Tous les montants y sont comptés pour la quote-part saisie.
PROPERTY_USAGES = {"principale": "Résidence principale", "secondaire": "Résidence secondaire", "locatif": "Location", "autre": "Autre bien"}
LOAN_KINDS = ("amort", "infine")
PROPERTY_COLS = ("name", "usage", "value", "value_date", "share", "bought", "price")
LOAN_COLS = ("name", "kind", "rate", "payment", "amount", "first", "end", "insurance", "share", "property", "steps")


def payments_left(end, on, first=None):
    """Nombre de mensualités après la date 'on', jusqu'à 'end' (la dernière) ; jamais avant 'first' (différé)."""
    day = min(end.day, calendar.monthrange(on.year, on.month)[1])
    n = (end.year - on.year) * 12 + end.month - on.month + (1 if day > on.day else 0)
    if first:
        n = min(n, (end.year - first.year) * 12 + end.month - first.month + 1)
    return max(0, n)


def loan_steps(l):
    """Paliers [{'from': date, 'payment': mensualité à partir de cette date}], par date ; enregistrés en JSON."""
    st = l.get("steps")
    return (json.loads(st) if isinstance(st, str) else st) or []


def loan_payments(l, on):
    """Mensualités hors assurance encore dues après la date 'on', dans l'ordre : [(date, montant)]."""
    end, steps, out = D(l["end"]), loan_steps(l), []
    for j in range(payments_left(end, on, D(l["first"]) if l["first"] else None) - 1, -1, -1):
        y, m = divmod(end.year * 12 + end.month - 1 - j, 12)
        d = dt.date(y, m + 1, min(end.day, calendar.monthrange(y, m + 1)[1])).isoformat()
        out.append((d, next((s["payment"] for s in reversed(steps) if s["from"] <= d), l["payment"])))
    return out


def loan_balance(l, on):
    """Capital restant dû après les mensualités échues à la date 'on' : valeur actuelle des mensualités restantes (hors
    assurance), paliers compris. Crédit in fine : tout le capital jusqu'à la dernière échéance."""
    if l["kind"] == "infine":
        return l["amount"] if on < D(l["end"]) else 0.0
    i, left = (l["rate"] or 0) / 1200.0, 0.0
    for _, pay in reversed(loan_payments(l, on)):
        left = (left + pay) / (1 + i)
    return left


def loan_rows(conn):
    t, out = D(today()), []
    for r in conn.execute("SELECT * FROM loans ORDER BY end, id").fetchall():
        l = dict(r)
        k, end, first = l["share"] / 100.0, D(l["end"]), D(l["first"]) if l["first"] else None
        l["balance_full"] = loan_balance(l, t)
        l["balance"] = l["balance_full"] * k
        l["left"] = payments_left(end, t, first)
        l["steps"], fine = loan_steps(l), l["kind"] == "infine"
        due = [] if fine else loan_payments(l, t)
        l["deferred"] = bool(first and first > t)
        # in fine, ou capital en différé : seuls les intérêts sont payés chaque mois
        pay = l["balance_full"] * (l["rate"] or 0) / 1200.0 if fine or l["deferred"] else due[0][1] if due else l["payment"]
        l["last_monthly"] = ((due[-1][1] if due else pay) + (l["insurance"] or 0)) * k
        # changements de mensualité à venir, à ta quote-part et assurance comprise
        l["changes"] = [dict(date=b[0], before=(a[1] + (l["insurance"] or 0)) * k, after=(b[1] + (l["insurance"] or 0)) * k)
                        for a, b in zip(([(None, pay)] if l["deferred"] else []) + due, due if l["deferred"] else due[1:]) if a[1] != b[1]]
        l["monthly"] = (pay + (l["insurance"] or 0)) * k if t < end else 0.0
        l["interest_left"] = max(0.0, (pay * l["left"] if fine else sum(p for _, p in due) - l["balance_full"]) * k)
        out.append(l)
    return out


def wealth(conn, placements, loans, proj, cfg):
    """Patrimoine net : placements + biens − capital restant dû, aujourd'hui et chaque année de la projection."""
    t, tx, props = D(today()), cfg["tax"], []
    for r in conn.execute("SELECT * FROM properties ORDER BY value*share DESC, id").fetchall():
        p = dict(r)
        k = p["share"] / 100.0
        p["mine"] = p["value"] * k
        p["usage_label"] = PROPERTY_USAGES.get(p["usage"], p["usage"])
        p["debt"] = sum(l["balance"] for l in loans if l["property"] == p["id"])
        p["net"] = p["mine"] - p["debt"]
        p["gain"] = p["mine"] - p["price"] * k if p["price"] else None
        p["stale"] = (t - D(p["value_date"])).days > 365
        p["tax"] = None  # impôt sur la plus-value en cas de vente, si on peut l'estimer
        if p["usage"] == "principale":
            p["tax"] = 0.0
        elif p["gain"] is not None and p["bought"]:
            ab_ir, ab_ps = immo_abatt(max(0, years_between(D(p["bought"]), t)))
            p["tax"] = max(0.0, p["gain"]) * (fnum(tx["immo_ir"]) * (1 - ab_ir) + fnum(tx["ps_immo"]) * (1 - ab_ps)) / 100
        props.append(p)
    prop, debt = sum(p["mine"] for p in props), sum(l["balance"] for l in loans)
    growth, infl = max(-0.99, fnum(cfg["projection"].get("property_growth")) / 100), fnum(cfg["projection"].get("inflation")) / 100
    points = []
    for y, pt in enumerate(proj["points"]):
        v, on = prop * (1 + growth) ** y, add_years(t, y)
        d = sum(loan_balance(l, on) * l["share"] / 100.0 for l in loans)
        net = pt["nominal"] + v - d
        points.append(dict(year=pt["year"], placements=pt["nominal"], property=v, debt=d, net=net, net_real=net / (1 + infl) ** y))
    return dict(any=bool(props or loans), placements=placements, property=prop, debt=debt, gross=placements + prop, net=placements + prop - debt,
                monthly=sum(l["monthly"] for l in loans), properties=props, loans=loans, points=points)


MONEY = {"amount", "price", "avg_cost", "cash", "value", "payment", "insurance", "nominal"}  # champs en euros (voir money)


def _num(d, k, item=None):
    """Nombre de n'importe quel signe, dont l'erreur désigne le champ k."""
    try:
        return (money if k in MONEY else num)(d.get(k))
    except ValueError as e:
        raise FieldError(k, None, str(e), item)


def _pos(d, k, label, required=False, top=None):
    v = d.get(k)
    if v in (None, ""):
        if required:
            raise FieldError(k, label, "à renseigner")
        return None
    try:
        v = (money if k in MONEY else num)(v)
    except Ambiguous as e:
        raise FieldError(k, label, str(e))
    except ValueError:
        raise FieldError(k, label, "« %s » n'est pas un nombre" % str(v).strip()[:40])
    if v < 0:
        raise FieldError(k, label, "la valeur ne peut pas être négative")
    if required and v == 0:
        raise FieldError(k, label, "la valeur doit être supérieure à zéro")
    if top is not None and v > top:
        raise FieldError(k, label, "%g au plus" % top)
    return v


def _date(d, k, label, required=False):
    v = d.get(k) or None
    if not v and not required:
        return None
    try:
        return D(v).isoformat()
    except (TypeError, ValueError):
        raise FieldError(k, label, "date à renseigner")


def account_name(conn, name, acct=None):
    """Nom d'un compte, sans espaces autour. Refusé s'il est vide ou déjà porté par un autre compte ouvert (un compte clôturé libère son nom)."""
    name = str(name or "").strip()
    if not name:
        raise FieldError("name", "nom du compte", "à renseigner")
    for r in conn.execute("SELECT name FROM accounts WHERE closed IS NULL AND id IS NOT ?", (acct,)):
        if r["name"].strip().casefold() == name.casefold():
            raise FieldError("name", "nom du compte", "« %s » existe déjà, choisis un autre nom" % r["name"].strip())
    return name


def add_asset(conn, d):
    """Crée un actif. Son nom et son ISIN doivent être libres : la fiche d'un actif existant (cours, frais, conditions) n'est jamais remplacée."""
    name, isin = str(d.get("name") or "").strip(), re.sub(r"\s", "", str(d.get("isin") or "")).upper()
    if not name:
        raise FieldError("name", "nom de l'actif", "à renseigner")
    known = conn.execute("SELECT name, isin FROM assets").fetchall()
    for r in known:
        if isin and (r["isin"] or "").strip().upper() == isin:
            raise FieldError("isin", "ISIN", "c'est déjà celui de « %s », que tu peux ajouter depuis la fiche d'un compte" % r["name"])
    for r in known:
        if r["name"].strip().casefold() == name.casefold():
            raise FieldError("name", "nom de l'actif", "« %s » existe déjà, choisis un autre nom" % r["name"].strip())
    aid = base = isin or re.sub(r"\W+", "_", name.lower())
    n = 1
    while conn.execute("SELECT 1 FROM assets WHERE id=?", (aid,)).fetchone():  # nom proche : même identifiant
        n += 1
        aid = "%s_%d" % (base, n)
    conn.execute("INSERT INTO assets(id,name,isin,cls,source,ticker,whole_units,note,last_status,maturity) VALUES(?,?,?,?,?,?,?,?,'',?)",
                 (aid, name, isin, d["cls"], d.get("source", "auto"), d.get("ticker") or None, int(d.get("whole_units", 0)), d.get("note", ""), d.get("maturity") or None))


def _save_row(conn, table, cols, row, rid):
    vals = [row[c] for c in cols]
    if rid in (None, ""):
        return conn.execute("INSERT INTO %s(%s) VALUES(%s)" % (table, ",".join(cols), ",".join("?" * len(cols))), vals).lastrowid
    if not conn.execute("UPDATE %s SET %s WHERE id=?" % (table, ",".join("%s=?" % c for c in cols)), vals + [rid]).rowcount:
        raise ValueError("bien ou crédit introuvable : recharge la page")
    return rid


def save_property(conn, d):
    name = str(d.get("name") or "").strip()
    if not name:
        raise FieldError("name", "nom du bien", "à renseigner")
    if d.get("usage") not in PROPERTY_USAGES:
        raise ValueError("usage du bien inconnu : %s" % d.get("usage"))
    share = _pos(d, "share", "quote-part (%)", top=100)
    row = dict(name=name, usage=d["usage"], value=_pos(d, "value", "valeur du bien", True), value_date=_date(d, "value_date", "date de l'estimation") or today(),
               share=100.0 if share is None else share, bought=_date(d, "bought", "date d'achat"), price=_pos(d, "price", "prix d'achat"))
    return _save_row(conn, "properties", PROPERTY_COLS, row, d.get("id"))


def save_loan(conn, d):
    name, kind = str(d.get("name") or "").strip(), d.get("kind") or "amort"
    if not name:
        raise FieldError("name", "nom du crédit", "à renseigner")
    if kind not in LOAN_KINDS:
        raise ValueError("type de crédit inconnu : %s" % kind)
    share, fine = _pos(d, "share", "quote-part (%)", top=100), kind == "infine"
    row = dict(name=name, kind=kind, rate=_pos(d, "rate", "taux (%)", top=100) or 0.0,
               payment=None if fine else _pos(d, "payment", "mensualité hors assurance", True),
               amount=_pos(d, "amount", "capital emprunté", True) if fine else None,
               first=None if fine else _date(d, "first", "première mensualité"), end=_date(d, "end", "dernière échéance", True),
               insurance=_pos(d, "insurance", "assurance") or 0.0, share=100.0 if share is None else share,
               property=int(d["property"]) if d.get("property") not in (None, "") else None)
    steps = []
    for n, x in enumerate([] if fine else loan_steps(d)):
        if x.get("from") or x.get("payment") not in (None, ""):  # ligne laissée vide : ignorée
            try:
                steps.append({"from": _date(x, "from", "début du palier", True), "payment": _pos(x, "payment", "mensualité du palier", True)})
            except FieldError as e:
                e.field, e.item = "steps." + e.field, n
                raise
    steps.sort(key=lambda x: x["from"])
    if len({x["from"] for x in steps}) < len(steps):
        raise ValueError("deux paliers commencent à la même date")
    if steps and steps[-1]["from"] > row["end"]:
        raise ValueError("un palier commence après la dernière échéance")
    row["steps"] = json.dumps(steps) if steps else None
    if row["first"] and row["first"] > row["end"]:
        raise FieldError("first", None, "la première mensualité est après la dernière")
    if row["property"] is not None and not conn.execute("SELECT 1 FROM properties WHERE id=?", (row["property"],)).fetchone():
        raise ValueError("bien financé introuvable")
    return _save_row(conn, "loans", LOAN_COLS, row, d.get("id"))


def milestones(accounts, loans=(), tax=DEFAULTS["tax"]):
    """Dates à venir où la fiscalité d'un compte change, et échéances de comptes ou de supports.
    Les échéances déjà passées d'un support encore détenu restent listées (à mettre à jour).
    event : libellé court, à lire après le nom du compte (« PEA Untel : 5 ans »).
    start : départ du délai (ouverture du compte, début du produit, dernier anniversaire), None s'il n'est pas connu."""
    t, out = D(today()), []
    def add(date, a, kind, title, detail, value=None, event=None, start=None):
        out.append(dict(date=date.isoformat(), account=a["name"], account_id=a["id"], kind=kind, title=title, event=event or title, detail=detail,
                        value=value, overdue=date <= t, days=(date - t).days, start=start))
    for a in accounts:
        op, k = (D(a["opened"]) if a.get("opened") else None), a["kind"]
        if op and k == "PEA":
            add(add_years(op, 5), a, "fiscal", "Le PEA a 5 ans",
                "Tu peux retirer sans fermer le plan, et les gains ne supportent plus que les prélèvements sociaux. "
                "Avant cette date, un retrait ferme le plan, sauf exceptions (licenciement, invalidité, mise à la retraite anticipée).", event="5 ans", start=a["opened"])
        elif op and k == "AV":
            add(add_years(op, 8), a, "fiscal", "L'assurance-vie a 8 ans",
                "Les gains retirés profitent d'un abattement annuel de %s (%s pour un couple), puis d'un impôt de %s au lieu de %s. " % (
                    public_eur(fnum(tax["av_abatt"])), public_eur(2 * fnum(tax["av_abatt"])), *(("%g" % fnum(tax[k])).replace(".", ",") + "\u00a0%" for k in ("av_ir_8y", "pfu_ir"))) +
                "Si tu peux attendre, évite de retirer avant.", event="8 ans", start=a["opened"])
        elif op and k == "SCPI":
            for n, title, detail in (
                    (6, "SCPI : 6 ans de détention", "La plus-value de revente des parts commence à bénéficier d'abattements pour durée de détention."),
                    (22, "SCPI : 22 ans de détention", "La plus-value de revente est exonérée d'impôt sur le revenu ; restent les prélèvements sociaux."),
                    (30, "SCPI : 30 ans de détention", "La plus-value de revente est totalement exonérée.")):
                add(add_years(op, n), a, "fiscal", title, detail + " Durée comptée depuis l'ouverture du compte.", event="%d ans de détention" % n, start=a["opened"])
        if op and k == "CAT" and a.get("anniv_exit"):  # renouvelé chaque année : prochaine sortie possible sans pénalité
            n = years_between(op, t) + 1
            d = add_years(op, n)
            if not a.get("maturity") or d < D(a["maturity"]):
                add(d, a, "retrait", "Compte à terme : %d an%s" % (n, "s" if n > 1 else ""),
                    "Anniversaire du contrat : tu peux retirer tout ou partie du capital sans pénalité, "
                    "sinon il est reconduit pour un an. Vérifie le taux de l'année suivante.", a["value"],
                    event="%d an%s, sortie sans pénalité" % (n, "s" if n > 1 else ""), start=add_years(op, n - 1).isoformat())
        if a.get("maturity"):
            d = D(a["maturity"])
            if k == "PER":
                add(d, a, "echeance", "PER : départ à la retraite",
                    "Date saisie pour ton départ à la retraite : l'épargne du PER peut alors être débloquée, en capital ou en rente.", a["value"], event="départ à la retraite", start=a.get("opened"))
            elif k == "CAT":
                add(d, a, "echeance", "Compte à terme : échéance",
                    "Le capital et les intérêts seront versés à cette date : prévois où les réinvestir.", a["value"], event="échéance", start=a.get("opened"))
            elif k == "Livret":
                add(d, a, "echeance", "Livret : fin des conditions actuelles",
                    "Le taux ou le livret lui-même prend fin à cette date : vois avec la banque ce qu'il devient, ou prévois où placer l'argent.", a["value"], event="fin des conditions actuelles", start=a.get("opened"))
            elif k == "Tontine":
                add(d, a, "echeance", "Tontine : dénouement", "Le capital sera versé à cette date : prévois où le réinvestir.", a["value"], event="dénouement", start=a.get("opened"))
            else:
                add(d, a, "echeance", "Échéance du compte", "Le capital sera disponible à cette date : prévois où le réinvestir.", a["value"], event="échéance", start=a.get("opened"))
        for p in a["positions"]:
            st = p.get("struct")
            began = st["terms"].get("start") if st else None
            if st and not st["missing"]:
                tm, name = st["terms"], st["underlying_name"] or "le sous-jacent"
                lvl = ("%g" % round(st["level"], 3)).replace(".", ",")
                if st["relative"]:
                    where = "%s à %s du niveau initial (%s%s le %s)" % (name, pc(st["ratio"]), lvl,
                                                                       " points" if st["underlying_cls"] == "Indice" else "\u2060 €",
                                                                       fdate_fr(st["level_date"]))
                else:
                    where = "%s à %s le %s" % (name, pc2(st["level"]), fdate_fr(st["level_date"]))
                below = tm["coupon_condition"] == "below"
                if st.get("next_fixed"):
                    add(D(st["next_fixed"]), a, "observation", "Coupon : %s" % p["name"],
                        "Coupon garanti de %s du nominal." % pc2(st["fixed_pct"]), p["value"], start=began)
                if st.get("next_obs") and st["type"] == "athena":
                    gain = " : remboursement à %s du nominal" % pc(st["next_pct"])
                    add(D(st["next_obs"]), a, "observation", "Observation : %s" % p["name"],
                        ("Rappel probable%s, %s pour une barrière à %s." if st["next_likely"] else
                         "Pas de rappel si rien ne change%s : %s, barrière à %s.") % (gain if st["next_likely"] else "", where, pc(st["next_barrier"])),
                        p["value"], start=began)
                    out[-1]["likely"] = st["next_likely"]
                elif st.get("next_obs"):
                    fmt = pc if st["relative"] else pc2
                    cond = "à %s ou %s" % (fmt(tm["coupon_barrier"]), "moins" if below else "plus") if tm["coupon_barrier"] is not None else None
                    txt = ("Coupon de %s si le sous-jacent est %s. Aujourd'hui : %s, donc %s si rien ne change." % (
                        pc2(tm["coupon_month"] * tm["obs_every"]), cond, where, "coupon versé" if st["next_coupon"] else "pas de coupon")
                        if cond else "Observation : %s." % where)
                    if st["next_barrier"] is not None:
                        txt += " Rappel si le niveau dépasse %s%s." % (pc(st["next_barrier"]), " (probable)" if st["next_likely"] else "")
                    if tm["target"] is not None:
                        txt += " Coupons reçus : %s ; remboursement anticipé dès que leur somme atteint %s." % (pc2(st["coupons_paid"]), pc2(tm["target"]))
                    add(D(st["next_obs"]), a, "observation", "Observation : %s" % p["name"], txt, p["value"], start=began)
                    out[-1]["likely"] = st["next_likely"] or bool(tm["target"] is not None and st["next_coupon"] and
                                                                  st["coupons_paid"] + tm["coupon_month"] * tm["obs_every"] >= tm["target"] - 1e-9)
                if st["type"] == "athena":
                    prot = ("sous %s, perte égale à la baisse de l'indice" % pc(st["protection"])) if st["protection"] is not None else "capital rendu en dessous"
                    detail = ("Si le produit n'a pas été rappelé avant : %s du nominal si l'indice est au-dessus de %s de son niveau initial ; %s. "
                              "Aujourd'hui : %s." % (pc(st["maturity_pct"]), pc(st["final_barrier"]), prot, where))
                elif st["protection"] is not None:
                    detail = ("Si le produit n'a pas été remboursé avant : capital rendu si le sous-jacent est au-dessus de %s de son niveau initial, "
                              "sinon perte égale à la baisse. Aujourd'hui : %s." % (pc(st["protection"]), where))
                else:
                    detail = "Si le produit n'a pas été remboursé avant : capital rendu (100 %%), quel que soit le niveau du sous-jacent. Aujourd'hui : %s." % where
                add(D(p["maturity"]), a, "echeance", "Échéance : %s" % p["name"], detail, p["value"], start=began)
            elif p.get("maturity"):
                detail = ("Date de remboursement au plus tard. Le produit peut être remboursé plus tôt (rappel anticipé) : "
                          "prévois où réinvestir ce capital." if p["cls"] == "Produits structurés" else
                          "Échéance du support : le capital sera à réinvestir.")
                if st and st["missing"]:
                    detail += " Conditions du produit incomplètes (%s) : la projection ne peut pas les suivre." % ", ".join(st["missing"])
                add(D(p["maturity"]), a, "echeance", "Échéance : %s" % p["name"], detail, p["value"], start=began)
    for l in loans:
        if D(l["end"]) > t:
            if l["kind"] == "infine":
                add(D(l["end"]), l, "echeance", "Crédit in fine : capital à rembourser",
                    "%s sont à rembourser en une seule fois : prévois la somme." % fmt_eur(l["balance"]), event="capital à rembourser", start=l.get("first"))
            else:
                add(D(l["end"]), l, "echeance", "Crédit : dernière mensualité",
                    "%s par mois, assurance comprise, seront disponibles ensuite." % fmt_eur(l["last_monthly"]), event="dernière mensualité", start=l.get("first"))
                for c in l["changes"]:
                    add(D(c["date"]), l, "echeance", "Crédit : la mensualité %s" % ("augmente" if c["after"] > c["before"] else "baisse"),
                        "Elle passe de %s à %s, assurance comprise." % (fmt_eur(c["before"]), fmt_eur(c["after"])), event="mensualité de %s" % fmt_eur(c["after"]))
    keep = [m for m in out if not m["overdue"] or (m["kind"] == "echeance" and (m["value"] or 0) > 0 and m["title"] != "PER : départ à la retraite")]
    return sorted(keep, key=lambda m: m["date"])


# ---------------------------------------------------------------- évolution par compte
# Table account_history : valeur de chaque compte, relevée avec la photo du jour (est = 0) ou estimée (est = 1),
# avant le premier relevé (estimate_history) ou entre deux photos éloignées (bridge_gaps).
# 'market' : part de la valeur reconstituée qui repose sur de vrais cours. Les livrets et espèces en sont absents : leurs
# mouvements ne sont pas saisis. Les montants versés ne sont pas enregistrés : build() les relit dans les versements.
CASH_KINDS = ("Livret", "Espèces", "CAT")
EST_LOCK = threading.Lock()


def ft_closes(asset, start):
    """Clôtures en euros [(date, cours)] d'un actif sur FT, ou [] si aucune page sûre. Le cours actuel sert de contrôle :
    une page dont la dernière clôture s'en écarte trop est celle d'un autre titre. Devise convertie au taux du jour."""
    paths, tol = [asset["ticker"][3:]] if (asset["ticker"] or "").startswith("ft:") else [], 0.1
    if not paths:
        try:
            paths = [fetch_ft(asset)[1][3:]]
        except Exception:  # action d'une place écartée pour le cours du jour : la clôture suffit ici à la reconnaître
            try:
                paths, tol = [p for p in ft_candidates(asset["isin"]) if p.startswith("equities/")][:4], 0.04
            except Exception:
                return []
    for path in paths:
        try:
            page = html_unescape(http_get(FT + path.replace("/summary?", "/historical?").replace(" ", "%20")))
            m = re.search(r'"symbol":"(\d+)"', page) or re.search(r"xid[^0-9]{1,12}(\d{4,})", page)
            cur = re.search(r"Price \(([A-Za-z]{3})\)", page)
            if not m or not cur:
                continue
            k = fx_to_eur(cur.group(1))
            rows = [(d, p * k) for d, p in ft_history(m.group(1), start, today())]
            if rows and abs(rows[-1][1] / asset["price"] - 1) <= tol:
                return rows
        except Exception:
            continue
    return []


def past_closes(asset, start):
    """Clôtures passées en euros, simulées en mode démonstration."""
    if MOCK:
        h = mock_history(start, today())
        return [(d, asset["price"] * x / h[-1][1]) for d, x in h]
    return ft_closes(asset, start)


def step_at(rows, d):
    """Dernière valeur connue à la date d ; avant la première, la première."""
    return rows[max(0, bisect.bisect_right(rows, (d, float("inf"))) - 1)][1]


def linear_at(points, d):
    """Interpolation linéaire entre des points datés ; constante au-delà des extrémités."""
    if d <= points[0][0]:
        return points[0][1]
    for (a, x), (b, y) in zip(points, points[1:]):
        if d <= b:
            return x + (y - x) * (D(d) - D(a)).days / max(1, (D(b) - D(a)).days)
    return points[-1][1]


def rebuild_account(flows, positions, cash, plan, dates):
    """[(date, valeur, part sur de vrais cours)] d'un compte, d'après ses versements [(date, montant)] et sa composition actuelle.

    positions : [(quantité, clôtures ou [], points saisis [(date, cours)])]. Chaque versement est supposé avoir acheté
    toutes les lignes actuelles, dans les mêmes proportions : les arbitrages passés sont inconnus.
    plan : [(part, clôtures ou [])], répartition des versements récurrents d'un compte dont les lignes ne sont pas saisies ;
    le résultat est ramené à la valeur actuelle du compte (cash)."""
    total, first, last = sum(e for _, e in flows), flows[0][0], dates[-1]
    def paid(d):
        return sum(e for x, e in flows if x <= d)
    def frac(d):
        return paid(d) / total if total > 0 else 1.0
    def held(closes, d):  # part de la quantité actuelle déjà acquise
        den = sum(e / step_at(closes, x) for x, e in flows)
        return sum(e / step_at(closes, x) for x, e in flows if x <= d) / den if den > 0 else frac(d)
    out = []
    if positions:
        for d in dates:
            real = sum(q * held(c, d) * step_at(c, d) for q, c, _ in positions if c)
            v = real + sum(q * frac(d) * linear_at(pts, d) for q, c, pts in positions if not c) + cash * frac(d)
            out.append((d, max(0.0, v), real / v if v > 0 else 0.0))
        return out
    if plan and total > 0:
        def sim(d):
            real = sum(w * e * step_at(c, d) / step_at(c, x) for w, c in plan if c for x, e in flows if x <= d)
            return real, real + sum(w for w, c in plan if not c) * paid(d)
        k = cash / sim(last)[1] if sim(last)[1] > 0 else 1.0
        return [(d, max(0.0, sim(d)[1] * k), sim(d)[0] / sim(d)[1] if sim(d)[1] else 0.0) for d in dates]
    # valeur seule : l'écart entre valeur et versements est réparti régulièrement
    return [(d, max(0.0, paid(d) + (cash - total) * linear_at([(first, 0.0), (last, 1.0)], d)), 0.0) for d in dates]


def estimate_history(conn):
    """Reconstitue la valeur passée des comptes, jusqu'à leur premier relevé réel. Remplace l'estimation précédente.
    Aucune écriture n'est en cours pendant les requêtes réseau."""
    if not EST_LOCK.acquire(blocking=False):
        raise ValueError("une reconstitution est déjà en cours")
    try:
        t, accts = today(), []
        for a in conn.execute("SELECT * FROM accounts WHERE closed IS NULL").fetchall():  # clôturé : lignes perdues, rien à estimer
            fl = [(r["date"][:10], r["amount"]) for r in conn.execute("SELECT date, amount FROM flows WHERE account=? AND date<=? ORDER BY date", (a["id"], t))]
            if fl and a["kind"] not in CASH_KINDS:
                accts.append((dict(a), fl))
        if not accts:
            raise ValueError("aucun versement daté : rien à reconstituer")
        assets = {}
        for r in conn.execute("SELECT * FROM assets").fetchall():
            lp = latest_price(conn, r["id"])
            if lp and lp[0] > 0:
                assets[r["id"]] = dict(r, price=lp[0])
        jobs, plans = {}, {}
        for a, fl in accts:
            ids = [r["asset"] for r in conn.execute("SELECT asset FROM positions WHERE account=? AND qty>0", (a["id"],))]
            if not ids:  # lignes non saisies : la répartition des versements récurrents, si elle est connue
                for r in conn.execute("SELECT alloc FROM recurring WHERE account=? AND active=1", (a["id"],)):
                    try:
                        parts = [(p["asset"], float(p["pct"])) for p in json.loads(r["alloc"])]
                        s = sum(w for _, w in parts)
                        plans[a["id"]] = [(i, w / s) for i, w in parts]
                    except (TypeError, ValueError, KeyError, ZeroDivisionError):
                        continue
                ids = [i for i, _ in plans.get(a["id"], [])]
            for i in ids:
                if i in assets:
                    jobs[i] = min(jobs.get(i, fl[0][0]), fl[0][0])
        auto = [i for i in jobs if assets[i]["source"] == "auto" and assets[i]["isin"]]
        def closes(i):
            return past_closes(assets[i], (D(jobs[i]) - dt.timedelta(days=10)).isoformat())
        with ThreadPoolExecutor(4) as ex:
            hist = dict(zip(auto, ex.map(closes, auto)))
        rows, eve = [], (D(t) - dt.timedelta(days=1)).isoformat()
        for a, fl in accts:
            first_real = conn.execute("SELECT MIN(date) d FROM account_history WHERE account=? AND est=0 AND date<?", (a["id"], t)).fetchone()["d"]
            end = (D(first_real) - dt.timedelta(days=1)).isoformat() if first_real else eve
            if fl[0][0] > end:
                continue
            grid, d = {x for x, _ in fl if x <= end} | {end}, D(fl[0][0])
            grid |= {e for e in ((D(x) - dt.timedelta(days=1)).isoformat() for x in grid) if e >= fl[0][0]}  # palier net
            d += dt.timedelta(days=(4 - d.weekday()) % 7)
            while d.isoformat() <= end:  # chaque vendredi, chaque jour de versement et sa veille
                grid.add(d.isoformat())
                d += dt.timedelta(days=7)
            if fl[0][0] > min(x[0][0] for _, x in accts):  # compte ouvert en cours de route : à zéro la veille
                rows.append(((D(fl[0][0]) - dt.timedelta(days=1)).isoformat(), a["id"], 0.0, 1, 0.0))
            pos = []
            for p in conn.execute("SELECT * FROM positions WHERE account=? AND qty>0", (a["id"],)).fetchall():
                if p["asset"] not in assets:
                    continue
                known = [(r["date"], r["price"]) for r in conn.execute("SELECT date, price FROM prices WHERE asset=? AND price>0 ORDER BY date", (p["asset"],))]
                if p["avg_cost"] and fl[0][0] < known[0][0]:
                    known.insert(0, (fl[0][0], p["avg_cost"]))
                pos.append((p["qty"], hist.get(p["asset"]) or [], known))
            plan = [(w, hist.get(i) or []) for i, w in plans.get(a["id"], [])]
            dates = sorted(grid | {t})
            rows += [(d, a["id"], round(v, 2), 1, round(m, 4)) for d, v, m in rebuild_account(fl, pos, a["cash"] or 0.0, plan, dates) if d <= end]
        missing = sorted(assets[i]["name"] for i in auto if not hist.get(i))
        info = dict(at=t, missing=missing)
        conn.execute("DELETE FROM account_history WHERE est=1 AND account NOT IN (SELECT id FROM accounts WHERE closed IS NOT NULL)")
        conn.executemany("INSERT OR IGNORE INTO account_history VALUES(?,?,?,?,?)", rows)
        conn.execute("INSERT OR REPLACE INTO meta VALUES('estimate',?)", (json.dumps(info, ensure_ascii=False),))
        conn.execute("DELETE FROM meta WHERE key='trous'")  # effacées ci-dessus avec le reste : à refaire
        conn.commit()
        snapshot(conn)
        bridge_gaps(conn)
        return info
    finally:
        EST_LOCK.release()


GAP_DAYS = 7  # au-delà de cet écart entre deux photos, les jours manquants sont estimés
GAP_TRIES = 3  # actualisations sans aucun cours passé avant de renoncer à une période


def photo_gaps(conn):
    """[(photo d'avant, photo d'après)] des périodes de plus de GAP_DAYS jours sans photo."""
    days = [r["date"] for r in conn.execute("SELECT date FROM snapshots ORDER BY date")]
    return [(a, b) for a, b in zip(days, days[1:]) if (D(b) - D(a)).days > GAP_DAYS]


def gaps_tried(conn):
    m = conn.execute("SELECT value FROM meta WHERE key='trous'").fetchone()
    return json.loads(m["value"]) if m else {}


def gap_dates(d0, d1, flows):
    """Jours à estimer entre deux photos : jours ouvrés (vendredis au-delà de trois mois), jours de versement et leur veille."""
    a, b = D(d0), D(d1)
    days = [a + dt.timedelta(days=i) for i in range(1, (b - a).days)]
    keep = {d.isoformat() for d in days if (d.weekday() == 4 if len(days) > 92 else d.weekday() < 5)}
    for x, _ in flows:
        keep |= {x, (D(x) - dt.timedelta(days=1)).isoformat()}
    return sorted(x for x in keep if d0 < x < d1)


def bridge_account(v0, v1, d0, d1, flows, positions, cash, dates):
    """[(date, valeur, part sur de vrais cours)] d'un compte entre deux photos de valeurs v0 et v1.

    positions : comme pour rebuild_account. Le compte suit les cours de sa composition actuelle et ses mouvements datés ;
    l'écart avec la première photo (arbitrage, revenu versé, relevé) est réparti régulièrement : les deux photos sont respectées."""
    flows = [(x, e) for x, e in flows if d0 < x <= d1]
    def worth(d):
        real = sum(q * step_at(c, d) for q, c, _ in positions if c)
        return real, real + sum(q * linear_at(pts, d) for q, c, pts in positions if not c) + cash
    end = worth(d1)[1]
    def growth(d):
        return worth(d)[1] / end if end > 0 and worth(d)[1] > 0 else 1.0
    def raw(d):
        return growth(d) * (v1 - sum(e / growth(x) for x, e in flows if x > d))
    gap = v0 - raw(d0)
    return [(d, max(0.0, raw(d) + gap * (D(d1) - D(d)).days / (D(d1) - D(d0)).days), worth(d)[0] / worth(d)[1] if worth(d)[1] > 0 else 0.0) for d in dates]


def bridge_gaps(conn, log=_nolog):
    """Estime la valeur des comptes pendant les périodes sans photo (est = 1), d'après les cours passés. Les photos ne changent pas.
    Une période close n'est estimée qu'une fois ; celle qui finit aujourd'hui l'est de nouveau, sa photo pouvant encore changer.
    Aucune écriture n'est en cours pendant les requêtes réseau. Appelée sous EST_LOCK."""
    tried, todo = gaps_tried(conn), []
    for d0, d1 in photo_gaps(conn):
        if tried.get(d0 + " " + d1, 0) >= GAP_TRIES:
            continue
        ends = {}
        for r in conn.execute("SELECT h.* FROM account_history h JOIN accounts a ON a.id=h.account WHERE h.est=0 AND h.date IN (?,?) AND a.closed IS NULL", (d0, d1)):
            ends.setdefault(r["account"], {})[r["date"]] = r["value"]
        ends = {k: v for k, v in ends.items() if len(v) == 2}
        if ends:
            todo.append((d0, d1, ends))
    if not todo:
        return 0
    held, assets = {}, {}
    for acct in {k for *_, ends in todo for k in ends}:
        held[acct] = [(r["asset"], r["qty"]) for r in conn.execute("SELECT asset, qty FROM positions WHERE account=? AND qty>0", (acct,))]
        for i, _ in held[acct]:
            lp = latest_price(conn, i)
            if lp and lp[0] > 0:
                assets[i] = dict(conn.execute("SELECT * FROM assets WHERE id=?", (i,)).fetchone(), price=lp[0])
    auto, start = [i for i, a in assets.items() if a["source"] == "auto" and a["isin"]], (D(todo[0][0]) - dt.timedelta(days=10)).isoformat()
    with ThreadPoolExecutor(4) as ex:
        closes = dict(zip(auto, ex.map(lambda i: past_closes(assets[i], start), auto)))
    n = 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for d0, d1, ends in todo:
            # cours utiles à cette période : ceux qui commencent avant elle
            ok = {i: c for i, c in closes.items() if c and c[0][0] <= d0}
            key, used = d0 + " " + d1, any(i in ok for k in ends for i, _ in held[k])
            if not used:
                tried[key] = tried.get(key, 0) + 1
                continue
            flows = {k: [(r["date"][:10], r["amount"]) for r in conn.execute("SELECT date, amount FROM flows WHERE account=? ORDER BY date", (k,))] for k in ends}
            dates = gap_dates(d0, d1, [f for fl in flows.values() for f in fl])
            conn.execute("DELETE FROM account_history WHERE est=1 AND date>? AND date<?", (d0, d1))
            for k, v in ends.items():
                pos = [(q, ok.get(i) or [], [(r["date"], r["price"]) for r in conn.execute("SELECT date, price FROM prices WHERE asset=? AND price>0 ORDER BY date", (i,))])
                       for i, q in held[k] if i in assets]
                cash = conn.execute("SELECT cash FROM accounts WHERE id=?", (k,)).fetchone()["cash"] or 0.0
                conn.executemany("INSERT OR IGNORE INTO account_history VALUES(?,?,?,1,?)",
                                 [(d, k, round(x, 2), round(m, 4)) for d, x, m in bridge_account(v[d0], v[d1], d0, d1, flows[k], pos, cash, dates)])
            if d1 < today():
                tried[key] = GAP_TRIES
            n += 1
            log("Cairn non ouvert du %s au %s : valeurs estimées d'après les cours passés" % (fr_date(d0), fr_date(d1)), "ok")
        conn.execute("INSERT OR REPLACE INTO meta VALUES('trous',?)", (json.dumps(tried),))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return n


def with_gaps(conn, photos, accounts):
    """Photos du patrimoine, complétées des jours estimés entre deux photos (est = 1). Ce qui n'est pas estimé compte par
    compte (livrets, espèces, compte ouvert entre-temps) passe d'une photo à l'autre en ligne droite."""
    by_id = {a["id"]: a for a in accounts}
    real, est = {}, {}
    for r in conn.execute("SELECT date, account, value, est FROM account_history"):
        (est if r["est"] else real).setdefault(r["date"], {})[r["account"]] = r["value"]
    days, out = sorted(est), []
    for i, p in enumerate(photos):
        out.append(dict(p, est=0))
        if i == len(photos) - 1:
            break
        s, a, b = photos[i + 1], real.get(p["date"], {}), real.get(photos[i + 1]["date"], {})
        for d in days[bisect.bisect_right(days, p["date"]):bisect.bisect_left(days, s["date"])]:
            now = {k: v for k, v in est[d].items() if k in a and k in b and k in by_id}
            if not now:
                continue
            f = (D(d) - D(p["date"])).days / (D(s["date"]) - D(p["date"])).days
            own = [k for k in now if by_id[k]["track_perf"] and by_id[k]["gain"] is not None]
            def value(col, ids):  # comptes estimés, et le reste en ligne droite
                if p[col] is None or s[col] is None:
                    return None
                x, y = p[col] - sum(a[k] for k in ids), s[col] - sum(b[k] for k in ids)
                return round(sum(now[k] for k in ids) + x + (y - x) * f, 2)
            put = sum(m["amount"] for c in accounts if c["track_perf"] and c["gain"] is not None for m in c["flows"] if p["date"] < m["date"][:10] <= d)
            out.append(dict(date=d, total=value("total", list(now)), tracked_value=value("tracked_value", own),
                            tracked_invested=None if p["tracked_invested"] is None else p["tracked_invested"] + put, est=1))
    return out


def clear_estimate(conn):
    # les périodes sans photo déjà connues ne seront pas estimées de nouveau
    conn.execute("INSERT OR REPLACE INTO meta VALUES('trous',?)", (json.dumps({a + " " + b: GAP_TRIES for a, b in photo_gaps(conn)}),))
    conn.execute("DELETE FROM account_history WHERE est=1")
    conn.execute("DELETE FROM meta WHERE key='estimate'")
    conn.commit()


def evolution(conn, accounts):
    """Valeur et versements des comptes de placement dans le temps, au total et par enveloppe."""
    accs = {a["id"]: a for a in accounts if a["kind"] not in CASH_KINDS}
    by_date, last_est, ended = {}, {}, {}
    for r in conn.execute("SELECT * FROM account_history ORDER BY date").fetchall():
        if r["account"] in accs:
            end = accs[r["account"]].get("closed")
            if end:  # clôturé : à zéro dès ce jour-là, même si des photos ont été prises entre-temps
                ended[r["account"]] = dict(date=end, account=r["account"], value=0.0, est=0, market=None)
                if r["date"] >= end:
                    continue
            by_date.setdefault(r["date"], []).append(r)
            if r["est"]:
                last_est[r["account"]] = r
    for r in ended.values():
        by_date.setdefault(r["date"], []).append(r)
    cur, points = {}, []
    for d in sorted(by_date):
        cur.update((r["account"], r) for r in by_date[d])  # un compte sans valeur ce jour-là garde la précédente
        kinds = {}
        for i, r in cur.items():
            kinds[accs[i]["kind"]] = kinds.get(accs[i]["kind"], 0.0) + r["value"]
        points.append(dict(date=d, est=any(r["est"] for r in cur.values()), value=sum(kinds.values()), kinds=kinds,
                           invested=sum(f["amount"] for i in cur for f in accs[i]["flows"] if f["date"][:10] <= d),
                           paid=sum(x["amount"] for i in cur for x in accs[i]["incomes"] if x["dest"] == "out" and x["date"] <= d)))
    # tous les points de la dernière année ; plus loin, 300 au plus
    old = sum(p["date"] < (D(today()) - dt.timedelta(days=370)).isoformat() for p in points)
    keep = max(1, math.ceil(old / 300))
    soft = {}
    for i, r in last_est.items():
        s = soft.setdefault(accs[i]["kind"], [0.0, 0.0])
        s[0] += r["value"] * (r["market"] or 0)
        s[1] += r["value"]
    m = conn.execute("SELECT value FROM meta WHERE key='estimate'").fetchone()
    return dict(points=[p for i, p in enumerate(points) if i >= old or i % keep == 0],
                soft=sorted(k for k, (x, y) in soft.items() if y > 0 and x / y < 0.5), info=json.loads(m["value"]) if m else None)


def month_change(hist, t, total, tv, ti, flows, paid):
    """Variation sur 30 jours environ, depuis la photo la plus proche : ce qui a été versé, ce que les placements ont gagné,
    et le reste (livrets, comptes non suivis). Sans photo assez ancienne : None.
    flows et paid : (date, montant) des comptes suivis, versements positifs, et revenus versés hors des comptes.
    split vaut None quand le versé a changé d'une façon que les mouvements datés n'expliquent pas (mouvement corrigé ou
    antidaté, compte complété) : la hausse ne viendrait pas des marchés."""
    lim = (D(t) - dt.timedelta(days=30)).isoformat()
    old = next((h for h in reversed(hist) if h["date"] <= lim), None)
    if not old and hist and (D(hist[0]["date"]) - D(lim)).days <= 10:
        old = hist[0]
    if not old:
        return None
    out = dict(date=old["date"], delta=total - old["total"], split=None)
    if old["tracked_value"] is None or old["tracked_invested"] is None:
        return out
    since = D(old["date"])
    put = sum(a for d, a in flows if d > since)
    if abs(ti - old["tracked_invested"] - put) < 1:
        gone, dv = sum(a for d, a in paid if d > since), tv - old["tracked_value"]
        out["split"] = dict(deposits=put, gain=dv + gone - put, paid_out=gone, other=out["delta"] - dv)
    return out


YEAR_END_DAYS = 15  # une valeur relevée à moins de 15 jours du 31 décembre en tient lieu, mouvements entre les deux corrigés


def yearly(conn, accounts):
    """Bilan par année civile, de la plus récente à la plus ancienne, sur les comptes dont la performance est suivie.
    gain = valeur de fin - valeur de début - versements nets + revenus sortis du compte ; None si l'une des valeurs est inconnue.
    since : gain cumulé depuis l'ouverture, donné quand seule la valeur de début manque. rate : gain rapporté au capital moyen placé.
    est : une des valeurs est reconstituée. Les revenus comptent tous les comptes, suivis ou non."""
    t = D(today())
    hist = {}
    for r in conn.execute("SELECT date, account, value, est FROM account_history ORDER BY date").fetchall():
        hist.setdefault(r["account"], []).append(r)
    tracked = {a["id"] for a in accounts if a["track_perf"] and a["gain"] is not None and a["kind"] not in CASH_KINDS and a["flows"]}

    def value(a, day):
        """(valeur, estimée) à la fin de day, None si elle est inconnue."""
        iso = day.isoformat()
        if min(f["date"][:10] for f in a["flows"]) > iso or (a["closed"] and a["closed"] <= iso):
            return 0.0, False
        if day >= t:
            return a["value"], False
        near = [r for r in hist.get(a["id"], []) if abs((D(r["date"]) - day).days) <= YEAR_END_DAYS and not (a["closed"] and r["date"] >= a["closed"])]
        r = next((r for r in reversed(near) if r["date"] <= iso), None) or next((r for r in near if r["date"] > iso), None)
        if not r:
            return None
        lo, hi = sorted((r["date"], iso))
        moved = sum(f["amount"] for f in a["flows"] if lo < f["date"][:10] <= hi)
        return r["value"] + (moved if r["date"] <= iso else -moved), bool(r["est"])

    dates = [f["date"][:10] for a in accounts if a["id"] in tracked for f in a["flows"]] + [r["date"] for a in accounts for r in a["incomes"]]
    out = []
    for y in range(t.year, int(min(dates)[:4]) - 1 if dates else t.year, -1):
        start, end = dt.date(y - 1, 12, 31), min(dt.date(y, 12, 31), t)
        days, rows = (end - start).days, []
        for a in accounts:
            here = [r for r in a["incomes"] if start.isoformat() < r["date"] <= end.isoformat()]
            row = dict(id=a["id"], name=a["name"], tracked=a["id"] in tracked, income=sum(r["amount"] for r in here), deposits=0.0, withdrawals=0.0,
                       start=None, end=None, gain=None, since=None, est=False)
            if row["tracked"]:
                fl = [(D(f["date"]), f["amount"]) for f in a["flows"]]
                now = [(d, x) for d, x in fl if start < d <= end]
                v0, v1 = value(a, start), value(a, end)
                paid = sum(r["amount"] for r in here if r["dest"] == "out")
                row.update(deposits=sum(x for d, x in now if x > 0), withdrawals=-sum(x for d, x in now if x < 0),
                           start=v0 and v0[0], end=v1 and v1[0], est=bool((v0 and v0[1]) or (v1 and v1[1])),
                           base=v0 and v0[0] + sum(x * (end - d).days / days for d, x in now))
                if v0 and v1:
                    row["gain"] = v1[0] - v0[0] - sum(x for d, x in now) + paid
                elif v1:
                    row["since"] = v1[0] - sum(x for d, x in fl if d <= end) + sum(r["amount"] for r in a["incomes"] if r["dest"] == "out" and D(r["date"]) <= end)
                if not (now or here or row["start"] or row["end"] or min(d for d, x in fl) <= end and not (a["closed"] and D(a["closed"]) <= start)):
                    continue
            elif not here:
                continue
            rows.append(row)
        if not any(r[k] for r in rows for k in ("deposits", "withdrawals", "income", "start", "end")):
            continue  # rien de connu cette année-là
        mine = [r for r in rows if r["tracked"]]
        full = lambda k: sum(r[k] for r in mine) if mine and all(r[k] is not None for r in mine) else None
        gain, base = full("gain"), full("base")
        out.append(dict(year=y, partial=end < dt.date(y, 12, 31), deposits=sum(r["deposits"] for r in mine), withdrawals=sum(r["withdrawals"] for r in mine),
                        income=sum(r["income"] for r in rows), start=full("start"), end=full("end"), gain=gain,
                        since=sum(r["gain"] if r["since"] is None and r["start"] == 0 else r["since"] or 0.0 for r in mine) if gain is None and full("end") is not None else None,
                        rate=gain / base if gain is not None and base and base > 1 else None, est=any(r["est"] for r in mine),
                        accounts=[{k: v for k, v in r.items() if k != "base"} for r in sorted(rows, key=lambda r: -(r["end"] or 0))]))
    return out


def snapshot(conn, log=_nolog):
    o = build(conn)
    conn.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)", (today(), o["total"], o["tracked_value"], o["tracked_invested"]))
    conn.execute("DELETE FROM account_history WHERE date=?", (today(),))
    conn.executemany("INSERT INTO account_history VALUES(?,?,?,0,NULL)",
                     [(today(), a["id"], round(a["value"], 2)) for a in o["accounts"] if a["kind"] not in CASH_KINDS and a["flows"]])
    conn.commit()
    log("Patrimoine du %s : %s" % (today(), fmt_eur(o["total"])), "ok")


# ---------------------------------------------------------------- opérations
def num(x):
    """Nombre saisi à la française (« 1 250,50 »). L'erreur est affichée telle quelle dans l'interface."""
    txt = re.sub(r"\s", "", str("" if x is None else x)).replace(",", ".")
    if not txt:
        raise ValueError("nombre à renseigner")
    try:
        v = float(txt)
    except ValueError:
        v = math.nan
    if not math.isfinite(v):
        raise ValueError("« %s » n'est pas un nombre : écris par exemple 1250,50" % str(x).strip())
    return v


class Ambiguous(ValueError):
    """Montant qui peut se lire de deux façons."""


def money(x):
    """Montant en euros : « 1.250 » vaut 1 250 pour qui sépare les milliers par un point, 1,25 pour les autres. On demande."""
    s = re.sub(r"\s", "", x) if isinstance(x, str) else ""
    if re.fullmatch(r"[-−+]?[1-9]\d{0,2}(\.\d{3})+", s):
        whole = s.replace(".", "")
        raise Ambiguous("« %s » est ambigu : écris %s" % (s, whole if s.count(".") > 1 else "%s ou %s" % (whole, s.replace(".", ","))))
    return num(x)


def mark_statement(conn, acct, asset, date):
    """Date du dernier relevé d'un solde (asset vide : les liquidités). Le cours, commun à tous les comptes qui
    détiennent l'actif, ne dit pas lequel a été relevé."""
    conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("releve:%s:%s" % (acct, asset or ""), date))


def save_valuations(conn, d):
    """Page Relevés : plusieurs valeurs d'un coup, toutes à la même date. Chaque ligne donne le cours d'un actif ('price'),
    ou le solde en euros d'une position ('balance') ou des liquidités ('cash') d'un compte."""
    date, rows = _date(d, "date", "date des relevés", True), d.get("rows") or []
    if date > today():
        raise ValueError("la date des relevés est dans le futur")
    if not rows:
        raise ValueError("aucune valeur saisie")
    for r in rows:
        kind, acct, asset = r.get("kind"), r.get("account"), r.get("asset")
        s = conn.execute("SELECT name FROM assets WHERE id=?", (asset,)).fetchone()
        a = conn.execute("SELECT name, track_perf FROM accounts WHERE id=? AND closed IS NULL", (acct,)).fetchone()
        if kind not in ("price", "balance", "cash") or (kind != "cash" and not s) or (kind != "price" and not a):
            raise ValueError("actif ou compte introuvable : recharge la page")
        name = a["name"] if kind == "cash" else s["name"]
        try:
            v = money(r.get("value"))
        except ValueError as e:
            raise ValueError("%s : %s" % (name, e))
        if v < 0 or (v == 0 and kind == "price"):
            raise ValueError("%s : valeur invalide" % name)
        if kind == "price":
            conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (asset, date, v, "relevé"))
            continue
        last = conn.execute("SELECT value FROM meta WHERE key=?", ("releve:%s:%s" % (acct, asset if kind == "balance" else ""),)).fetchone()
        if last and date < last["value"]:
            raise ValueError("%s : un solde plus récent est déjà enregistré" % name)
        if kind == "cash":
            conn.execute("UPDATE accounts SET cash=? WHERE id=?", (v, acct))
            mark_statement(conn, acct, None, date)
            continue
        p = conn.execute("SELECT qty, avg_cost FROM positions WHERE account=? AND asset=?", (acct, asset)).fetchone()
        lp = latest_price(conn, asset)
        if not p or not lp or not lp[0]:
            raise ValueError("%s : position introuvable, recharge la page" % name)
        q, ac = v / lp[0], p["avg_cost"]
        if ac and q and a["track_perf"]:  # des intérêts, pas un achat : le prix payé ne change pas
            ac = ac * p["qty"] / q
        conn.execute("UPDATE positions SET qty=?, avg_cost=? WHERE account=? AND asset=?", (q, ac, acct, asset))
        mark_statement(conn, acct, asset, date)


def recurring_fields(d):
    """Champs saisis d'un versement récurrent, vérifiés : un texte à la place d'un montant fausserait tous les totaux."""
    out = {k: d[k] for k in ("alloc", "active") if k in d}
    if "amount" in d:
        out["amount"] = _pos(d, "amount", "montant", required=True)
    if "day" in d:
        day = _pos(d, "day", "jour du mois", required=True)
        if day != int(day) or day > 31:
            raise FieldError("day", "jour du mois", "un jour entre 1 et 31")
        out["day"] = int(day)
    if "next_due" in d:
        try:
            out["next_due"] = dt.date.fromisoformat(d["next_due"] or "").isoformat()
        except (TypeError, ValueError):
            raise FieldError("next_due", "prochain versement", "date à renseigner")
    if "end" in d:
        out["end"] = d["end"] or None
    return out


def check_terms(raw):
    """Refuse une condition illisible, que parse_terms remplacerait sans le dire par sa valeur par défaut. Un champ vide reste permis."""
    for k in TERMS_NUM:
        if raw.get(k) in (None, ""):
            continue
        if k in TERMS_SIGNED:
            try:
                num(raw[k])
            except ValueError:
                raise FieldError(k, TERMS_NAMES[k], "« %s » n'est pas un nombre" % str(raw[k]).strip()[:40])
        else:
            v = _pos(raw, k, TERMS_NAMES[k], required=k in ("nominal", "obs_every"))
            if k in ("obs_every", "fixed_coupons") and v != int(v):
                raise FieldError(k, TERMS_NAMES[k], "un nombre entier")
    for k in TERMS_DATES:
        if raw.get(k) and _bad_date(raw[k]):
            raise FieldError(k, TERMS_LABELS[k], "« %s » n'est pas une date" % str(raw[k]).strip()[:40])


def save_terms(conn, raw):
    """Conditions saisies -> JSON stocké. Un sous-jacent qui n'est pas un actif connu est un taux publié par la BCE
    (EURIBOR12M, EURIBOR6M, EURIBOR3M) ou un code d'indice SGX : l'actif correspondant est créé, à cours automatique."""
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("conditions illisibles")
    if isinstance(raw, dict):
        check_terms(raw)
    t = parse_terms(raw)
    if not t:
        return None
    u = t["underlying"]
    if u and not conn.execute("SELECT 1 FROM assets WHERE id=?", (u,)).fetchone():
        code = re.sub(r"^(sgx|ecb):", "", u, flags=re.I).strip().upper().replace(" ", "")
        if code in ECB_RATES:
            aid, name, cls, tk = "idx_" + code.lower(), ECB_RATES[code][1] + " (moyenne mensuelle BCE)", "Taux", "ecb:" + ECB_RATES[code][0]
            t["level_mode"] = "absolute"
        elif re.match(r"^[A-Z0-9]{2,20}$", code):
            aid, name, cls, tk = "idx_" + code.lower(), "Indice " + code, "Indice", "sgx:" + code
        else:
            raise FieldError("underlying", "sous-jacent", "« %s » est inconnu : écris EURIBOR12M, un code d'indice SGX ou l'identifiant d'un actif" % u[:40])
        conn.execute("INSERT OR IGNORE INTO assets(id,name,isin,cls,source,ticker,whole_units,note,last_status) "
                     "VALUES(?,?,'',?,'auto',?,0,'','')", (aid, name, cls, tk))
        t["underlying"] = aid
    return json.dumps(t, ensure_ascii=False)


# ---------------------------------------------------------------- annulation et sauvegardes automatiques
# Chaque opération enregistre dans la table 'undo' les seules valeurs qu'elle a changées : l'annuler ne touche pas aux
# cours et versements récurrents arrivés depuis. Les photos (snapshots) sont exclues : celle du jour est refaite.
UNDO_KEYS = {"accounts": ("id",), "assets": ("id",), "positions": ("account", "asset"), "prices": ("asset", "date"),
             "flows": ("id",), "incomes": ("id",), "recurring": ("id",), "properties": ("id",), "loans": ("id",), "meta": ("key",)}
UNDO_KEEP, BACKUP_KEEP = 50, 20
# colonnes que l'actualisation des cours réécrit d'elle-même : leur changement n'empêche pas d'annuler
UNDO_VOLATILE = {("assets", "last_status"), ("assets", "ticker"), ("assets", "fee_auto"), ("assets", "fee_date")}


def _db_state(conn):
    return {t: {tuple(r[k] for k in ks): dict(r) for r in conn.execute("SELECT * FROM %s" % t)} for t, ks in UNDO_KEYS.items()}


def _db_diff(a, b):
    """[table, clé, avant, après] par ligne changée ; avant ou après vaut None pour une ligne ajoutée ou supprimée,
    et ne contient que les colonnes changées pour une ligne modifiée."""
    out = []
    for t in UNDO_KEYS:
        for k in list(a[t]) + [k for k in b[t] if k not in a[t]]:
            x, y = a[t].get(k), b[t].get(k)
            if x != y:
                if x and y:
                    cols = [c for c in x if x[c] != y[c]]
                    x, y = {c: x[c] for c in cols}, {c: y[c] for c in cols}
                out.append([t, list(k), x, y])
    return out


def backup_db(conn):
    """Copie la base telle qu'enregistrée (sans l'opération en cours) dans 'sauvegardes', à côté d'elle ; garde les dernières."""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    if not path:
        return  # base en mémoire
    d = os.path.join(os.path.dirname(path), "sauvegardes")
    os.makedirs(d, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    dst = os.path.join(d, "%s-%s.db" % (base, dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")))
    a, b = sqlite3.connect(path), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    shutil.copymode(path, dst)
    for f in backup_files(path)[:-BACKUP_KEEP]:
        os.remove(os.path.join(d, f))


def backup_files(path):
    """Copies automatiques de la base path, de la plus ancienne à la plus récente."""
    d, base = os.path.join(os.path.dirname(path), "sauvegardes"), os.path.splitext(os.path.basename(path))[0]
    return sorted(f for f in (os.listdir(d) if os.path.isdir(d) else []) if re.match(re.escape(base) + r"-\d{8}-\d{6}-\d{6}\.db$", f))


def open_copy(name):
    """Une copie automatique, chargée en mémoire et mise à niveau : le fichier n'est pas modifié."""
    if name not in backup_files(DB):  # seulement un nom de la liste, jamais un chemin
        raise ValueError("copie introuvable : elle a peut-être été remplacée par une plus récente")
    src = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.join(os.path.dirname(DB), "sauvegardes", name)), uri=True)
    mem = sqlite3.connect(":memory:")
    try:
        src.backup(mem)
    finally:
        src.close()
    return prepare(mem)


def list_copies():
    """Copies automatiques, de la plus récente à la plus ancienne, avec la dernière opération que chacune contient."""
    out = []
    for f in reversed(backup_files(DB)):
        row = dict(name=f, at=dt.datetime.strptime(f[-25:-10], "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M"), last=None, accounts=None)
        try:
            c = open_copy(f)
            try:
                u = last_undo(c)
                row.update(last=u and u["label"], accounts=c.execute("SELECT COUNT(*) c FROM accounts WHERE closed IS NULL").fetchone()["c"])
            finally:
                c.close()
        except (sqlite3.Error, ValueError):
            row["accounts"] = None  # illisible : listée, sans détail
        out.append(row)
    return out


def summary_of(conn):
    """De quoi reconnaître une base avant de la restaurer."""
    o = build(conn)
    return dict(accounts=len(o["accounts"]), closed=len(o["closed"]), total=o["wealth"]["net"], flows=sum(len(a["flows"]) for a in o["accounts"] + o["closed"]),
                last=max([h["date"] for h in o["history"]] or [""]) or None)


def restore(d):
    """Remplace toute la base par une copie automatique (d["copy"]) ou par un export déchiffré (d["data"]).
    La nouvelle base est d'abord construite et vérifiée en mémoire, puis l'actuelle est copiée dans « sauvegardes ».
    d["dry"] : ne remplace rien, rend seulement les deux résumés à comparer."""
    if d.get("copy"):
        mem = open_copy(d["copy"])
    else:
        mem = load_file(d.get("data"))
    conn = connect()
    try:
        try:
            new = summary_of(mem)
        except Exception as e:
            raise ValueError("ces données ne peuvent pas être relues (%s) : rien n'a été changé" % e)
        out = dict(new=new, current=summary_of(conn))
        if d.get("dry"):
            return out
        with JOB_LOCK:  # aucune actualisation ne peut démarrer pendant le remplacement
            if JOB["running"]:
                raise ValueError("une actualisation est en cours : attends qu'elle se termine")
            backup_db(conn)
            mem.backup(conn)
        snapshot(conn)
        return out
    finally:
        mem.close()
        conn.close()


def op_label(conn, d):
    """Libellé d'une opération pour l'annulation, d'après la base avant l'opération."""
    def name(table, i):
        r = conn.execute("SELECT name FROM %s WHERE id=?" % table, (i,)).fetchone()
        return r["name"] if r else str(i)
    t = d["type"]
    if t in ("deposit", "withdrawal", "income"):
        what = {"deposit": "versement", "withdrawal": "retrait", "income": "revenu"}[t]
        return "%s de %s, %s" % (what, fmt_eur(abs(num(d["amount"]))), name("accounts", d["account"]))
    if t in ("closeaccount", "reopenaccount"):
        return "%s du compte %s" % ("clôture" if t == "closeaccount" else "réouverture", name("accounts", d["account"]))
    if t == "deleteaccount":
        return "suppression du compte " + name("accounts", d["account"])
    if t == "deleteasset":
        return "suppression de l'actif " + name("assets", d["asset"])
    if t == "deleteprice":
        return "suppression du cours de %s du %s" % (name("assets", d["asset"]), fr_date(d["date"]))
    if t in ("editflow", "editincome"):
        r = conn.execute("SELECT account, amount FROM %s WHERE id=?" % ("flows" if t == "editflow" else "incomes"), (d["id"],)).fetchone()
        what = "revenu" if t == "editincome" else "retrait" if r and r["amount"] < 0 else "versement"
        return "modification du %s de %s, %s" % (what, fmt_eur(abs(r["amount"])), name("accounts", r["account"])) if r else "modification du " + what
    if t == "deleteincome":
        r = conn.execute("SELECT account, amount FROM incomes WHERE id=?", (d["id"],)).fetchone()
        return "suppression du revenu de %s, %s" % (fmt_eur(r["amount"]), name("accounts", r["account"])) if r else "suppression du revenu"
    if t in ("setprice", "acceptprice"):
        return "cours de %s : %s" % (name("assets", d["asset"]), fmt_eur(num(d["price"])))
    if t == "statement":
        return "relevé, " + name("accounts", d["account"])
    if t == "valuations":
        n = len(d["rows"])
        return "%d relevé%s" % (n, "s" if n > 1 else "")
    if t == "editaccount":
        return "réglages du compte " + name("accounts", d["account"])
    if t == "editasset":
        return "modification de " + name("assets", d["asset"])
    if t in ("addaccount", "addasset"):
        return "%s %s" % ("nouveau compte" if t == "addaccount" else "nouvel actif", d["name"])
    if t == "addrecurring":
        return "nouveau versement récurrent, " + name("accounts", d["account"])
    if t in ("deleteflow", "editrecurring", "deleterecurring"):
        r = conn.execute("SELECT account, amount FROM %s WHERE id=?" % ("flows" if t == "deleteflow" else "recurring"), (d["id"],)).fetchone()
        what = {"deleteflow": "suppression du versement", "editrecurring": "modification du versement récurrent",
                "deleterecurring": "suppression du versement récurrent"}[t]
        return "%s de %s, %s" % (what, fmt_eur(r["amount"]), name("accounts", r["account"])) if r else what
    if t in ("saveproperty", "saveloan"):
        what = "bien" if t == "saveproperty" else "crédit"
        return ("nouveau %s %s" if d.get("id") in (None, "") else "modification du %s %s") % (what, d["name"])
    if t in ("deleteproperty", "deleteloan"):
        return "suppression de " + name("properties" if t == "deleteproperty" else "loans", d["id"])
    if t == "settings":
        return "réglages : " + {"targets": "allocation", "projection": "projection", "tax": "fiscalité", "limits": "plafonds et garanties"}.get(d.get("key"), "")
    return t


def last_undo(conn):
    r = conn.execute("SELECT id, at, label FROM undo ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def undo_op(conn, uid):
    """Annule la dernière opération (uid : celle affichée, pour ne pas en annuler une autre). Refuse, sans rien modifier,
    si une valeur à rétablir a changé depuis (par exemple des parts achetées par un versement récurrent)."""
    u = conn.execute("SELECT * FROM undo ORDER BY id DESC LIMIT 1").fetchone()
    if not u or u["id"] != uid:
        raise ValueError("cette opération n'est plus la dernière : recharge la page")
    for t, key, old, new in json.loads(u["diff"]):
        where = " AND ".join("%s=?" % k for k in UNDO_KEYS[t])
        row = conn.execute("SELECT * FROM %s WHERE %s" % (t, where), key).fetchone()
        changed = (row is not None) if new is None else row is None or any(
            row[c] != v for c, v in new.items() if (t, c) not in UNDO_VOLATILE)
        if changed and t == "prices":
            continue  # un cours plus récent a remplacé celui de l'opération : on le garde
        if changed:
            raise ValueError("impossible d'annuler « %s » : des données qu'elle a modifiées ont changé depuis (versement récurrent, "
                             "par exemple). Corrige avec un relevé, ou reprends une copie du dossier « sauvegardes »" % u["label"])
        if old is None:
            conn.execute("DELETE FROM %s WHERE %s" % (t, where), key)
            if t == "assets":
                conn.execute("DELETE FROM prices WHERE asset=?", key)  # cours reçus depuis la création de l'actif
        elif new is None:
            conn.execute("INSERT INTO %s(%s) VALUES(%s)" % (t, ",".join(old), ",".join("?" * len(old))), list(old.values()))
        else:
            conn.execute("UPDATE %s SET %s WHERE %s" % (t, ",".join("%s=?" % c for c in old), where), list(old.values()) + key)
    conn.execute("DELETE FROM undo WHERE id=?", (uid,))
    return "Annulé : " + u["label"]


def do_op(conn, d):
    """Applique une opération en une seule transaction : tout est enregistré (avec de quoi l'annuler), ou rien."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")  # l'actualisation des cours n'écrit pas pendant ce temps
    try:
        if d["type"] == "undo":
            note = undo_op(conn, d.get("id"))
            backup_db(conn)
        else:
            before = _db_state(conn)
            try:
                label = op_label(conn, d)
            except (KeyError, TypeError, ValueError):
                label = str(d["type"])  # opération mal formée : apply_op donnera l'erreur
            note = apply_op(conn, d)
            diff = _db_diff(before, _db_state(conn))
            if diff:
                conn.execute("INSERT INTO undo(at,label,diff) VALUES(?,?,?)",
                             (dt.datetime.now().strftime("%Y-%m-%d %H:%M"), label, json.dumps(diff, ensure_ascii=False)))
                conn.execute("DELETE FROM undo WHERE id NOT IN (SELECT id FROM undo ORDER BY id DESC LIMIT ?)", (UNDO_KEEP,))
                if d["type"] != "settings":  # enregistrés à chaque champ : ils chasseraient les copies utiles
                    backup_db(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    snapshot(conn)
    return note


PREVIEW_OPS = ("deposit", "withdrawal", "income", "setprice", "statement")


def preview_op(conn, d):
    """Effet d'une opération avant de l'enregistrer : elle est appliquée pour de vrai, sur une copie de la base en mémoire.
    Le résultat est donc celui de l'enregistrement, et la base n'est ni modifiée ni verrouillée."""
    t = d.get("type")
    if t not in PREVIEW_OPS:
        raise ValueError("pas d'aperçu pour cette opération")
    if t != "setprice" and not conn.execute("SELECT 1 FROM accounts WHERE id=?", (d.get("account"),)).fetchone():
        raise ValueError("compte inconnu")
    asset = d["asset"] if t == "setprice" else d["mode"][6:] if str(d.get("mode") or "").startswith("asset:") else None
    old_price = latest_price(conn, asset) if asset else None
    date, warn, close = d.get("date") or today(), [], None
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        conn.backup(mem)
        a = build(mem)
        apply_op(mem, dict(d))
        b = build(mem)
    finally:
        mem.close()
    if t == "setprice":
        price = num(d["price"])
        if price <= 0:
            raise ValueError("cours : valeur invalide")
        if old_price and date < old_price[1]:
            warn.append("Un cours plus récent existe (%s) : celui-ci complète l'historique, sans changer le total." % fr_date(old_price[1]))
        elif old_price and old_price[0] > 0 and not 0.5 <= price / old_price[0] <= 2:
            warn.append("Plus du double ou moins de la moitié du dernier cours (%s) : vérifie la saisie." % fmt_eur(old_price[0]))
    accounts, before = [], {x["id"]: x for x in a["accounts"]}
    for y in b["accounts"]:
        x = before[y["id"]]
        lines = []
        px, py = ({p["asset"]: p for p in z["positions"]} for z in (x, y))
        for k in list(py) + [k for k in px if k not in py]:
            p, q = px.get(k), py.get(k)
            v = [p["value"] if p else 0.0, q["value"] if q else 0.0]
            if abs(v[1] - v[0]) >= 0.005:
                lines.append(dict(name=(q or p)["name"], value=v, qty=(q["qty"] if q else 0.0) - (p["qty"] if p else 0.0)))
        if abs((y["cash"] or 0) - (x["cash"] or 0)) >= 0.005:
            lines.append(dict(name="Liquidités", value=[x["cash"] or 0, y["cash"] or 0], qty=None))
        if lines or y["id"] == d.get("account"):
            accounts.append(dict(name=y["name"], value=[x["value"], y["value"]], gain=[x["gain"], y["gain"]], lines=lines))
    if t == "statement":
        if date > today():
            warn.append("La date est dans le futur.")
        x, y = (next(z for z in s["accounts"] if z["id"] == d["account"]) for s in (a, b))
        px = {p["asset"]: p for p in x["positions"]}
        late = [p["name"] for p in (px.get(r["asset"]) for r in d["positions"] if r.get("price") not in (None, ""))
                if p and p["price_date"] and p["price_date"] > date]
        if late:
            warn.append("Un cours plus récent que ce relevé existe (%s) : celui du relevé complète l'historique, sans changer la valeur." % ", ".join(late))
        pairs = [(q["name"], px[q["asset"]]["value"], q["value"]) for q in y["positions"] if q["asset"] in px] + [("Liquidités", x["cash"] or 0, y["cash"] or 0)]
        for name, v, w in pairs:
            if v > 0 and w > 0 and not 0.5 <= w / v <= 2:
                warn.append("%s : plus du double ou moins de la moitié de la valeur actuelle, vérifie la saisie." % name)
    elif t != "setprice":
        acct, amount = next(y for y in b["accounts"] if y["id"] == d["account"]), abs(num(d["amount"]))
        if date > today():
            warn.append("La date est dans le futur.")
        if t != "income":
            sign = 1 if t == "deposit" else -1
            near = [f["date"] for f in before[acct["id"]]["flows"] if abs(f["amount"] - sign * amount) < 0.005 and abs((D(f["date"]) - D(date)).days) <= 3]
            if near and amount:
                warn.append("Un %s du même montant est déjà enregistré au %s." % ("versement" if sign > 0 else "retrait", fr_date(near[-1])))
            if acct["status"] != "ok":
                warn.append("Compte à compléter : le mouvement est noté, mais la valeur du compte ne change pas.")
            elif asset and sign > 0 and not (old_price and old_price[0] > 0):
                warn.append("Cet actif n'a pas encore de cours : le montant reste en liquidités.")
        else:
            near = [r["date"] for r in before[acct["id"]]["incomes"] if abs(r["amount"] - amount) < 0.005 and abs((D(r["date"]) - D(date)).days) <= 3]
            if near:
                warn.append("Un revenu du même montant est déjà enregistré au %s." % fr_date(near[-1]))
        if t == "withdrawal" and acct["kind"] == "PEA" and amount and (not acct["opened"] or years_between(D(acct["opened"]), D(date)) < 5):
            who = "Ce PEA aura 5 ans le %s" % fr_date(add_months(D(acct["opened"]), 60).isoformat()) if acct["opened"] else "La date d'ouverture de ce PEA est inconnue"
            warn.append("%s. Avant 5 ans, sauf exceptions, un retrait ferme le plan : tout l'argent en sort et les gains sont imposés." % who)
            close = acct["id"]
        for r in b["benchmarks"]["ceilings"]["rows"]:
            if r["id"] == acct["id"] and r["left"] < -0.005 and t != "withdrawal":
                warn.append("Plafond dépassé de %s (%s, %s)." % (fmt_eur(-r["left"]), r["label"], fmt_eur(r["cap"])))
    return dict(total=[a["total"], b["total"]], accounts=accounts, warnings=warn, close=close)


def delete_account(conn, acct):
    """Efface un compte créé par erreur. Tout ce qui raconte une histoire doit d'abord avoir été retiré : un vrai compte se clôture."""
    a = conn.execute("SELECT * FROM accounts WHERE id=?", (acct,)).fetchone()
    if not a:
        raise ValueError("compte inconnu")
    has = [what for what, sql in (("des versements ou retraits", "SELECT 1 FROM flows WHERE account=?"), ("des revenus", "SELECT 1 FROM incomes WHERE account=?"),
                                  ("des supports", "SELECT 1 FROM positions WHERE account=? AND qty>0"), ("un versement récurrent", "SELECT 1 FROM recurring WHERE account=?"))
           if conn.execute(sql, (acct,)).fetchone()] + (["un solde"] if a["cash"] else [])
    if has:
        raise ValueError("ce compte a encore %s : clôture-le, ou retire-les d'abord s'ils sont faux" % ", ".join(has))
    for sql in ("DELETE FROM positions WHERE account=?", "DELETE FROM account_history WHERE account=?", "DELETE FROM accounts WHERE id=?"):
        conn.execute(sql, (acct,))
    for r in conn.execute("SELECT key FROM meta WHERE key LIKE 'releve:%'").fetchall():
        if r["key"].split(":")[1] == acct:
            conn.execute("DELETE FROM meta WHERE key=?", (r["key"],))


def delete_asset(conn, asset):
    """Efface un actif que rien n'utilise, avec ses cours."""
    if not conn.execute("SELECT 1 FROM assets WHERE id=?", (asset,)).fetchone():
        raise ValueError("actif inconnu")
    held = [r["name"] for r in conn.execute("SELECT a.name FROM positions p JOIN accounts a ON a.id=p.account WHERE p.asset=? AND p.qty>0", (asset,))]
    if held:
        raise ValueError("cet actif est détenu dans %s" % ", ".join(held))
    for r in conn.execute("SELECT r.alloc, a.name FROM recurring r JOIN accounts a ON a.id=r.account"):
        al = r["alloc"] or ""
        if al == "asset:" + asset or (al.startswith("[") and any(p.get("asset") == asset for p in json.loads(al))):
            raise ValueError("un versement récurrent de %s achète cet actif" % r["name"])
    if conn.execute("SELECT 1 FROM incomes WHERE asset=?", (asset,)).fetchone():
        raise ValueError("des revenus perçus sont rattachés à cet actif")
    for r in conn.execute("SELECT name, terms FROM assets WHERE terms IS NOT NULL"):
        if (parse_terms(r["terms"]) or {}).get("underlying") == asset:
            raise ValueError("cet actif est le sous-jacent de %s" % r["name"])
    for sql in ("DELETE FROM positions WHERE asset=?", "DELETE FROM prices WHERE asset=?", "DELETE FROM assets WHERE id=?"):
        conn.execute(sql, (asset,))


def delete_price(conn, asset, date):
    dates = [r["date"] for r in conn.execute("SELECT date FROM prices WHERE asset=?", (asset,))]
    if date not in dates:
        raise ValueError("cours introuvable")
    if len(dates) == 1 and conn.execute("SELECT 1 FROM positions WHERE asset=? AND qty>0", (asset,)).fetchone():
        raise ValueError("c'est le seul cours d'un actif que tu détiens : corrige-le plutôt")
    conn.execute("DELETE FROM prices WHERE asset=? AND date=?", (asset, date))


def apply_op(conn, d):
    t = d["type"]
    note = None
    acct = d.get("account")
    date = d.get("date") or today()
    # un compte clôturé est vide et doit le rester : seuls ses réglages et son historique se corrigent
    shut = conn.execute("SELECT closed FROM accounts WHERE id=?", (acct,)).fetchone() if acct else None
    if t == "editrecurring":
        shut = conn.execute("SELECT a.closed FROM recurring r JOIN accounts a ON a.id=r.account WHERE r.id=?", (d["id"],)).fetchone()
    if shut and shut["closed"] and t not in ("editaccount", "reopenaccount", "deleteaccount"):
        raise ValueError("ce compte est clôturé depuis le %s : rouvre-le d'abord" % fr_date(shut["closed"]))
    if t in ("deposit", "withdrawal"):
        if date > today():
            raise FieldError("date", None, "la date du %s est dans le futur" % ("versement" if t == "deposit" else "retrait"))
        amt = abs(_num(d, "amount")) * (1 if t == "deposit" else -1)
        conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (acct, date, amt, d.get("label") or ("versement" if amt > 0 else "retrait")))
        if conn.execute("SELECT status FROM accounts WHERE id=?", (acct,)).fetchone()["status"] == "ok":
            if amt < 0:
                withdraw(conn, acct, -amt, d.get("mode") or "prorata")
            else:
                for asset, e in split(conn, acct, amt, d.get("mode") or "prorata"):
                    apply_buy(conn, acct, asset, e)
    elif t == "income":  # dividendes, intérêts, SCPI : un gain, jamais un versement
        add_income(conn, d)
    elif t == "acceptprice":  # cours écarté par le garde-fou de saut, validé en fin d'actualisation
        how = accept_price(conn, d["asset"], num(d["price"]), d.get("date"), d.get("source"), d.get("ticker"),
                           num(d.get("split") or 1), bool(d.get("drop_wrong")))
        note = "%s enregistré : %s" % (fmt_eur(num(d["price"])), how)
    elif t == "setprice":
        conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (d["asset"], date, _num(d, "price"), "manuel"))
    elif t == "statement":  # recalage sur un relevé : écrase quantités, cours, PRU
        keep = []
        for p in d["positions"]:
            q = _num(p, "qty", p["asset"])
            keep.append(p["asset"])
            ac = p.get("avg_cost")
            conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (acct, p["asset"], q, _num(p, "avg_cost", p["asset"]) if ac not in (None, "") else None))
            if p.get("price") not in (None, ""):
                conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (p["asset"], date, _num(p, "price", p["asset"]), "relevé"))
        for r in conn.execute("SELECT asset FROM positions WHERE account=?", (acct,)).fetchall():
            if r["asset"] not in keep:
                conn.execute("DELETE FROM positions WHERE account=? AND asset=?", (acct, r["asset"]))
        if d.get("cash") not in (None, ""):
            conn.execute("UPDATE accounts SET cash=? WHERE id=?", (_num(d, "cash"), acct))
            mark_statement(conn, acct, None, date)
        for a in keep:
            mark_statement(conn, acct, a, date)
    elif t == "valuations":
        save_valuations(conn, d)
    elif t == "editaccount":
        if "ceiling" in d and d["ceiling"] not in ("", None, "none") and d["ceiling"] not in CEILINGS:
            raise ValueError("plafond inconnu : %s" % d["ceiling"])
        if d.get("guarantee") not in (None, "") and d["guarantee"] not in ("fgdr", "fgap", "none"):
            raise ValueError("garantie inconnue : %s" % d["guarantee"])
        if d.get("holder") not in (None, "") and d["holder"] not in HOLDERS:
            raise ValueError("titulaire inconnu : %s" % d["holder"])
        if d.get("joint_share") not in (None, ""):
            d["joint_share"] = _num(d, "joint_share")
            if not 0 <= d["joint_share"] <= 100:
                raise ValueError("part d'un compte joint entre 0 et 100 %")
        if "fee" in d:
            d["fee"] = _pos(d, "fee", "frais du contrat (%)", top=20)
        if "rate" in d:
            d["rate"] = _pos(d, "rate", "taux du livret (%)", top=20)
        if "name" in d:
            old = conn.execute("SELECT name FROM accounts WHERE id=?", (acct,)).fetchone()
            if not old or str(d["name"] or "").strip() != old["name"].strip():  # des homonymes déjà enregistrés restent modifiables
                d["name"] = account_name(conn, d["name"], acct)
        if "kind" in d:
            old = conn.execute("SELECT kind FROM accounts WHERE id=?", (acct,)).fetchone()
            if not old:
                raise ValueError("compte inconnu : %s" % acct)
            if d["kind"] != old["kind"]:
                if d["kind"] not in ACCOUNT_KINDS:
                    raise ValueError("type de compte inconnu : %s" % d["kind"])
                d.setdefault("ceiling", "")  # le plafond choisi valait pour l'ancien type
                if d["kind"] != "Livret":
                    d["rate"] = None
                if d["kind"] != "CAT":
                    d.setdefault("anniv_exit", 0)
                if d["kind"] in ("Livret", "Espèces", "CAT"):  # comme à la création : pas de plus-value à suivre
                    d.setdefault("track_perf", 0)
        for k in ("name", "kind", "avail", "status", "track_perf", "note", "opened", "maturity", "anniv_exit", "ceiling", "institution", "guarantee", "holder", "joint_share", "fee", "rate"):
            if k in d:
                v = d[k].strip() if isinstance(d[k], str) else d[k]
                conn.execute("UPDATE accounts SET %s=? WHERE id=?" % k, ((v or None) if k in ("maturity", "ceiling", "institution", "guarantee", "holder") else
                             None if k == "joint_share" and v == "" else v, acct))
    elif t == "closeaccount":
        close_account(conn, d)
    elif t == "reopenaccount":
        reopen_account(conn, acct)
    elif t == "deleteaccount":
        delete_account(conn, acct)
    elif t == "deleteasset":
        delete_asset(conn, d["asset"])
    elif t == "deleteprice":
        delete_price(conn, d["asset"], d.get("date"))
    elif t == "editflow":
        edit_flow(conn, d)
    elif t == "editincome":
        edit_income(conn, d)
    elif t == "addaccount":
        name = account_name(conn, d.get("name"))
        aid = base = re.sub(r"\W+", "_", name.lower())
        n = 1
        while conn.execute("SELECT 1 FROM accounts WHERE id=?", (aid,)).fetchone():  # identifiant d'un compte clôturé, renommé ou au nom proche
            n += 1
            aid = "%s_%d" % (base, n)
        conn.execute("INSERT INTO accounts(id,name,kind,avail,opened,track_perf,status,cash,note,maturity,anniv_exit) VALUES(?,?,?,?,?,?,?,0,?,?,?)",
                     (aid, name, d["kind"], d["avail"], d.get("opened") or today(), int(d.get("track_perf", 1)), "ok", "",
                      d.get("maturity") or None, int(d.get("anniv_exit", 0))))
    elif t == "addasset":
        add_asset(conn, d)
    elif t == "editasset" and "terms" in d:  # conditions d'un produit structuré
        conn.execute("UPDATE assets SET terms=? WHERE id=?", (save_terms(conn, d["terms"]), d["asset"]))
        note = "Conditions enregistrées"
    elif t == "editasset":
        if "fee" in d:
            d["fee"] = _pos(d, "fee", "frais du support (%)", top=20)
        for k in ("name", "cls", "source", "ticker", "whole_units", "isin", "maturity", "fee"):
            if k in d:
                conn.execute("UPDATE assets SET %s=? WHERE id=?" % k, ((d[k] or None) if k in ("ticker", "maturity") else d[k], d["asset"]))
    elif t == "addrecurring":
        f = recurring_fields({k: d.get(k) for k in ("amount", "day", "next_due", "end")})
        conn.execute("INSERT INTO recurring(account,amount,day,next_due,end,alloc,active,note) VALUES(?,?,?,?,?,?,1,?)",
                     (acct, f["amount"], f["day"], f["next_due"], f["end"], d.get("alloc") or "prorata", d.get("note", "")))
    elif t == "editrecurring":
        for k, v in recurring_fields(d).items():
            conn.execute("UPDATE recurring SET %s=? WHERE id=?" % k, (v, d["id"]))
    elif t == "deleteincome":  # historique seulement, comme pour un versement : les liquidités ne changent pas
        conn.execute("DELETE FROM incomes WHERE id=?", (d["id"],))
    elif t == "deleteflow":
        conn.execute("DELETE FROM flows WHERE id=?", (d["id"],))
    elif t == "deleterecurring":
        conn.execute("DELETE FROM recurring WHERE id=?", (d["id"],))
    elif t == "saveproperty":
        save_property(conn, d)
    elif t == "saveloan":
        save_loan(conn, d)
    elif t == "deleteproperty":  # ses crédits restent dus : ils sont seulement détachés
        conn.execute("UPDATE loans SET property=NULL WHERE property=?", (d["id"],))
        conn.execute("DELETE FROM properties WHERE id=?", (d["id"],))
    elif t == "deleteloan":
        conn.execute("DELETE FROM loans WHERE id=?", (d["id"],))
    elif t == "settings":  # réglages : allocation cible, hypothèses de projection, paramètres fiscaux
        if d.get("key") not in DEFAULTS or not isinstance(d.get("value"), dict):
            raise ValueError("réglage inconnu : %s" % d.get("key"))
        check_settings(d["key"], d["value"], settings(conn)[d["key"]])
        if d["key"] == "limits":  # champ vidé : retour à la valeur par défaut
            for k, v in d["value"].items():
                d["value"][k] = _pos({k: v}, k, "plafond ou garantie") or None
        if d["key"] == "tax" and (_date(d["value"], "checked", "date de vérification") or "") > today():
            raise ValueError("la date de vérification est dans le futur")
        if d["key"] in ("tax", "limits"):
            d["value"] = changed_only(d["key"], d["value"])
        conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("settings:" + d["key"], json.dumps(d["value"], ensure_ascii=False)))
    else:
        raise ValueError("opération inconnue : %s" % t)
    return note


# ---------------------------------------------------------------- export chiffré
# Même format que le tableau de bord (encryptExport dans index.html) et que la version mobile (decryptExport dans
# mobile/app.js) : PBKDF2-SHA256 (600 000 itérations, sel de 16 octets) puis AES-256-GCM (IV de 12 octets, tag de
# 16 octets à la fin de 'data'), en base64. La bibliothèque standard n'a pas AES : AES (FIPS-197) et GCM
# (NIST SP 800-38D) sont implémentés ci-dessous d'après leur spécification, vérifiés par les vecteurs de test
# officiels et par un aller-retour avec WebCrypto (tests/test_cairn.py). Pas de protection contre les attaques par
# canal auxiliaire (temps d'exécution) : sans objet pour chiffrer un fichier sur son propre ordinateur.
ENC_FORMAT, ENC_VERSION, ENC_ITER, ENC_MIN_PASS = "cairn-chiffre", 1, 600000, 12


def _aes_tables():
    sbox, p, q = [0] * 256, 1, 1
    while True:  # parcours du groupe multiplicatif de GF(2^8) : p * 3, q / 3, transformation affine
        p ^= ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1; q ^= q << 2; q ^= q << 4; q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        r = lambda v, n: ((v << n) | (v >> (8 - n))) & 0xFF
        sbox[p] = q ^ r(q, 1) ^ r(q, 2) ^ r(q, 3) ^ r(q, 4) ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    x2 = lambda v: ((v << 1) ^ (0x1B if v & 0x80 else 0)) & 0xFF
    t0 = [(x2(s) << 24) | (s << 16) | (s << 8) | (x2(s) ^ s) for s in sbox]  # colonne MixColumns (2, 1, 1, 3)
    ror = lambda w, n: ((w >> n) | (w << (32 - n))) & 0xFFFFFFFF
    return sbox, t0, [ror(w, 8) for w in t0], [ror(w, 16) for w in t0], [ror(w, 24) for w in t0]


_SBOX, _T0, _T1, _T2, _T3 = _aes_tables()


def _aes256_keys(key):
    sub = lambda w: (_SBOX[w >> 24] << 24) | (_SBOX[(w >> 16) & 255] << 16) | (_SBOX[(w >> 8) & 255] << 8) | _SBOX[w & 255]
    w, rcon = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 32, 4)], 1
    for i in range(8, 60):
        t = w[i - 1]
        if i % 8 == 0:
            t = sub(((t << 8) | (t >> 24)) & 0xFFFFFFFF) ^ (rcon << 24)
            rcon = ((rcon << 1) ^ (0x1B if rcon & 0x80 else 0)) & 0xFF
        elif i % 8 == 4:
            t = sub(t)
        w.append(w[i - 8] ^ t)
    return w


def _aes_block(rk, b):
    """Chiffre un bloc de 16 octets donné en entier (big-endian) ; rend un entier."""
    S, T0, T1, T2, T3 = _SBOX, _T0, _T1, _T2, _T3
    s0, s1, s2, s3 = (b >> 96) ^ rk[0], ((b >> 64) & 0xFFFFFFFF) ^ rk[1], ((b >> 32) & 0xFFFFFFFF) ^ rk[2], (b & 0xFFFFFFFF) ^ rk[3]
    for r in range(4, 56, 4):
        s0, s1, s2, s3 = (T0[s0 >> 24] ^ T1[(s1 >> 16) & 255] ^ T2[(s2 >> 8) & 255] ^ T3[s3 & 255] ^ rk[r],
                          T0[s1 >> 24] ^ T1[(s2 >> 16) & 255] ^ T2[(s3 >> 8) & 255] ^ T3[s0 & 255] ^ rk[r + 1],
                          T0[s2 >> 24] ^ T1[(s3 >> 16) & 255] ^ T2[(s0 >> 8) & 255] ^ T3[s1 & 255] ^ rk[r + 2],
                          T0[s3 >> 24] ^ T1[(s0 >> 16) & 255] ^ T2[(s1 >> 8) & 255] ^ T3[s2 & 255] ^ rk[r + 3])
    f = lambda a, b, c, d, k: ((S[a >> 24] << 24) | (S[(b >> 16) & 255] << 16) | (S[(c >> 8) & 255] << 8) | S[d & 255]) ^ k
    return ((f(s0, s1, s2, s3, rk[56]) << 96) | (f(s1, s2, s3, s0, rk[57]) << 64)
            | (f(s2, s3, s0, s1, rk[58]) << 32) | f(s3, s0, s1, s2, rk[59]))


def _ghash_table(h):
    """Multiplication par H dans GF(2^128) (convention GCM) : 16 tables de 256 valeurs, une par octet."""
    v = [h]
    for _ in range(127):  # v[i] = H · x^i
        x = v[-1]
        v.append((x >> 1) ^ (0xE1 << 120) if x & 1 else x >> 1)
    tab = []
    for j in range(16):
        t = [0] * 256
        for b in range(1, 256):
            low = b & -b
            t[b] = t[b ^ low] ^ v[8 * j + 7 - low.bit_length() + 1]
        tab.append(t)
    return tab


def _ghash(tab, data):
    y = 0
    for i in range(0, len(data), 16):
        x = y ^ int.from_bytes(data[i:i + 16].ljust(16, b"\0"), "big")
        y = 0
        for j in range(16):
            y ^= tab[j][(x >> (8 * (15 - j))) & 255]
    return y


def _gcm(key, iv, data, aad=b"", decrypt=False, tag=None):
    """AES-256-GCM, IV de 12 octets. Chiffrement : rend (chiffré, tag). Déchiffrement : vérifie le tag puis rend le clair."""
    rk = _aes256_keys(key)
    tab = _ghash_table(_aes_block(rk, 0))
    j0 = (int.from_bytes(iv, "big") << 32) | 1

    def ctr(src):
        out, c = bytearray(len(src)), j0
        for i in range(0, len(src), 16):
            c = (c & ~0xFFFFFFFF) | ((c + 1) & 0xFFFFFFFF)
            ks = _aes_block(rk, c).to_bytes(16, "big")
            blk = src[i:i + 16]
            out[i:i + len(blk)] = bytes(a ^ b for a, b in zip(blk, ks))
        return bytes(out)

    def auth(ct):
        pad = lambda d: d + b"\0" * (-len(d) % 16)
        s = _ghash(tab, pad(aad) + pad(ct) + (len(aad) * 8).to_bytes(8, "big") + (len(ct) * 8).to_bytes(8, "big"))
        return (s ^ _aes_block(rk, j0)).to_bytes(16, "big")

    if not decrypt:
        ct = ctr(data)
        return ct, auth(ct)
    if not hmac.compare_digest(auth(data), tag):
        raise ValueError("tag GCM invalide")
    return ctr(data)


def _pass_key(passphrase, salt, iterations):
    p = unicodedata.normalize("NFC", passphrase.strip()).encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", p, salt, iterations, 32)


def encrypt_export(text, passphrase):
    salt, iv = os.urandom(16), os.urandom(12)
    ct, tag = _gcm(_pass_key(passphrase, salt, ENC_ITER), iv, text.encode("utf-8"))
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return json.dumps({"format": ENC_FORMAT, "version": ENC_VERSION, "kdf": "PBKDF2-SHA256", "iterations": ENC_ITER,
                       "salt": b64(salt), "cipher": "AES-256-GCM", "iv": b64(iv), "data": b64(ct + tag)})


def decrypt_export(s, passphrase):
    """s : le JSON chiffré déjà lu (dict). Rend le texte de l'export ; ValueError si la phrase de passe est fausse."""
    if (s.get("version", 0) > ENC_VERSION or s.get("kdf") != "PBKDF2-SHA256" or s.get("cipher") != "AES-256-GCM"
            or not 0 < s.get("iterations", 0) <= 10 ** 7):
        raise ValueError("chiffrement inconnu de cette version de Cairn : mets-la à jour")
    raw = base64.b64decode(s["data"])
    key = _pass_key(passphrase, base64.b64decode(s["salt"]), s["iterations"])
    try:
        return _gcm(key, base64.b64decode(s["iv"]), raw[:-16], decrypt=True, tag=raw[-16:]).decode("utf-8")
    except ValueError:
        raise ValueError("phrase de passe incorrecte")


def ask_passphrase(confirm=False):
    """CAIRN_PASSPHRASE si définie (tâches planifiées), sinon saisie au clavier, sans écho."""
    p = os.environ.get("CAIRN_PASSPHRASE")
    if p is None:
        if not sys.stdin.isatty():
            sys.exit("Phrase de passe requise : lance la commande dans un terminal, ou définis CAIRN_PASSPHRASE.")
        p = getpass.getpass("Phrase de passe : ")
        if confirm and getpass.getpass("Confirmation : ").strip() != p.strip():
            sys.exit("Les deux saisies diffèrent.")
    if confirm and len(p.strip()) < ENC_MIN_PASS:
        sys.exit("Phrase de passe trop courte : %d caractères au moins." % ENC_MIN_PASS)
    return p


# ---------------------------------------------------------------- initialisation
TABLES = ("accounts", "assets", "positions", "prices", "flows", "incomes", "recurring", "properties", "loans", "benchmark", "snapshots", "account_history", "meta")
FORMAT = "cairn-export"
LEGACY_FORMATS = ("patrimoine-export",)
FORMAT_VERSION = 1


def _db_empty(conn):
    return not any(conn.execute("SELECT 1 FROM %s LIMIT 1" % t).fetchone() for t in ("accounts", "properties", "loans"))


def _load_seed(conn, s):
    """Format 'seed' : saisie simplifiée (voir examples/exemple.json)."""
    for a in s["accounts"]:
        conn.execute("INSERT INTO accounts(id,name,kind,avail,opened,track_perf,status,cash,note,maturity,anniv_exit,ceiling,institution,guarantee,holder,joint_share) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (a["id"], a["name"], a["kind"], a["avail"], a.get("opened"), a.get("track_perf", 1), a.get("status", "ok"), a.get("cash", 0), a.get("note", ""), a.get("maturity"),
                      int(a.get("anniv_exit", 0)), a.get("ceiling"), a.get("institution"), a.get("guarantee"), a.get("holder"), a.get("joint_share")))
    for a in s["assets"]:
        conn.execute("INSERT INTO assets(id,name,isin,cls,source,ticker,whole_units,note,maturity) VALUES(?,?,?,?,?,?,?,?,?)",
                     (a["id"], a["name"], a.get("isin", ""), a["cls"], a.get("source", "auto"), a.get("ticker"), a.get("whole_units", 0), a.get("note", ""), a.get("maturity")))
    for a in s["assets"]:  # après tous les actifs : le sous-jacent peut en être un
        if a.get("terms"):
            conn.execute("UPDATE assets SET terms=? WHERE id=?", (save_terms(conn, a["terms"]), a["id"]))
    for table in ("accounts", "assets"):
        for a in s[table]:
            if a.get("fee") is not None:
                conn.execute("UPDATE %s SET fee=? WHERE id=?" % table, (_pos(a, "fee", "frais (%)", top=20), a["id"]))
    for a in s["accounts"]:
        if a.get("rate") is not None:
            conn.execute("UPDATE accounts SET rate=? WHERE id=?", (_pos(a, "rate", "taux du livret (%)", top=20), a["id"]))
    for p in s.get("positions", []):
        conn.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?)", (p["account"], p["asset"], p["qty"], p.get("avg_cost")))
        conn.execute("INSERT OR IGNORE INTO prices VALUES(?,?,?,?)", (p["asset"], p["price_date"], p["price"], "relevé"))
    for f in s.get("flows", []):
        conn.execute("INSERT INTO flows(account,date,amount,label) VALUES(?,?,?,?)", (f["account"], f["date"], f["amount"], f.get("label", "")))
    for r in s.get("incomes", []):  # par défaut déjà compris dans la valeur : les liquidités du seed font foi
        add_income(conn, dict(r, dest=r.get("dest") if r.get("dest") == "out" else "in"))
    for r in s.get("recurring", []):
        conn.execute("INSERT INTO recurring(account,amount,day,next_due,end,alloc,active,note) VALUES(?,?,?,?,?,?,1,?)",
                     (r["account"], r["amount"], r["day"], r["next_due"], r.get("end"), r.get("alloc", "prorata"), r.get("note", "")))
    ids = {p["name"]: save_property(conn, p) for p in s.get("properties", [])}
    for l in s.get("loans", []):  # 'property' : nom du bien financé
        if l.get("property") and l["property"] not in ids:
            raise ValueError("crédit %s : bien inconnu (%s)" % (l.get("name"), l["property"]))
        save_loan(conn, dict(l, property=ids.get(l.get("property"))))


def _load_full(conn, s):
    """Format 'export' : restauration fidèle de toutes les tables (ids compris)."""
    cols = {t: [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % t)] for t in TABLES}
    for t in TABLES:
        for row in s.get(t, []):
            ks = [k for k in row if k in cols[t]]  # colonnes inconnues ignorées : tolérant aux versions
            conn.execute("INSERT OR REPLACE INTO %s(%s) VALUES(%s)" % (t, ",".join(ks), ",".join("?" * len(ks))),
                         [row[k] for k in ks])


def load_file(s):
    """Base en mémoire construite depuis un export déjà lu, ou un seed. ValueError s'il n'est pas utilisable."""
    if not isinstance(s, dict) or "accounts" not in s:
        raise ValueError("Fichier non reconnu : clé 'accounts' absente.")
    full = s.get("format") in (FORMAT,) + LEGACY_FORMATS
    if full and s.get("version", 0) > FORMAT_VERSION:
        raise ValueError("Export créé par une version plus récente de l'outil : mets l'outil à jour.")
    mem = prepare(sqlite3.connect(":memory:"))
    try:
        (_load_full if full else _load_seed)(mem, s)
        mem.commit()
    except Exception as e:
        mem.close()
        raise ValueError("Fichier abîmé ou incomplet (%s : %s)." % (type(e).__name__, e))
    return mem


def import_json(path, replace=False, ask=False, welcome=False):
    """Charge un export complet ou un seed. Base non vide : refuse, sauf --replace (sauvegarde .bak d'abord).
    ask : propose le remplacement au lieu de refuser, si quelqu'un est au clavier. welcome : accueil d'une nouvelle base."""
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except OSError as e:
        sys.exit("Lecture impossible : %s (%s)." % (path, e.strerror))
    except ValueError:
        sys.exit("Fichier illisible : %s n'est pas un JSON valide." % path)
    if not isinstance(s, dict):
        sys.exit("Fichier non reconnu : clé 'accounts' absente.")
    if s.get("format") == ENC_FORMAT:
        try:
            s = json.loads(decrypt_export(s, ask_passphrase()))
        except ValueError as e:
            sys.exit("Export chiffré : %s." % e)
    try:
        mem = load_file(s)  # vérifié avant de toucher à la base
    except ValueError as e:
        sys.exit(str(e))
    conn = connect()
    if not _db_empty(conn):
        conn.close()  # avant la question : la base reste libre pendant l'attente
        if not replace and not (ask and at_keyboard()):
            sys.exit("La base contient déjà des données (%s).\n"
                     "Ajoute --replace pour la remplacer (une copie .bak est faite avant)." % DB)
        if not replace and not confirm("La base contient déjà des données (%s).\n"
                                       "La remplacer ? Une copie .bak est faite avant. [o/N] " % short_path(DB)):
            sys.exit("Rien n'a changé.")
        bak = DB + ".bak-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(DB, bak)
        done("Copie de sécurité : %s", bak)
        os.remove(DB)
        conn = connect()
    mem.backup(conn)
    mem.close()
    kind = "export complet" if s.get("format") in (FORMAT,) + LEGACY_FORMATS else "seed"
    snapshot(conn)
    n = {t: conn.execute("SELECT COUNT(*) c FROM %s" % t).fetchone()["c"] for t in ("accounts", "assets", "positions", "flows", "recurring")}
    conn.close()
    if not pretty(sys.stdout):
        return print("Import (%s) dans %s : %s" % (kind, DB, ", ".join("%d %s" % (v, k) for k, v in n.items())))
    if welcome:
        print(logo(sys.stdout), end="")
    done("Base créée : %s" if welcome else "Base chargée : %s", DB)
    names = (("accounts", "compte"), ("assets", "actif"), ("positions", "position"), ("flows", "versement"), ("recurring", "versement programmé"))
    print("    " + ", ".join(count(n[t], name) for t, name in names))
    next_step("./cairn serve", "ouvrir le tableau de bord")


def export_data(conn):
    """Toute la base (restaurable par import) et, sous 'view', le tableau de bord calculé ce jour-là :
    c'est ce que lit la version mobile (mobile/), qui ne refait aucun calcul. L'import ignore 'view'."""
    out = {"format": FORMAT, "version": FORMAT_VERSION, "exported": today()}
    for t in TABLES:
        out[t] = [dict(r) for r in conn.execute("SELECT * FROM %s" % t).fetchall()]
    out["view"] = build(conn)
    # le fichier porte sa propre date : une base restaurée sait de quand date sa sauvegarde
    out["meta"] = [r for r in out["meta"] if r["key"] != "last_export"] + [dict(key="last_export", value=today())]
    out["view"]["meta"]["last_export"] = today()
    return out


def note_export(conn):
    """Date du dernier export, pour rappeler d'en refaire un."""
    conn.execute("INSERT OR REPLACE INTO meta VALUES('last_export',?)", (today(),))
    conn.commit()


def export_json(path, encrypt=False):
    """encrypt : phrase de passe demandée (ou CAIRN_PASSPHRASE), fichier au format lu par la version mobile et par import."""
    passphrase = ask_passphrase(confirm=True) if encrypt else None
    conn = connect()
    text = json.dumps(export_data(conn), ensure_ascii=False, indent=1)
    if encrypt:
        text = encrypt_export(text, passphrase)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    note_export(conn)
    done("Export" + (" chiffré" if encrypt else "") + " écrit : %s", path)
    if not encrypt:
        warning = "Attention : ce fichier est en clair, lisible par quiconque y a accès. Pour le chiffrer : ajoute --encrypt."
        print("  " + paint(sys.stderr, OCHRE, "! " + warning) if pretty(sys.stderr) else warning, file=sys.stderr)


# ---------------------------------------------------------------- export automatique
# Le même fichier chiffré, toujours sous le même nom, réécrit après chaque mise à jour des cours (iCloud Drive par défaut).
# Réglage dans un fichier à côté de la base, et non dedans : il dépend de cet ordinateur, donc ni exporté, ni restauré, ni annulé.
# La phrase de passe est dans le trousseau de macOS ; elle ne figure ni dans ce fichier, ni dans la base.
AUTO_NAME = "Cairn.json"
AUTO_SERVICE = "Cairn, export automatique"
AUTO_LOCK = threading.Lock()
ICLOUD = os.path.expanduser("~/Library/Mobile Documents/com~apple~CloudDocs")
SECURITY = "/usr/bin/security"


def _security(line):
    """Commande du trousseau, passée par l'entrée standard : en argument, la phrase de passe se lirait dans la liste des processus."""
    try:
        return subprocess.run([SECURITY, "-i"], input=line + "\n", capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise ValueError("le trousseau de macOS ne répond pas")


def _keychain_id():
    return '-s "%s" -a %s' % (AUTO_SERVICE, hashlib.sha256(os.path.realpath(DB).encode("utf-8")).hexdigest()[:16])  # une entrée par base


def keychain_get():
    m = re.search(r'^password: (?:0x([0-9A-Fa-f]+)|"(.*)"$)', _security("find-generic-password %s -g" % _keychain_id()).stderr, re.M)
    if not m:
        return None
    return bytes.fromhex(m.group(1)).decode("utf-8") if m.group(1) else m.group(2)


def keychain_set(passphrase):
    _security("add-generic-password -U %s -X %s" % (_keychain_id(), passphrase.encode("utf-8").hex()))
    if keychain_get() != passphrase:  # relue : « security -i » ne signale pas toutes ses erreurs
        raise ValueError("la phrase de passe n'a pas pu être enregistrée dans le trousseau de macOS")


def keychain_delete():
    _security("delete-generic-password %s" % _keychain_id())


def _auto_path():
    return os.path.splitext(os.path.abspath(DB))[0] + "-export-auto.json"


def auto_config():
    try:
        with open(_auto_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _auto_save(c):
    tmp = _auto_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(tmp, _auto_path())


def auto_label(folder):
    """Dossier tel qu'on le voit dans le Finder et sur le téléphone."""
    home = os.path.expanduser("~")
    if folder == ICLOUD or folder.startswith(ICLOUD + os.sep):
        return " › ".join(["iCloud Drive"] + [x for x in folder[len(ICLOUD):].split(os.sep) if x])
    return "~" + folder[len(home):] if folder.startswith(home + os.sep) else folder


def auto_status():
    c = auto_config()
    out = dict(available=sys.platform == "darwin" and os.path.exists(SECURITY), icloud=os.path.isdir(ICLOUD), on=bool(c), file=AUTO_NAME)
    if c:
        out.update(folder=auto_label(c["folder"]), cloud=c["folder"].startswith(ICLOUD), last=c.get("last"), error=c.get("error"))
    return out


def _auto_folder(s):
    """Dossier demandé (iCloud Drive › Cairn par défaut). Seul le dernier niveau est créé : une faute de frappe se voit."""
    s = (s or "").strip()
    if not s and not os.path.isdir(ICLOUD):
        raise ValueError("iCloud Drive n'est pas activé sur ce Mac : active-le dans les Réglages Système, ou choisis un autre dossier")
    folder = os.path.normpath(os.path.expanduser(s)) if s else os.path.join(ICLOUD, "Cairn")
    if not os.path.isabs(folder):
        raise ValueError("indique le chemin complet du dossier, par exemple ~/Documents/Cairn")
    if not os.path.isdir(folder) and not os.path.isdir(os.path.dirname(folder)):
        raise ValueError("dossier introuvable : %s" % os.path.dirname(folder))
    return folder


def _auto_write(conn, folder, passphrase):
    text = encrypt_export(json.dumps(export_data(conn), ensure_ascii=False, separators=(",", ":")), passphrase)
    path = os.path.join(folder, AUTO_NAME)
    tmp = os.path.join(folder, "." + AUTO_NAME + ".tmp")
    try:
        if not os.path.isdir(folder):
            os.mkdir(folder)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)  # jamais de fichier à moitié écrit
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    except PermissionError:
        raise ValueError("macOS refuse l'accès au dossier %s : autorise ton terminal dans Réglages Système, Confidentialité et sécurité, "
                         "Fichiers et dossiers" % auto_label(folder))
    except OSError as e:
        raise ValueError("écriture impossible dans %s : %s" % (auto_label(folder), e.strerror or e))
    note_export(conn)


def auto_enable(conn, passphrase, folder=None, replace=False):
    """Fait un premier export, puis enregistre le réglage : rien n'est gardé si cet export échoue.
    Rend {"exists": date} sans rien faire si un export s'y trouve déjà et que replace est faux."""
    if not auto_status()["available"]:
        raise ValueError("l'export automatique a besoin du trousseau de macOS")
    p = unicodedata.normalize("NFC", (passphrase or "").strip())
    if not 12 <= len(p) <= 500:
        raise ValueError("phrase de passe : de 12 à 500 caractères")
    with AUTO_LOCK:
        if auto_config():
            raise ValueError("l'export automatique est déjà activé")
        folder = _auto_folder(folder)
        path = os.path.join(folder, AUTO_NAME)
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    known = json.load(f).get("format") in (FORMAT, ENC_FORMAT)
            except (OSError, ValueError, AttributeError):
                known = False
            if not known:
                raise ValueError("%s contient déjà un fichier %s qui n'est pas un export : choisis un autre dossier" % (auto_label(folder), AUTO_NAME))
            if not replace:
                return dict(exists=dt.date.fromtimestamp(os.path.getmtime(path)).isoformat(), folder=auto_label(folder))
        keychain_set(p)
        try:
            _auto_write(conn, folder, p)
            _auto_save(dict(folder=folder, last=_now(), error=None))
        except Exception:
            keychain_delete()
            raise
    return {}


def auto_disable():
    """Oublie le réglage et la phrase de passe ; le fichier déjà exporté reste."""
    with AUTO_LOCK:
        keychain_delete()
        if os.path.exists(_auto_path()):
            os.remove(_auto_path())


def auto_export(conn):
    """Réécrit l'export. Un échec est noté dans le réglage, pour que le tableau de bord le signale, puis relancé."""
    with AUTO_LOCK:
        c = auto_config()
        if not c:
            raise ValueError("l'export automatique n'est pas activé")
        try:
            p = keychain_get()
            if not p:
                raise ValueError("phrase de passe absente du trousseau de macOS : arrête l'export automatique, puis active-le de nouveau")
            _auto_write(conn, c["folder"], p)
        except Exception as e:
            _auto_save(dict(c, error=str(e)))
            raise
        _auto_save(dict(c, last=_now(), error=None))
        return auto_label(c["folder"])


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def update_all(log=_nolog):
    conn = connect()
    try:
        log("Versements récurrents", "step")
        n = process_recurring(conn, log=log)
        if not n:
            log("Aucun versement dû")
        log("Cours", "step")
        res = update_prices(conn, log)
        try:  # les achats restent provisoires : la prochaine actualisation réessaiera
            settle_buys(conn, log)
        except Exception as e:
            log("Versements récurrents : cours passés non appliqués (%s)" % str(e)[:100], "warn")
        update_benchmark(conn, log)
        log("Valeur du jour", "step")
        snapshot(conn, log)
        if EST_LOCK.acquire(blocking=False):
            try:  # une courbe incomplète n'interrompt pas la mise à jour
                bridge_gaps(conn, log)
            except Exception as e:
                log("Périodes sans ouvrir Cairn : estimation impossible (%s)" % str(e)[:100], "warn")
            finally:
                EST_LOCK.release()
        if auto_config():
            log("Export automatique", "step")
            try:  # les cours sont déjà enregistrés : un export raté n'interrompt pas la mise à jour
                log("Export chiffré écrit dans %s" % auto_export(conn), "ok")
            except Exception as e:
                log("Export automatique impossible : %s" % e, "fail")
    finally:
        conn.close()
    return dict(recurring_added=n, prices=res)


# ---------------------------------------------------------------- actualisation en arrière-plan
# Une seule à la fois ; l'interface suit sa progression via GET /api/refresh.
JOB = dict(id=0, running=False, started=None, finished=None, step=None, done=0, total=0, current=None, items=[], log=[], result=None, error=None)
JOB_LOCK = threading.Lock()


def job_resolve(asset, note, after):
    """Marque une décision prise dans le récapitulatif de la dernière actualisation ; after : cours et parts qui en résultent."""
    with JOB_LOCK:
        for x in JOB["items"]:
            if x["asset"] == asset:
                x.update(state="ok", after=after)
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
        if "items" in kw:
            JOB["items"] = kw["items"]
        if "item" in kw:
            for x in JOB["items"]:
                if x["asset"] == kw["item"]["asset"]:
                    x.update(kw["item"])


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
                   step=None, done=0, total=0, current=None, items=[], log=[], result=None, error=None)
    threading.Thread(target=_run_job, daemon=True).start()
    return True


# ---------------------------------------------------------------- serveur web
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def local_request(host, origin):
    """Vrai si la requête s'adresse au serveur par un nom local et, si elle vient d'une page web, si cette page est le
    tableau de bord lui-même. Sans ce contrôle, un site ouvert dans le même navigateur pourrait envoyer des opérations
    (requête d'une autre origine) ou lire la base en faisant pointer son nom de domaine vers 127.0.0.1 (DNS rebinding)."""
    try:
        if urllib.parse.urlsplit("//" + (host or "")).hostname not in LOCAL_HOSTS:
            return False
    except ValueError:
        return False
    return origin is None or origin.lower() == "http://" + host.lower()  # pas d'Origin : navigation directe, curl


# Les seuls autres fichiers servis : la police et les galets, partagés avec la version mobile.
STATIC = {"/galets/galet-%d.webp" % i: "image/webp" for i in range(6)}
STATIC["/font/geologica.woff2"] = "font/woff2"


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

    def _refused(self):
        if local_request(self.headers.get("Host"), self.headers.get("Origin")):
            return False
        self.close_connection = True
        self._send(403, json.dumps({"ok": False, "error": "requête refusée : elle ne vient pas du tableau de bord local"}))
        return True

    def do_GET(self):
        if self._refused():
            return
        if self.path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(HERE, "index.html"), "rb").read(), "text/html; charset=utf-8")
        if self.path in STATIC:
            return self._send(200, open(os.path.join(HERE, "mobile", *self.path[1:].split("/")), "rb").read(), STATIC[self.path])
        if self.path == "/api/overview":
            conn = connect()
            try:
                return self._send(200, json.dumps(dict(build(conn), undo=last_undo(conn), auto=auto_status())))
            finally:
                conn.close()
        if self.path == "/api/refresh":
            return self._send(200, json.dumps(job_status()))
        if self.path == "/api/export":
            conn = connect()
            try:
                b = json.dumps(export_data(conn), ensure_ascii=False, indent=1).encode("utf-8")
            finally:
                conn.close()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="export-cairn-%s.json"' % today())
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if self.path == "/api/assets":
            conn = connect()
            rows = []
            for a in conn.execute("SELECT * FROM assets ORDER BY cls, name").fetchall():
                lp = latest_price(conn, a["id"])
                rows.append(dict(dict(a), price=lp[0] if lp else None, price_date=lp[1] if lp else None, price_src=lp[2] if lp else None,
                                 struct=structured_status(conn, a["id"], a["terms"], a["maturity"]) if a["terms"] else None))
            rec = [dict(r) for r in conn.execute("SELECT r.*, a.name AS account_name FROM recurring r JOIN accounts a ON a.id=r.account WHERE a.closed IS NULL ORDER BY a.name").fetchall()]
            return self._send(200, json.dumps(dict(assets=rows, recurring=rec)))
        self._send(404, "{}")

    def do_POST(self):
        if self._refused():
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/copies":
                return self._send(200, json.dumps(dict(ok=True, db=DB, keep=BACKUP_KEEP, copies=list_copies())))
            if self.path == "/api/restore":
                return self._send(200, json.dumps(dict(restore(d), ok=True)))
            conn = connect()
            try:
                if self.path == "/api/op":
                    note = do_op(conn, d)
                    if d.get("type") == "acceptprice":
                        job_resolve(d["asset"], note, quote_of(conn, d["asset"]))
                    return self._send(200, json.dumps({"ok": True, "note": note}))
                if self.path == "/api/preview":
                    return self._send(200, json.dumps(dict(preview_op(conn, d), ok=True)))
                if self.path == "/api/prices":  # cours enregistrés d'un actif, du plus récent au plus ancien
                    ps = conn.execute("SELECT date, price, source FROM prices WHERE asset=? ORDER BY date DESC", (d.get("asset"),)).fetchall()
                    return self._send(200, json.dumps(dict(ok=True, rows=[dict(r) for r in ps])))
                if self.path == "/api/withdrawal":  # simulation : rien n'est enregistré
                    return self._send(200, json.dumps(dict(withdrawal(build(conn), _pos(d, "amount", "montant", True)), ok=True)))
                if self.path == "/api/exported":  # envoyé par la page une fois le fichier téléchargé
                    note_export(conn)
                    return self._send(200, json.dumps({"ok": True}))
                if self.path == "/api/autoexport":
                    act, out = d.get("action"), {}
                    if act == "on":
                        out = auto_enable(conn, d.get("pass"), d.get("folder"), bool(d.get("replace")))
                    elif act == "run":
                        auto_export(conn)
                    elif act == "off":
                        auto_disable()
                    else:
                        raise ValueError("action inconnue")
                    return self._send(200, json.dumps(dict(out, ok=True)))
                if self.path == "/api/estimate":  # {"remove": true} : efface les valeurs reconstituées
                    info = clear_estimate(conn) if d.get("remove") else estimate_history(conn)
                    return self._send(200, json.dumps({"ok": True, "info": info}))
                if self.path == "/api/refresh":
                    launched = start_refresh()
                    return self._send(200, json.dumps(dict(job_status(), ok=True, launched=launched)))
                self._send(404, "{}")
            finally:
                conn.close()
        except Exception as e:
            self._send(400, json.dumps(dict({k: getattr(e, k) for k in ("field", "short", "item") if hasattr(e, k)}, ok=False, error=str(e))))


def bind(port, strict):
    """Serveur local sur port ; sans strict, essaie les ports suivants s'il est déjà pris."""
    for p in range(port, port + (1 if strict else PORT_TRIES)):
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), H)  # écoute uniquement en local
        except OSError as e:
            if strict:
                sys.exit("Port %d indisponible (%s) : choisis-en un autre avec --port." % (p, e.strerror))
            print("Port %d déjà pris, essai du suivant." % p)
    sys.exit("Aucun port libre de %d à %d : choisis-en un avec --port ou CAIRN_PORT." % (port, port + PORT_TRIES - 1))


LOGO = (  # trois galets en demi-blocs, comme docs/marque/symbole.svg ; les deux premières lignes sont la pierre ocre
    "       ▄█████▄",
    "       ▀████▀▀",
    "         ▄▄▄▄▄▄▄▄▄",
    "      ████████████▀",
    "       ▀▀▀▀▀▀▀▀",
    "  ▄▄▄████████████▄▄▄",
    " ████████████████████",
    "   ▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀",
)


LOGO_SMALL = (  # le même en quatre lignes, pour les commandes de tous les jours ; la première est la pierre ocre
    "    ▄███▄",
    "   ▄▄▄▄▄▄▄",
    "   ▀▀▀▀▀▀▀",
    " ▀█████████▀",
)
# couleurs parmi les 256 : lisibles sur fond clair ou sombre, et le Terminal de macOS n'a pas toujours les autres
OCHRE, GREEN, RED, BOLD, DIM = "38;5;172", "38;5;29", "38;5;167", "1", "2"


def writable(out, text):
    """Vrai si out est un terminal capable d'écrire ces caractères."""
    if not out.isatty() or os.environ.get("TERM") == "dumb":
        return False
    try:
        text.encode(out.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def ansi():
    return os.name != "nt" or "WT_SESSION" in os.environ


def pretty(out):
    """Vrai si la sortie mérite une mise en page. Sinon (fichier, tube, cron) : texte simple, stable pour les scripts."""
    return ansi() and writable(out, "".join(LOGO) + "✓░─…")


def paint(out, code, s):
    return "\033[%sm%s\033[0m" % (code, s) if s.strip() and out.isatty() and ansi() and not os.environ.get("NO_COLOR") else s


def columns():
    return shutil.get_terminal_size().columns


def cut(s, width):
    return s if len(s) <= width else s[:max(width - 1, 0)] + "…"


def gauge(out, share, width):
    n = min(max(round(width * share), 1 if share > 0 else 0), width)  # une petite part reste visible
    return paint(out, GREEN, "█" * n) + paint(out, DIM, "░" * (width - n))


def count(n, name):
    return "%d %s" % (n, name if n < 2 else " ".join(w if w.endswith("s") else w + "s" for w in name.split()))


def signed_pct(x):
    return ("%+.1f" % (100 * x)).replace(".", ",") + " %"


def short_path(path):
    path, home = os.path.abspath(path), os.path.expanduser("~") + os.sep
    return "~" + os.sep + path[len(home):] if path.startswith(home) else path


def done(text, path):
    """Confirme une action sur un fichier ; text contient %s à la place du chemin."""
    out = sys.stdout
    print("  %s %s" % (paint(out, GREEN, "✓"), text % short_path(path)) if pretty(out) else text % path)


def next_step(command, effect):
    print("\n  %s  %s\n" % (paint(sys.stdout, BOLD, command), effect))


def header(subtitle):
    """Petit logo suivi d'un sous-titre, en tête de status et update."""
    out, side = sys.stdout, {1: paint(sys.stdout, BOLD, "Cairn"), 2: subtitle}
    if columns() < 18 + len(subtitle):
        return print("\n  %s  %s\n" % (side[1], subtitle))
    print("\n" + "\n".join("  " + paint(out, GREEN if i else OCHRE, s.ljust(16) if i in side else s) + side.get(i, "")
                           for i, s in enumerate(LOGO_SMALL)) + "\n")


def at_keyboard():
    """Vrai si la commande a été tapée dans un terminal. Un script lancé depuis un terminal en hérite, mais ses commandes
    ne mènent pas leur groupe de processus : une question le bloquerait, il garde donc le refus immédiat."""
    return (sys.stdin.isatty() and sys.stdout.isatty() and hasattr(os, "getpgrp") and os.getpgrp() == os.getpid())


def confirm(question):
    try:
        return input(question).strip().lower() in ("o", "oui")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def logo(out):
    """Logo à afficher au lancement ; vide si la sortie n'est pas un terminal assez large ou ne sait pas l'écrire."""
    if not writable(out, "".join(LOGO)) or columns() < 60:
        return ""
    side = {3: paint(out, BOLD, "Cairn"), 4: "Ton patrimoine, pierre par pierre."}
    return "\n".join([""] + [
        ("  " + paint(out, OCHRE if i < 2 else GREEN, s.ljust(24) if i in side else s) + side.get(i, ""))
        for i, s in enumerate(LOGO)] + ["", ""])


def startup_info(conn, last_flow):
    """Lignes affichées au lancement, sans montant (elles restent dans l'historique du terminal).
    last_flow : dernier versement avant le rattrapage, pour nommer ceux qui viennent d'être ajoutés."""
    n = conn.execute("SELECT COUNT(*) FROM accounts WHERE COALESCE(closed,'')=''").fetchone()[0]
    rows = [("Base", "%s (%s)" % (short_path(DB),
                                  "aucun compte ouvert" if not n else "%d compte%s" % (n, "s" if n > 1 else "")))]
    # cours automatiques des actifs détenus : du plus ancien au plus récent, pour qu'un retard se voie
    old, new = conn.execute("""SELECT MIN(d), MAX(d) FROM (SELECT MAX(p.date) d FROM prices p JOIN assets a ON a.id=p.asset
        WHERE a.source='auto' AND a.id IN (SELECT asset FROM positions WHERE qty>0) GROUP BY a.id)""").fetchone()
    if new:
        rows.append(("Cours", "du " + fr_date(new) if old == new else "du %s au %s selon l'actif" % (fr_date(old), fr_date(new))))
    added = conn.execute("""SELECT a.name, COUNT(*) n FROM flows f JOIN accounts a ON a.id=f.account
        WHERE f.id>? GROUP BY a.id ORDER BY MIN(f.id)""", (last_flow,)).fetchall()
    if added:
        k = sum(r["n"] for r in added)
        rows.append(("Versements", "%d programmé%s ajouté%s : %s" % (k, "s" if k > 1 else "", "s" if k > 1 else "",
                     ", ".join(r["name"] + (" (%d)" % r["n"] if r["n"] > 1 else "") for r in added))))
    # mêmes seuils que « À traiter » dans index.html : 90 jours après un export, 30 jours si aucun n'a été fait
    last = conn.execute("SELECT value FROM meta WHERE key='last_export'").fetchone()
    since = last["value"] if last else conn.execute("SELECT MIN(date) FROM snapshots").fetchone()[0]
    if n and since and (D(today()) - D(since)).days > (90 if last else 30):
        rows.append(("Export", ("dernier le %s" % fr_date(since) if last else "aucun noté") + ", garde une copie ailleurs que sur cet ordinateur"))
    return "\n".join("%-12s%s" % r for r in rows)


def serve(port=None, open_browser=True):
    srv = bind(port or PORT, strict=port is not None)  # --port explicite : ce port ou rien (aperçu de Claude)
    conn = connect()
    last_flow = conn.execute("SELECT COALESCE(MAX(id),0) FROM flows").fetchone()[0]
    process_recurring(conn)  # rattrape les versements dus à l'ouverture
    snapshot(conn)
    info = startup_info(conn, last_flow)
    conn.close()
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    print(logo(sys.stdout), end="")
    print(info + "\n")
    print("Tableau de bord : %s   (Ctrl+C pour arrêter)" % url)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------- ligne de commande
EPILOG = """exemples :
  ./cairn init examples/exemple.json    découvrir Cairn avec la base d'exemple
  ./cairn serve                         ouvrir le tableau de bord
  ./cairn status                        résumé du patrimoine dans le terminal
  ./cairn update --quiet                actualiser depuis un cron

variables d'environnement :
  CAIRN_DB          chemin de la base (défaut : data/cairn.db ; --db est prioritaire)
  CAIRN_PORT        port par défaut du tableau de bord (8765)
  CAIRN_PASSPHRASE  phrase de passe des exports chiffrés (sinon demandée)
  NO_COLOR          affichage sans couleur dans le terminal

Détail d'une commande : ./cairn help <commande>"""

# argparse n'existe qu'en anglais : titres et erreurs courantes traduits ici.
CLI_TITLES = {"options": "options", "optional arguments": "options", "positional arguments": "arguments"}
CLI_ERRORS = ((r"^argument ", ""),
              (r"the following arguments are required: ", "argument manquant : "),
              (r"unrecognized arguments: ", "argument inconnu : "),
              (r": invalid int value: (.*)", r" : nombre entier attendu, reçu \1"),
              (r": expected one argument", " : valeur manquante"))


class CliFormatter(argparse.RawDescriptionHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, "usage : " if prefix is None else prefix)

    def start_section(self, heading):
        super().start_section(CLI_TITLES.get(heading, heading))


class CliParser(argparse.ArgumentParser):
    def __init__(self, **kw):
        super().__init__(formatter_class=CliFormatter, add_help=False, **kw)
        self.add_argument("-h", "--help", action="help", help="affiche cette aide")
        # SUPPRESS : accepté avant ou après la commande, sans que l'un efface l'autre
        self.add_argument("--db", metavar="FICHIER", default=argparse.SUPPRESS, help="base à utiliser (défaut : CAIRN_DB ou data/cairn.db)")

    def print_help(self, file=None):
        if self.prog == "./cairn":  # aide générale seulement
            print(logo(file or sys.stdout), end="", file=file)
        super().print_help(file)

    def error(self, message):
        bad = re.search(r"invalid choice: '(.*?)'", message)
        if bad:
            near = difflib.get_close_matches(bad.group(1), COMMANDS, 1)
            message = "commande inconnue : %s%s" % (bad.group(1), " (tu voulais dire « %s » ?)" % near[0] if near else "")
        for pat, fr in CLI_ERRORS:
            message = re.sub(pat, fr, message)
        self.exit(2, "Erreur : %s\nAide : %s --help\n" % (message, self.prog))


COMMANDS = ("init", "import", "serve", "status", "update", "export", "help")


def cli_parser():
    """Retourne l'analyseur principal et ceux des commandes, par nom."""
    ap = CliParser(prog="./cairn", description="Cairn : suivi de patrimoine local.", epilog=EPILOG)
    sub = ap.add_subparsers(dest="cmd", title="commandes", metavar="<commande>")

    def add(name, summary, detail=""):
        return sub.add_parser(name, help=summary, description=summary[0].upper() + summary[1:] + "." + ("\n" + detail if detail else ""))
    p = add("init", "crée la base, vide ou à partir d'un fichier")
    p.add_argument("fichier", nargs="?", help="export ou fichier de saisie à charger (ex. examples/exemple.json)")
    p = add("import", "charge un export, chiffré ou non", "Refuse d'écraser une base qui contient des données, sauf avec --replace.")
    p.add_argument("fichier", help="export ou fichier de saisie à charger")
    p.add_argument("--replace", action="store_true", help="remplace la base actuelle, après une copie .bak")
    p = add("serve", "ouvre le tableau de bord dans le navigateur", "Reste actif jusqu'à Ctrl+C.")
    p.add_argument("-p", "--port", type=int, metavar="N", help="ce port ou rien (sans l'option : CAIRN_PORT ou 8765, puis les suivants s'il est pris)")
    p.add_argument("--no-browser", action="store_true", help="n'ouvre pas le navigateur")
    add("status", "affiche un résumé du patrimoine", "Ne consulte aucun site et n'enregistre ni cours ni versement.")
    p = add("update", "actualise les cours, les versements récurrents et la valeur du jour")
    p.add_argument("-q", "--quiet", action="store_true", help="n'affiche que ce qui est à vérifier (pratique dans un cron)")
    p = add("export", "exporte toute la base en JSON", "Le fichier se recharge avec import et se lit dans la version mobile.")
    p.add_argument("fichier", nargs="?", help="fichier à écrire (défaut : data/export-<date>.json)")
    p.add_argument("--encrypt", action="store_true", help="chiffre par une phrase de passe (demandée, ou CAIRN_PASSPHRASE)")
    p = add("help", "affiche l'aide générale ou celle d'une commande")
    p.add_argument("commande", nargs="?", choices=COMMANDS, metavar="commande", help="commande à détailler")
    return ap, sub.choices


def cli_log(msg, level="info", **kw):
    mark = {"step": "\n== ", "asset": "\n  ", "ok": "    ok  ", "fail": "    !!  ", "warn": "    ..  "}.get(level, "    ")
    print(mark + msg, flush=True)


class LiveLog:
    """Journal d'une actualisation dans un terminal : une ligne de progression réécrite sur place pendant les cours,
    puis leur tableau. Les essais de chaque source sont omis ; ce qui a échoué est repris par recap_lines."""
    def __init__(self, out):
        self.out, self.items, self.done, self.busy, self.live = out, [], 0, False, False

    def write(self, text):
        self.clear()
        print(text, file=self.out, flush=True)

    def clear(self):
        if self.live:
            self.out.write("\r\033[K")
            self.out.flush()
            self.live = False

    def progress(self, name=None):
        """Sans nom : simple attente. Toujours plus court que le terminal, sinon la ligne ne pourrait pas être effacée."""
        self.clear()
        room = columns() - 1
        if name is None:
            text = paint(self.out, DIM, cut("    en cours…", room))
        else:
            total, width = len(self.items), 20 if room >= 60 else 0
            head = "%s%d sur %d  " % ("  " if width else "", self.done + 1, total)
            text = "    " + gauge(self.out, self.done / total, width) + head + cut(name, room - 4 - width - len(head))
        self.out.write(text)
        self.out.flush()
        self.live = True

    def __call__(self, msg, level="info", **kw):
        if "items" in kw:
            self.items = [dict(x) for x in kw["items"]]
        for x in self.items:
            if x["asset"] == kw.get("item", {}).get("asset"):
                x.update(kw["item"])
        if level == "step":
            self.write("  " + paint(self.out, BOLD, msg))
            self.progress()
        elif level == "asset":
            self.busy = True
            self.progress(kw["current"])
        elif "item" in kw:  # cours reçu ou en échec
            self.busy, self.done = False, kw["done"]
            if self.done == len(self.items):
                self.write(self.table())
                self.progress()  # l'indice et les achats provisoires interrogent encore le réseau
        elif self.busy or self.items and "items" in kw:  # essais d'une source, nombre d'actifs : déjà dans la progression
            pass
        elif level in ("ok", "warn", "fail"):
            code, mark = {"ok": (GREEN, "✓"), "warn": (OCHRE, "!"), "fail": (RED, "✗")}[level]
            if os.sep not in msg:  # dates lisibles, sans toucher au chemin d'un fichier
                msg = re.sub(r"\b\d{4}-\d\d-\d\d\b", lambda m: fr_date(m.group()), msg)
            self.write("    %s %s" % (paint(self.out, code, mark), msg))
            self.progress()
        else:
            self.write("    " + paint(self.out, DIM, msg))
            self.progress()

    def table(self):
        rows = []
        for x in self.items:
            old, new = (x["before"] or {}).get("price"), x["after"]
            if x["state"] != "ok" or not new or new["price"] is None:
                rows.append((x["name"], "aucun cours", "", RED, ""))
                continue
            price = fmt_eur(new["price"]) if x["unit"] == "€" else ("%.2f" % new["price"]).replace(".", ",") + " " + x["unit"]
            change, code = "", DIM
            if old is None:
                change = "nouveau"
            elif old == new["price"]:
                change = "inchangé"
            elif old and x["unit"] != "%":  # la variation d'un taux en pourcentage de lui-même n'aurait pas de sens
                change, code = signed_pct(new["price"] / old - 1), GREEN if new["price"] > old else RED
            rows.append((x["name"], price, change, code, "" if new["date"] == today() else "cours du " + fr_date(new["date"])))
        p, c = (max(len(r[i]) for r in rows) for i in (1, 2))
        w = min(max(len(r[0]) for r in rows), max(columns() - p - c - 9, 12))
        return "\n".join(("    %s  %s  %s  %s" % (cut(name, w).ljust(w), price.rjust(p), paint(self.out, code, change.rjust(c)),
                                                paint(self.out, DIM, note if w + p + c + 10 + len(note) < columns() else ""))).rstrip()
                         for name, price, change, code, note in rows)


def cli_update_live():
    out, t0 = sys.stdout, time.time()
    header("Actualisation du " + fr_date(today()))
    log = LiveLog(out)
    try:
        r = update_all(log)
    except KeyboardInterrupt:
        log.clear()
        print("\n  Interrompu. Les cours déjà reçus sont enregistrés.")
        sys.exit(130)
    finally:
        log.clear()
    ok, fail = r["prices"]["ok"], r["prices"]["fail"]
    print("\n  %s, %s, %s %s" % (count(ok, "cours actualisé"), count(r["recurring_added"], "versement ajouté"),
                               paint(out, RED, count(fail, "échec")) if fail else "aucun échec", paint(out, DIM, "(%s)" % fmt_s(time.time() - t0))))
    lines = recap_lines(r["prices"])
    if lines:
        print("\n  " + paint(out, "1;" + OCHRE, "À vérifier") + "\n" + "\n".join("    " + l for l in lines) + "\n")
    else:
        print("  %s Rien à vérifier.\n" % paint(out, GREEN, "✓"))


def cli_update(quiet=False):
    if not quiet and pretty(sys.stdout):
        return cli_update_live()
    r = update_all(_nolog if quiet else cli_log)
    lines = recap_lines(r["prices"])
    if not quiet:
        print("\nVersements ajoutés : %d | cours mis à jour : %d | échecs : %d" % (r["recurring_added"], r["prices"]["ok"], r["prices"]["fail"]))
    if lines:
        print(("" if quiet else "\n") + "== À vérifier\n" + "\n".join("  " + l for l in lines))
    elif not quiet:
        print("Rien à vérifier.")


def status_table(v):
    """Résumé mis en page. Dans un terminal étroit, la part puis la plus-value de chaque compte laissent la place aux montants."""
    out, room = sys.stdout, columns()
    header("Patrimoine au " + fr_date(v["today"]))
    gains = [signed_pct(a["gain_pct"]) if a["track_perf"] and a["gain_pct"] is not None else "" for a in v["accounts"]]
    values = [fmt_eur(a["value"]) for a in v["accounts"]]
    total = fmt_eur(v["total"])
    n, g = max(map(len, values + [total])), max(map(len, gains + ["Plus-value"]))
    w = max(len(s) for s in [a["name"] for a in v["accounts"]] + ["Total des placements"])
    w = min(w, max(room - n - 5, 12))
    show_gain = w + n + g + 7 <= room
    show_share = show_gain and w + n + g + 27 <= room

    def row(name, value, gain="", share="", code=None, gain_code=DIM):
        cells = [cut(name, w).ljust(w), value.rjust(n)]
        cells = [paint(out, code, c) for c in cells] if code else cells
        if show_gain:
            cells.append(paint(out, gain_code, gain.rjust(g)))
        if show_share:
            cells.append(share)
        print(("  " + "  ".join(cells)).rstrip())
    row("Compte", "Valeur", "Plus-value", paint(out, DIM, "Part"), code=DIM)
    for a, value, gain in zip(v["accounts"], values, gains):
        part = a["value"] / v["total"] if v["total"] > 0 else 0
        row(a["name"], value, gain, "%s %3.0f %%" % (gauge(out, part, 12), 100 * part), gain_code=RED if gain.startswith("-") else GREEN)
    print("  " + paint(out, DIM, "─" * (w + n + 2 + (g + 2 if show_gain else 0) + (20 if show_share else 0))))
    row("Total des placements", total, code=BOLD)
    print()
    if v["tracked_gain_pct"] is not None:
        print("  Plus-value                   %s sur les comptes suivis" % paint(out, RED if v["tracked_gain"] < 0 else GREEN, "%s (%s)" % (
            fmt_eur(v["tracked_gain"]), signed_pct(v["tracked_gain_pct"]))))
    if v["history"]:
        print("  Dernière valeur enregistrée  %s" % fr_date(v["history"][-1]["date"]))
    stale = sorted({p["name"] for a in v["accounts"] for p in a["positions"] if p["stale"]})
    if stale:
        print("\n  %s\n    %s\n  Pour les actualiser : ./cairn update" % (paint(out, OCHRE, "! Cours de plus de 7 jours"), "\n    ".join(stale)))
    print()


def cli_status():
    conn = connect()
    try:
        v = build(conn)
    finally:
        conn.close()
    if not v["accounts"]:
        return print("Aucun compte dans la base (%s)." % DB)
    if pretty(sys.stdout):
        return status_table(v)
    rows = [(a["name"], fmt_eur(a["value"])) for a in v["accounts"]] + [("Total des placements", fmt_eur(v["total"]))]
    w, n = (max(len(r[i]) for r in rows) for i in (0, 1))
    for name, value in rows[:-1]:
        print("%s  %s" % (name.ljust(w), value.rjust(n)))
    print("-" * (w + n + 2))
    print("%s  %s" % (rows[-1][0].ljust(w), rows[-1][1].rjust(n)))
    if v["tracked_gain_pct"] is not None:
        print("\nPlus-value : %s (%s %%) sur les comptes suivis" % (fmt_eur(v["tracked_gain"]), ("%+.1f" % (100 * v["tracked_gain_pct"])).replace(".", ",")))
    if v["history"]:
        print("Dernière valeur enregistrée : %s" % fr_date(v["history"][-1]["date"]))
    stale = sorted({p["name"] for a in v["accounts"] for p in a["positions"] if p["stale"]})
    if stale:
        print("Cours de plus de 7 jours : %s (./cairn update)" % ", ".join(stale))


def main(argv=None):
    global DB
    ap, commands = cli_parser()
    a = ap.parse_args(argv)
    if "db" in a:
        DB = os.path.abspath(os.path.expanduser(a.db))
    if a.cmd in ("status", "update", "export") and not os.path.exists(DB):  # sinon une faute de frappe donnerait une base vide
        sys.exit("Base introuvable : %s\nCrée-la avec ./cairn init, ou indique son chemin avec --db." % DB)
    if a.cmd == "init":
        if a.fichier:
            import_json(a.fichier, welcome=True)
        elif os.path.exists(DB):
            print("La base existe déjà, rien n'a changé :", DB)
        else:
            connect().close()
            if pretty(sys.stdout):
                print(logo(sys.stdout), end="")
            done("Base vide créée : %s", DB)
            if pretty(sys.stdout):
                next_step("./cairn serve", "ouvrir le tableau de bord et ajouter un premier compte")
    elif a.cmd == "import":
        import_json(a.fichier, a.replace, ask=True)
    elif a.cmd == "serve":
        serve(a.port, not a.no_browser)
    elif a.cmd == "status":
        cli_status()
    elif a.cmd == "update":
        cli_update(a.quiet)
    elif a.cmd == "export":
        export_json(a.fichier or os.path.join(HERE, "data", "export-%s%s.json" % (today(), "-chiffre" if a.encrypt else "")), a.encrypt)
    else:
        commands.get(getattr(a, "commande", None), ap).print_help()


if __name__ == "__main__":
    main()

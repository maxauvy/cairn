"""Tests sans réseau : python3 -m unittest discover -s tests"""
import contextlib, http.client, importlib.util, io, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples", "exemple.json")


def run(db, *args, **env):
    e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", **env)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "cairn.py"), *args], capture_output=True, text=True, env=e)
    return r


def run_tty(db, *args, typed="", columns=90, script=False, **env):
    """Comme run, mais dans un pseudo-terminal. Rend (code de retour, texte brut avec ses codes d'échappement).
    script : lancée par un script sh, comme une tâche écrite par l'utilisateur."""
    import pty
    e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", TERM="xterm-256color", COLUMNS=str(columns), LINES="50", PYTHONIOENCODING="utf-8")
    for k in ("NO_COLOR", "FORCE_COLOR", "PYTHON_COLORS"):
        e.pop(k, None)
    e.update(env)
    cmd = [sys.executable, os.path.join(ROOT, "cairn.py"), *args]
    if script:
        cmd = ["sh", "-c", '"$@"; exit $?', "sh", *cmd]
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=e, start_new_session=True)
        os.close(slave)
        if typed:
            os.write(master, typed.encode())
        out = b""
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:  # Linux : le terminal est fermé
                break
            if not chunk:
                break
            out += chunk
        return p.wait(timeout=60), out.decode("utf-8").replace("\r\n", "\n")
    finally:
        os.close(master)


def on_screen(text):
    """Ce qui reste affiché, sans couleurs : une ligne réécrite sur place ne garde que son dernier contenu."""
    return re.sub(r"\033\[[\d;]*m", "", "\n".join(l.split("\r\033[K")[-1] for l in text.split("\n")))


def load_cairn():
    spec = importlib.util.spec_from_file_location("cairn_mod", os.path.join(ROOT, "cairn.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.db = os.path.join(self.d, "p.db")

    def test_roundtrip(self):
        self.assertEqual(run(self.db, "init", EX).returncode, 0)
        self.assertEqual(run(self.db, "update").returncode, 0)
        a = os.path.join(self.d, "a.json"); run(self.db, "export", a)
        db2 = os.path.join(self.d, "q.db")
        self.assertEqual(run(db2, "import", a).returncode, 0)
        b = os.path.join(self.d, "b.json"); run(db2, "export", b)
        ja, jb = json.load(open(a)), json.load(open(b))
        ja.pop("exported"); jb.pop("exported")
        self.assertEqual(ja, jb)

    def test_export_view_for_mobile(self):
        """L'export embarque le tableau de bord calculé (lu par mobile/) ; l'import l'ignore."""
        run(self.db, "init", EX); run(self.db, "update")
        a = os.path.join(self.d, "a.json"); run(self.db, "export", a)
        v = json.load(open(a))["view"]
        for k in ("today", "total", "accounts", "by_class", "history", "allocation", "projection", "tax", "milestones"):
            self.assertIn(k, v)
        self.assertEqual(v["today"], "2026-06-15")
        self.assertAlmostEqual(v["total"], sum(x["value"] for x in v["accounts"]), places=2)
        self.assertTrue(all("positions" in x for x in v["accounts"]))
        db2 = os.path.join(self.d, "q.db")
        self.assertEqual(run(db2, "import", a).returncode, 0)

    def test_rebuild_account(self):
        """Reconstitution : parts achetées au cours de chaque versement, valeur finale égale à la valeur actuelle."""
        c = load_cairn()
        closes = [("2026-01-01", 10.0), ("2026-02-01", 20.0), ("2026-03-01", 20.0)]
        flows, dates = [("2026-01-01", 100.0), ("2026-02-01", 100.0)], ["2026-01-01", "2026-02-01", "2026-03-01"]
        # 10 parts à 10 €, puis 5 parts à 20 € : 15 parts
        r = c.rebuild_account(flows, [(15, closes, [("2026-03-01", 20.0)])], 0, [], dates)
        self.assertEqual([round(v, 2) for _, v, _ in r], [100, 300, 300])
        self.assertEqual([m for *_, m in r], [1, 1, 1])
        # même compte sans lignes saisies, d'après la répartition des versements : ramené à la valeur actuelle
        r = c.rebuild_account(flows, [], 330, [(1.0, closes)], dates)
        self.assertEqual([round(v, 2) for _, v, _ in r], [110, 330, 330])
        # valeur seule : écart réparti régulièrement, sans vrai cours
        r = c.rebuild_account(flows, [], 210, [], dates)
        self.assertAlmostEqual(r[0][1], 100); self.assertAlmostEqual(r[-1][1], 210)
        self.assertEqual(r[-1][2], 0)
        # support sans cours en ligne : ligne droite entre prix d'achat et dernier cours
        r = c.rebuild_account(flows[:1], [(10, [], [("2026-01-01", 10.0), ("2026-03-02", 16.0)])], 0, [], ["2026-01-01", "2026-01-31", "2026-03-02"])
        self.assertEqual([round(v, 2) for _, v, _ in r], [100, 130, 160])

    def test_estimate_history(self):
        """L'estimation s'arrête avant le premier relevé réel, ne le modifie pas, s'exporte et s'efface."""
        run(self.db, "init", EX)
        e = dict(os.environ, CAIRN_DB=self.db, CAIRN_MOCK="1", PYTHONPATH=ROOT)
        def py(code, day):
            r = subprocess.run([sys.executable, "-c", "import cairn,json;c=cairn.connect();" + code], capture_output=True, text=True,
                               env=dict(e, CAIRN_TODAY=day), cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout) if r.stdout.strip() else None
        def rows(where):
            k = sqlite3.connect(self.db)
            try:
                return k.execute("SELECT * FROM account_history WHERE %s ORDER BY date, account" % where).fetchall()
            finally:
                k.close()
        snaps = lambda: sqlite3.connect(self.db).execute("SELECT * FROM snapshots WHERE date<'2026-06-16'").fetchall()
        py("cairn.snapshot(c)", "2026-06-15")
        real, before = rows("date='2026-06-15'"), snaps()
        self.assertTrue(real and all(r[3] == 0 for r in real))
        out = py("cairn.estimate_history(c);print(json.dumps(cairn.build(c)))", "2026-06-16")
        ev = out["evolution"]
        self.assertEqual(rows("date='2026-06-15' AND est=0"), real)
        self.assertEqual(snaps(), before)
        est = rows("est=1")
        self.assertTrue(est)
        self.assertTrue(all(r[0] < "2026-06-15" and r[2] >= 0 for r in est if r[1] in {x[1] for x in real}))
        cash = {a["id"] for a in out["accounts"] if a["kind"] in ("Livret", "Espèces", "CAT")}
        self.assertFalse(cash & {r[1] for r in est + real})
        self.assertTrue(ev["points"][0]["est"]); self.assertFalse(ev["points"][-1]["est"])
        last = ev["points"][-1]
        self.assertAlmostEqual(last["value"], sum(a["value"] for a in out["accounts"] if a["id"] not in cash and a["flows"]), places=1)
        self.assertAlmostEqual(last["value"], sum(last["kinds"].values()), places=2)
        # relancer donne le même résultat, et l'export le conserve
        py("cairn.estimate_history(c)", "2026-06-16")
        self.assertEqual(rows("est=1"), est)
        a = os.path.join(self.d, "e.json"); run(self.db, "export", a)
        with open(a, encoding="utf-8") as f:
            self.assertEqual(sum(1 for r in json.load(f)["account_history"] if r["est"]), len(est))
        py("cairn.clear_estimate(c)", "2026-06-16")
        self.assertEqual(rows("est=1"), [])
        self.assertEqual(rows("date='2026-06-15'"), real)

    def test_estimate_checks_last_close(self):
        """Une page FT dont la dernière clôture s'écarte du cours actuel est celle d'un autre titre : ignorée."""
        c = load_cairn()
        c.http_get = lambda *a, **k: '"symbol":"123" Price (EUR)'
        c.ft_history = lambda x, a, b: [("2026-01-02", 7.4), ("2026-01-05", 7.5)]
        asset = lambda p: dict(ticker="ft:funds/tearsheet/summary?s=X:EUR", price=p)
        self.assertEqual(c.ft_closes(asset(75.0), "2026-01-01"), [])
        self.assertEqual(len(c.ft_closes(asset(7.6), "2026-01-01")), 2)

    # Champs de 'view' lus par mobile/app.js en plus de ses accès directs O.<clé> (vérifiés automatiquement).
    # À compléter quand le mobile lit un champ de plus ; si un champ change de nom dans build(), ce test échoue.
    MOBILE_READS = (
        "today", "total", "tracked_invested", "tracked_gain", "tracked_gain_pct", "irr", "monthly", "incomplete",
        "by_class", "by_kind", "by_avail", "history[].date", "history[].total", "history[].est", "history[].tracked_invested",
        "accounts[].id", "accounts[].name", "accounts[].kind", "accounts[].avail", "accounts[].status", "accounts[].value",
        "accounts[].invested", "accounts[].gain", "accounts[].gain_pct", "accounts[].irr", "accounts[].cash", "accounts[].monthly",
        "accounts[].opened", "accounts[].maturity", "accounts[].note", "accounts[].track_perf", "accounts[].flows[].date",
        "accounts[].flows[].amount", "accounts[].flows[].label", "accounts[].institution", "accounts[].holder", "accounts[].joint_share",
        "accounts[].positions[].name", "accounts[].positions[].qty", "accounts[].positions[].price", "accounts[].positions[].price_date",
        "accounts[].positions[].value", "accounts[].positions[].gain", "accounts[].positions[].avg_cost", "accounts[].positions[].cls",
        "accounts[].positions[].isin", "accounts[].positions[].asset", "accounts[].positions[].source", "accounts[].positions[].stale", "accounts[].positions[].maturity", "accounts[].positions[].struct", "accounts[].positions[].struct.terms.start",
        "milestones[].date", "milestones[].account", "milestones[].account_id", "milestones[].kind", "milestones[].title", "milestones[].event",
        "milestones[].detail", "milestones[].overdue", "milestones[].days", "milestones[].value", "milestones[].start",
        "allocation.base", "allocation.amount", "allocation.out", "allocation.rows[].cls", "allocation.rows[].value",
        "allocation.rows[].pct", "allocation.rows[].target", "allocation.rows[].gap", "allocation.rows[].plan", "allocation.rows[].out",
        "scheduled.total", "scheduled.rows[].cls", "scheduled.rows[].amount", "scheduled.rows[].pct", "scheduled.rows[].target", "scheduled.rows[].target_pct",
        "projection.years", "projection.curve", "projection.final", "projection.final_real", "projection.contributed",
        "projection.monthly_contrib", "projection.goal", "projection.goal_real", "projection.goal_mode", "projection.goal_reached",
        "projection.points[].year", "projection.points[].nominal", "projection.points[].real", "projection.points[].low",
        "projection.points[].high", "projection.points[].contributed", "projection.maturities[].name", "projection.maturities[].value",
        "projection.maturities[].value_now", "projection.maturities[].account", "projection.maturities[].month", "projection.maturities[].struct",
        "settings.projection.inflation", "settings.projection.spread", "settings.projection.returns", "settings.projection.swr",
        "settings.limits.g_depots", "settings.limits.g_livrets", "settings.limits.g_titres", "settings.limits.g_fgap", "rates.due", "rates.change", "rates.checked",
        "settings.targets.band_abs", "settings.targets.band_rel",
        "tax.gross", "tax.tax", "tax.net", "tax.rows[].id", "tax.rows[].name", "tax.rows[].rule", "tax.rows[].net", "tax.rows[].tax",
        "tax.rows[].next", "tax.rows[].warnings",
        "benchmarks.cushion.value", "benchmarks.cushion.expenses", "benchmarks.cushion.months", "benchmarks.cushion.keep",
        "benchmarks.cushion.keep_months", "benchmarks.cushion.surplus", "benchmarks.horizon.year", "benchmarks.horizon.years",
        "benchmarks.horizon.low", "benchmarks.horizon.high", "benchmarks.horizon.profile", "benchmarks.horizon.source",
        "benchmarks.risky", "benchmarks.risky_target", "benchmarks.concentration.line_max", "benchmarks.concentration.unlisted",
        "benchmarks.concentration.unlisted_max", "benchmarks.concentration.unlisted_over", "benchmarks.concentration.top",
        "benchmarks.concentration.lines[].name", "benchmarks.concentration.lines[].cls", "benchmarks.concentration.lines[].pct",
        "benchmarks.concentration.lines[].accounts", "benchmarks.ceilings.pea_combined", "benchmarks.ceilings.unknown",
        "benchmarks.ceilings.rows[].id", "benchmarks.ceilings.rows[].name", "benchmarks.ceilings.rows[].label",
        "benchmarks.ceilings.rows[].cap", "benchmarks.ceilings.rows[].base", "benchmarks.ceilings.rows[].left",
        "benchmarks.ceilings.rows[].monthly", "benchmarks.ceilings.rows[].full", "benchmarks.ceilings.rows[].when",
        "benchmarks.ceilings.rows[].guessed", "benchmarks.guarantees.over", "benchmarks.guarantees.missing",
        "benchmarks.guarantees.rows[].institution", "benchmarks.guarantees.rows[].known", "benchmarks.guarantees.rows[].label",
        "benchmarks.guarantees.rows[].cap", "benchmarks.guarantees.rows[].value", "benchmarks.guarantees.rows[].excess",
        "benchmarks.guarantees.rows[].accounts", "benchmarks.guarantees.rows[].people[].who",
        "benchmarks.guarantees.rows[].people[].label", "benchmarks.guarantees.rows[].people[].value",
        "benchmarks.guarantees.rows[].people[].excess",
        "evolution.soft", "evolution.info.missing", "evolution.points[].date", "evolution.points[].est", "evolution.points[].value",
        "evolution.points[].invested", "evolution.points[].paid", "evolution.points[].kinds",
        "income.total", "income.last12", "accounts[].paid_out", *("compare.periods[]." + k for k in "year gain rate livret.gain livret.diff livret.rate index.gain index.diff index.rate curve".split()),
        *("compare.periods[].rows[]." + k for k in "id name closed gain livret index".split()), "fees.base", "fees.yearly", "fees.contract", "fees.support", "fees.impact", "fees.years", "fees.missing",
        "income.labels", "income.years[].year", "income.years[].total", "income.years[].kinds", "income.accounts[].name",
        "income.accounts[].rate", "wealth.points[].net", "wealth.points[].debt", "wealth.any", "wealth.net", "wealth.property", "wealth.debt", "wealth.properties[].name", "wealth.properties[].usage_label",
        "wealth.properties[].share", "wealth.properties[].stale", "wealth.properties[].value_date", "wealth.properties[].mine", "wealth.properties[].net",
        "wealth.properties[].debt", "wealth.loans[].id", "wealth.loans[].first", "wealth.loans[].name", "wealth.loans[].rate", "wealth.loans[].share", "wealth.loans[].end",
        "wealth.loans[].balance", "wealth.loans[].monthly",
        "month.date", "month.delta", "month.split.deposits", "month.split.gain", "month.split.paid_out", "month.split.other",
        *("years[]." + k for k in "year partial est deposits withdrawals income start end gain since rate".split()),
        *("years[].accounts[]." + k for k in "name tracked est deposits withdrawals income start end gain since".split()),
        *("retirement." + k for k in "start now months years spend pension income pension_start wait tax draw max_years undated".split()),
        *("retirement.points[]." + k for k in "m month mid low high crash".split()),
        *("retirement.locked[]." + k for k in "name month value".split()),
        *("retirement.scenarios.%s.%s" % (s, k) for s in ("mid", "low", "high", "crash") for k in "start months until covers stuck spend".split()),
        "settings.projection.retire_return",
    )

    def test_ids_are_unique(self):
        """Un identifiant en double attache l'action d'un bouton à un autre. Seules exceptions : les formulaires de #opForm
        ou de #oBody, qui se remplacent et ne sont jamais présents ensemble."""
        import re, collections
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
            ids = collections.Counter(re.findall(r'\bid="([\w-]+)"', f.read()))
        exclusive = {"dlgT", "iD", "iM", "iK", "iS", "iN", "iB", "oA", "oM", "oD", "oAs"}
        self.assertEqual(sorted(k for k, n in ids.items() if n > 1 and k not in exclusive and not k.endswith("-")), [])

    def test_mobile_reads_fields_present_in_export(self):
        """Contrat export ↔ version mobile : chaque champ que mobile/app.js lit existe dans 'view'."""
        import re
        run(self.db, "init", EX)
        code = ("import cairn;c=cairn.connect();cairn.update_benchmark(c);"
                "cairn.do_op(c,{'type':'settings','key':'targets','value':{'targets':{'Actions':50,'Fonds euros':30,'Immobilier':20},"
                "'expenses':2000,'horizon':2040}});"
                "cairn.do_op(c,{'type':'settings','key':'projection','value':{'goal':100000,'retire_year':2035,'pension':500}});"
                "cairn.do_op(c,{'type':'editaccount','account':'per','maturity':'2050-06-01'});"
                "c.execute(\"INSERT OR REPLACE INTO snapshots(date,total,tracked_value,tracked_invested) VALUES('2026-05-10',100,90,80)\");c.commit();"
                "cairn.do_op(c,{'type':'income','account':'scpi','date':'2026-03-01','amount':20,'kind':'scpi','dest':'out'});"
                "cairn.do_op(c,{'type':'valuations','date':'2026-06-15','rows':[{'kind':'cash','account':'livret','value':5000}]});"
                "cairn.do_op(c,{'type':'saveproperty','name':'Maison','usage':'principale','value':300000});"
                "cairn.do_op(c,{'type':'saveloan','name':'Prêt','rate':2,'payment':900,'end':'2040-01-05','property':1});"
                "cairn.estimate_history(c)")
        e = dict(os.environ, CAIRN_DB=self.db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        self.assertEqual(subprocess.run([sys.executable, "-c", code], capture_output=True, env=e, cwd=ROOT).returncode, 0)
        a = os.path.join(self.d, "a.json"); run(self.db, "export", a)
        with open(a, encoding="utf-8") as f:
            v = json.load(f)["view"]
        with open(os.path.join(ROOT, "mobile", "app.js"), encoding="utf-8") as f:
            direct = set(re.findall(r"\bO\.([a-z_]+)", f.read()))
        missing = sorted(k for k in direct if k not in v)
        for path in self.MOBILE_READS:
            nodes = [v]
            for part in path.split("."):
                key, many = part[:-2] if part.endswith("[]") else part, part.endswith("[]")
                nxt = []
                for n in nodes:
                    if not isinstance(n, dict) or key not in n:
                        missing.append(path); nxt = []; break
                    if many:
                        nxt += n[key] if n[key] else []
                    elif n[key] is not None:
                        nxt.append(n[key])
                else:
                    if many and not nxt:
                        self.fail("liste vide dans les données de test, champ non vérifié : " + path)
                    nodes = nxt
                    continue
                break
        self.assertEqual(missing, [], "champs lus par mobile/app.js absents de l'export")
        self.assertEqual(v["meta"].get("releve:livret:"), "2026-06-15")  # date d'un relevé : lue par lateValues()

    def test_encrypted_export_roundtrip(self):
        """export --encrypt : rien de lisible dans le fichier ; import le restaure avec la bonne phrase de passe seulement."""
        run(self.db, "init", EX)
        c = os.path.join(self.d, "c.json"); a = os.path.join(self.d, "a.json")
        self.assertEqual(run(self.db, "export", c, "--encrypt", CAIRN_PASSPHRASE="phrase de passe de test").returncode, 0)
        run(self.db, "export", a)
        with open(c, encoding="utf-8") as fh:
            raw = fh.read()
        self.assertEqual(json.loads(raw)["format"], "cairn-chiffre")
        with open(a, encoding="utf-8") as fh:
            self.assertIn("PEA exemple", fh.read())  # présent en clair
        self.assertNotIn("PEA exemple", raw)  # l'espace n'existe pas en base64 : pas de coïncidence possible
        db2 = os.path.join(self.d, "q.db")
        r = run(db2, "import", c, CAIRN_PASSPHRASE="mauvaise phrase de passe")
        self.assertNotEqual(r.returncode, 0); self.assertIn("phrase de passe incorrecte", r.stderr)
        self.assertEqual(run(db2, "import", c, CAIRN_PASSPHRASE="  phrase de passe de test ").returncode, 0)
        b = os.path.join(self.d, "b.json"); run(db2, "export", b)
        ja, jb = json.load(open(a)), json.load(open(b))
        self.assertEqual(ja["accounts"], jb["accounts"]); self.assertEqual(ja["flows"], jb["flows"])
        r = run(self.db, "export", c, "--encrypt", CAIRN_PASSPHRASE="courte")
        self.assertNotEqual(r.returncode, 0); self.assertIn("trop courte", r.stderr)

    def test_aes_gcm_vectors(self):
        """AES-256 (FIPS-197, annexe C.3) et GCM (cas de test 13 et 14 de la spécification GCM)."""
        m = load_cairn()
        k = bytes(range(32))
        self.assertEqual(m._aes_block(m._aes256_keys(k), 0x00112233445566778899aabbccddeeff), 0x8ea2b7ca516745bfeafc49904b496089)
        self.assertEqual(m._gcm(bytes(32), bytes(12), b"")[1].hex(), "530f8afbc74536b9a963b4f1c4cb738b")
        ct, tag = m._gcm(bytes(32), bytes(12), bytes(16))
        self.assertEqual((ct + tag).hex(), "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")
        with self.assertRaises(ValueError):
            m._gcm(bytes(32), bytes(12), ct, decrypt=True, tag=bytes(16))

    @unittest.skipUnless(shutil.which("node"), "node absent")
    def test_encryption_matches_webcrypto(self):
        """Même format des deux côtés : Python ↔ tableau de bord (encryptExport) ↔ mobile (decryptExport), via WebCrypto."""
        m = load_cairn()
        text = json.dumps({"format": "cairn-export", "accounts": [], "note": "é€ " * 500}, ensure_ascii=False)
        pw = "phrase-de-passe-commune"
        js = r"""
import fs from "node:fs";
const [html, app, inp, pw] = process.argv.slice(2);
const grab = (f, a, b) => { const s = fs.readFileSync(f, "utf8"), i = s.indexOf(a); return s.slice(i, s.indexOf(b, i)); };
globalThis.window = globalThis;
const {encryptExport, decryptExport} = new Function(grab(html, "const ENC_FORMAT=", "function genPass") +
  grab(app, "const unb64", "const storedEnc") + "return {encryptExport, decryptExport}")();
const fromPy = await decryptExport(JSON.parse(fs.readFileSync(inp, "utf8")), pw);
process.stdout.write(JSON.stringify({fromPy, toPy: await encryptExport(fromPy, pw)}));
"""
        f, script = os.path.join(self.d, "py.json"), os.path.join(self.d, "rt.mjs")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(m.encrypt_export(text, pw))
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(js)
        r = subprocess.run(["node", script, os.path.join(ROOT, "index.html"), os.path.join(ROOT, "mobile", "app.js"), f, pw],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["fromPy"], text)
        self.assertEqual(m.decrypt_export(json.loads(out["toPy"]), pw), text)

    def test_refuse_then_replace(self):
        run(self.db, "init", EX)
        self.assertNotEqual(run(self.db, "import", EX).returncode, 0)
        self.assertEqual(run(self.db, "import", EX, "--replace").returncode, 0)
        self.assertTrue(any(f.startswith("p.db.bak-") for f in os.listdir(self.d)))

    def test_recurring_added(self):
        run(self.db, "init", EX)
        r = run(self.db, "update")
        self.assertIn("Versements ajoutés : 10", r.stdout)  # 5 mois PER + 5 mois SCPI (fév-juin)


class Objectifs(unittest.TestCase):
    """Allocation cible, projection, fiscalité : fonctions pures, appelées en direct."""

    @classmethod
    def setUpClass(cls):
        os.environ["CAIRN_TODAY"] = "2026-06-15"
        sys.path.insert(0, ROOT)
        import cairn
        cls.c = cairn

    def test_fill_gaps_most_behind_first(self):
        x = self.c.fill_gaps({"A": 300, "B": 700}, {"A": 0.5, "B": 0.5}, 200)
        self.assertAlmostEqual(x["A"], 200)
        self.assertAlmostEqual(x["B"], 0)
        x = self.c.fill_gaps({"A": 300, "B": 700}, {"A": 0.5, "B": 0.5}, 600)  # comble l'écart puis suit les cibles
        self.assertAlmostEqual(x["A"], 500, places=3)
        self.assertAlmostEqual(x["B"], 100, places=3)
        x = self.c.fill_gaps({}, {"A": 0.25, "B": 0.75}, 100)  # rien encore : suit les cibles
        self.assertAlmostEqual(x["B"], 75, places=3)

    def test_allocation_ignores_classes_without_target(self):
        a = self.c.allocation({"Actions": 400, "Fonds euros": 600, "Livrets": 5000}, {"targets": {"Actions": 60, "Fonds euros": 40}, "contrib": "100"})
        self.assertEqual(a["base"], 1000)
        row = {r["cls"]: r for r in a["rows"]}
        self.assertAlmostEqual(row["Actions"]["gap"], 200)
        self.assertIsNone(row["Livrets"]["target"])
        self.assertAlmostEqual(row["Actions"]["plan"], 100)
        self.assertIsNone(self.c.allocation({"Actions": 1}, {"targets": {}}))

    def test_allocation_one_off_amount(self):
        cfg = {"targets": {"Actions": 50, "Fonds euros": 50}}
        a = self.c.allocation({"Actions": 400, "Fonds euros": 600}, cfg)
        self.assertEqual((a["amount"], [r["plan"] for r in a["rows"]]), (0, [0, 0]))  # rien de saisi : rien à répartir
        self.assertAlmostEqual(a["needed"], 200)
        a = self.c.allocation({"Actions": 400, "Fonds euros": 600}, dict(cfg, contrib=a["needed"]))
        self.assertTrue(all(abs(r["after_pct"] - 0.5) < 1e-6 for r in a["rows"]))

    def test_rebalancing_band_5_25(self):
        # Actions 56 % pour 50 % visés : au-delà de 5 points ; Obligations 8 % pour 10 % : au-delà de 2,5 points (25 % de 10)
        a = self.c.allocation({"Actions": 560, "Obligations": 80, "Fonds euros": 360}, {"targets": {"Actions": 50, "Obligations": 10, "Fonds euros": 40}})
        row = {r["cls"]: r for r in a["rows"]}
        self.assertAlmostEqual(row["Obligations"]["band"], 0.025)
        self.assertEqual(sorted(a["out"]), ["Actions"])  # Obligations : 2 points d'écart, dans la tolérance
        a = self.c.allocation({"Actions": 600, "Obligations": 70, "Fonds euros": 330}, {"targets": {"Actions": 50, "Obligations": 10, "Fonds euros": 40}, "band_abs": 15})
        self.assertEqual(a["out"], ["Obligations"])  # seuil absolu relevé : Actions dans la tolérance, Obligations à 3 points
        a = self.c.allocation({"Actions": 900, "Fonds euros": 100}, {"targets": {"Actions": 50, "Fonds euros": 50}, "band_abs": 0, "band_rel": 0})
        self.assertEqual(a["out"], [])  # seuils à 0 : désactivé

    def test_benchmarks_cushion_and_horizon(self):
        accts = [dict(kind="Livret", avail="Immédiat", value=9000, maturity=None),
                 dict(kind="PER", avail="Bloqué", value=20000, maturity="2031-09-01"),
                 dict(kind="PEA", avail="Disponible", value=21000, maturity=None)]
        by_cls = {"Livrets": 9000, "Actions": 30000, "Fonds euros": 11000}
        b = self.c.benchmarks(accts, by_cls, {"expenses": "2 000", "targets": {"Actions": 70, "Fonds euros": 30}})
        self.assertAlmostEqual(b["cushion"]["months"], 4.5)
        self.assertEqual((b["cushion"]["keep"], b["cushion"]["surplus"]), (12000, 0))  # 6 mois par défaut : rien à déplacer
        c = self.c.benchmarks(accts, by_cls, {"expenses": 2000, "cushion_months": "3"})["cushion"]
        self.assertEqual((c["keep"], c["surplus"]), (6000, 3000))
        self.assertIsNone(self.c.benchmarks(accts, by_cls, {})["cushion"]["surplus"])  # dépenses non saisies
        self.assertEqual((b["horizon"]["year"], b["horizon"]["source"], b["horizon"]["profile"]), (2031, "PER", "équilibré"))
        self.assertAlmostEqual(b["risky"], 0.6)
        self.assertAlmostEqual(b["risky_target"], 0.7)
        b = self.c.benchmarks(accts, by_cls, {"horizon": 2050})
        self.assertEqual((b["horizon"]["source"], b["horizon"]["profile"], b["horizon"]["high"]), ("réglage", "dynamique", 1.0))
        self.assertIsNone(b["cushion"]["months"])
        self.assertEqual(self.c.benchmarks(accts, by_cls, {"horizon": 2027})["horizon"]["profile"], "prudent")

    def test_guess_ceiling(self):
        g = self.c.guess_ceiling
        self.assertEqual([g(dict(name=n, kind=k)) for n, k in [("Livret A Banque", "Livret"), ("Mon LDDS", "Livret"), ("LEP", "Livret"),
                          ("PEA-PME", "PEA"), ("PEA Bourso", "PEA"), ("Livret Avenir", "Livret"), ("Livret A", "AV")]],
                         ["livretA", "ldds", "lep", "peapme", "pea", None, None])
        self.assertEqual(g(dict(name="Livret A", kind="Livret", ceiling="none")), None)  # choix de la fiche prioritaire
        self.assertEqual(g(dict(name="Épargne", kind="Livret", ceiling="ldds")), "ldds")
        self.assertEqual(g(dict(name="Livret Bleu (Crédit Mutuel)", kind="Livret")), "livretA")

    def test_livret_enfant(self):
        """Plafond, garantie, taux net de flat tax en projection jusqu'à l'échéance, puis retour à la cible."""
        c = self.c
        self.assertEqual(c.guess_ceiling(dict(name="Livret Enfant", kind="Livret")), "enfant")
        c.DB = os.path.join(tempfile.mkdtemp(), "e.db")
        conn = c.connect()
        self.addCleanup(conn.close)
        c._load_seed(conn, dict(accounts=[dict(id="e", name="Livret Enfant", kind="Livret", avail="Immédiat", track_perf=0)],
                                assets=[dict(id="es", name="Livret Enfant", cls="Livrets", source="manual")],
                                positions=[dict(account="e", asset="es", qty=1600, price=1, price_date=c.today())]))
        edit = lambda **k: c.apply_op(conn, dict(k, type="editaccount", account="e"))
        after = lambda: c.build(conn)["projection"]["points"][1]["nominal"]
        self.assertAlmostEqual(after(), 1600 * 1.017, places=2)  # sans taux : celui de la classe
        edit(rate="5,75")
        o = c.build(conn)
        self.assertAlmostEqual(o["accounts"][0]["rate_net"], 5.75 * 0.686)
        self.assertAlmostEqual(after(), 1600 * (1 + 0.0575 * 0.686), places=2)
        self.assertEqual(o["projection"]["maturities"], [])  # sans échéance : rien au calendrier
        self.assertTrue(o["benchmarks"]["ceilings"]["rows"][0]["full"])
        self.assertEqual(o["benchmarks"]["guarantees"]["rows"][0]["scheme"], "depots")
        edit(maturity=c.add_years(c.D(c.today()), 1).isoformat())
        o = c.build(conn)
        self.assertEqual(len(o["projection"]["maturities"]), 1)
        self.assertIn("Livret", o["milestones"][0]["title"])
        p = o["projection"]["points"]
        self.assertAlmostEqual(p[2]["nominal"] / p[1]["nominal"], 1.017, places=5)  # ensuite, le taux de la classe
        edit(ceiling="ldds")
        self.assertEqual(c.build(conn)["accounts"][0]["rate_net"], 5.75)  # livret exonéré
        with self.assertRaises(ValueError):
            edit(rate=50)
        edit(rate="")
        self.assertIsNone(c.build(conn)["accounts"][0]["rate_net"])
        edit(rate=3)
        edit(kind="Espèces")
        self.assertIsNone(conn.execute("SELECT rate FROM accounts").fetchone()["rate"])

    def test_ceilings(self):
        accts = [dict(id="la", name="Livret A", kind="Livret", value=21950, deposits=20000, monthly=300, ceiling=None),
                 dict(id="ld", name="LDDS", kind="Livret", value=12100, deposits=12000, monthly=0, ceiling=None),
                 dict(id="pea", name="PEA", kind="PEA", value=90000, deposits=140000, monthly=0, ceiling=None),
                 dict(id="pme", name="PEA-PME", kind="PEA", value=50000, deposits=90000, monthly=0, ceiling=None)]
        r = self.c.ceilings(accts)
        row = {x["id"]: x for x in r["rows"]}
        self.assertEqual(row["la"]["when"], "2026-10-15")  # 1 000 € restants à 300 €/mois : 4 mois
        self.assertTrue(row["ld"]["full"])  # intérêts capitalisés au-delà du plafond
        self.assertEqual(row["pea"]["left"], 10000)  # sur les versements, pas la valeur
        self.assertEqual((r["pea_combined"]["used"], r["pea_combined"]["full"]), (230000, True))
        self.assertEqual(r["unknown"], [])
        r = self.c.ceilings([dict(id="x", name="Livret Avenir", kind="Livret", value=30000, deposits=0, ceiling=None),
                             dict(id="y", name="CSL", kind="Livret", value=30000, deposits=0, ceiling="none")])
        self.assertEqual((r["rows"], r["unknown"]), ([], ["Livret Avenir"]))

    def test_edit_account_name_and_kind(self):
        db = self.c.DB
        self.addCleanup(setattr, self.c, "DB", db)
        self.c.DB = os.path.join(tempfile.mkdtemp(), "t.db")
        conn = self.c.connect()
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO accounts(id,name,kind,avail,ceiling) VALUES('x','Ancien','PEA','Disponible','peapme')")
        edit = lambda **k: self.c.do_op(conn, dict(type="editaccount", account="x", **k))
        row = lambda: tuple(conn.execute("SELECT name,kind,ceiling,track_perf FROM accounts").fetchone())
        edit(name=" Nouveau ")
        self.assertEqual(row(), ("Nouveau", "PEA", "peapme", 1))
        edit(kind="PEA")  # type inchangé : réglages conservés
        self.assertEqual(row(), ("Nouveau", "PEA", "peapme", 1))
        edit(kind="Livret")
        self.assertEqual(row(), ("Nouveau", "Livret", None, 0))
        for bad in (dict(name="  "), dict(kind="Inconnu")):
            with self.assertRaises(ValueError):
                edit(**bad)
        self.assertEqual(row(), ("Nouveau", "Livret", None, 0))

    def test_guarantees(self):
        A = lambda id, kind, value, inst=None, cash=0.0, positions=(), **kw: dict(dict(id=id, name=id, kind=kind, value=value, institution=inst,
                                                                                  cash=cash, positions=list(positions), guarantee=None, ceiling=None), **kw)
        accts = [A("Livret A", "Livret", 22950, "Banque X"), A("LDDS", "Livret", 12000, "banque x "),
                 A("Livret+", "Livret", 60000, "Banque X", positions=[dict(cls="Livrets", value=60000)]), A("CAT", "CAT", 50000, "Banque X", cash=50000),
                 A("PEA", "PEA", 120000, "Banque X", cash=5000, positions=[dict(cls="Actions", value=115000)]),
                 A("AV1", "AV", 50000, "Assureur Y"), A("AV2", "AV", 40000, "Assureur Y"),
                 A("PER", "PER", 30000, "Banque X", guarantee="fgdr", cash=0, positions=[dict(cls="Actions", value=30000)]),
                 A("SCPI", "SCPI", 20000, "Gérant"), A("Seul", "Espèces", 3000)]
        g = self.c.guarantees(accts)
        row = {(x["scheme"], x["institution"].lower().strip()): x for x in g["rows"]}
        self.assertAlmostEqual(row[("livrets", "banque x")]["value"], 34950)  # établissement comparé sans casse ni espaces
        self.assertAlmostEqual(row[("depots", "banque x")]["excess"], 15000)  # 60 000 + 50 000 + 5 000 d'espèces du PEA
        self.assertAlmostEqual(row[("titres", "banque x")]["value"], 145000)  # PEA + PER bancaire : pas d'alerte sur les titres
        self.assertAlmostEqual(row[("fgap", "assureur y")]["excess"], 20000)  # 70 000 € tous contrats confondus
        self.assertNotIn(("fgap", "gérant"), row)  # SCPI : aucune garantie
        self.assertEqual(sorted(x["scheme"] for x in g["over"]), ["depots", "fgap"])
        self.assertEqual(g["missing"], ["Seul"])

    def test_guarantees_joint_and_partner(self):
        A = lambda id, kind, value, inst, holder=None: dict(id=id, name=id, kind=kind, value=value, institution=inst, holder=holder,
                                                           cash=value, positions=[], guarantee=None, ceiling=None)
        # compte joint de 120 000 € : 60 000 € chacun, ajoutés aux 70 000 € de livret à toi -> 30 000 € au-delà pour toi seul
        g = self.c.guarantees([A("Joint", "Espèces", 120000, "Banque X", "joint"), A("Livret", "Livret", 70000, "Banque X"),
                               A("AV couple", "AV", 150000, "Assureur Y", "joint"), A("AV conjoint", "AV", 60000, "Assureur Y", "partner")])
        row = {x["scheme"]: x for x in g["rows"]}
        p = {x["who"]: x for x in row["depots"]["people"]}
        self.assertEqual((p["me"]["value"], p["partner"]["value"], row["depots"]["excess"]), (130000, 60000, 30000))
        self.assertEqual(row["depots"]["cap_total"], 200000)
        p = {x["who"]: x for x in row["fgap"]["people"]}  # co-souscription : 75 000 € chacun, + 60 000 € au conjoint
        self.assertEqual((p["me"]["excess"], p["partner"]["excess"]), (5000, 65000))
        self.assertEqual(self.c.guarantees([A("Seul", "Espèces", 120000, "Banque X")])["rows"][0]["excess"], 20000)

    def test_guarantees_uneven_joint(self):
        A = lambda id, value, share=None: dict(id=id, name=id, kind="Espèces", value=value, institution="Banque X", holder="joint",
                                              joint_share=share, cash=value, positions=[], guarantee=None, ceiling=None)
        row = self.c.guarantees([A("Joint", 200000, 70)])["rows"][0]  # 140 000 € à toi, 60 000 € au conjoint
        p = {x["who"]: x for x in row["people"]}
        self.assertAlmostEqual(p["me"]["excess"], 40000)
        self.assertAlmostEqual(p["partner"]["excess"], 0)
        self.assertEqual(row["accounts"], ["Joint (joint, 70/30)"])
        self.assertEqual(self.c.guarantees([A("Joint", 200000)])["rows"][0]["excess"], 0)  # vide : parts égales
        row = self.c.guarantees([A("Joint", 120000, 100)])["rows"][0]
        self.assertEqual(([x["who"] for x in row["people"]], row["excess"]), (["me"], 20000))  # part nulle : le conjoint disparaît

    def test_concentration(self):
        pos = lambda asset, cls, v, single: dict(asset=asset, name=asset, cls=cls, value=v, single=single)
        accts = [dict(name="PEA", positions=[pos("LVMH", "Actions", 15000, True), pos("ETF", "Actions", 60000, False)]),
                 dict(name="CTO", positions=[pos("LVMH", "Actions", 5000, True), pos("Crowd", "Non coté", 8000, True)])]
        c = self.c.concentration(accts, {"Actions": 80000, "Non coté": 8000, "Livrets": 12000}, {"line_max": 10, "unlisted_max": 5})
        self.assertEqual([(x["asset"], x["accounts"]) for x in c["lines"]], [("LVMH", ["PEA", "CTO"])])  # 20 %, l'ETF n'est pas compté
        self.assertAlmostEqual(c["unlisted"], 0.08)
        self.assertTrue(c["unlisted_over"])
        self.assertEqual(self.c.concentration(accts, {"Actions": 80000, "Non coté": 8000, "Livrets": 12000}, {"line_max": 0})["lines"], [])

    def _acct(self, kind, value, invested, opened, **kw):
        return dict(dict(id=kind, name=kind, kind=kind, value=value, invested=invested, opened=opened, track_perf=1, status="ok"), **kw)

    def _tax(self, *accts, **cfg):
        return {r["kind"]: r for r in self.c.tax_estimate(list(accts), dict(self.c.DEFAULTS["tax"], **cfg))["rows"]}

    def test_tax_pea(self):
        r = self._tax(self._acct("PEA", 15000, 10000, "2020-01-01"))["PEA"]
        self.assertAlmostEqual(r["tax"], 5000 * 0.186)
        r = self._tax(self._acct("PEA", 15000, 10000, "2023-01-01"))["PEA"]
        self.assertAlmostEqual(r["tax"], 5000 * 0.314)

    def test_tax_av_8y_abattement(self):
        r = self._tax(self._acct("AV", 30000, 20000, "2015-01-01"))["AV"]
        self.assertAlmostEqual(r["tax"], (10000 - 4600) * 0.075 + 10000 * 0.172)
        r = self._tax(self._acct("AV", 30000, 20000, "2015-01-01"), couple=True)["AV"]
        self.assertAlmostEqual(r["tax"], (10000 - 9200) * 0.075 + 10000 * 0.172)
        r = self._tax(self._acct("AV", 30000, 20000, "2022-01-01"))["AV"]
        self.assertAlmostEqual(r["tax"], 10000 * (0.128 + 0.172))

    def _out(self, amount, *accts, **cfg):
        """Simulation de retrait, par type de compte."""
        accts = [dict(dict(avail="Disponible", maturity=None, flows=[], positions=[]), **a) for a in accts]
        cushion = dict(value=sum(a["value"] for a in accts if a["avail"] == "Immédiat"), expenses=1000, keep_months=6, keep=6000)
        o = dict(accounts=accts, settings=dict(tax=dict(self.c.DEFAULTS["tax"], **cfg)), benchmarks=dict(cushion=cushion))
        rows = self.c.withdrawal(o, amount)["rows"]
        for r in rows:
            self.assertAlmostEqual(r["gross"] - (r["tax"] or 0), r["net"])
        return {r["kind"]: r for r in rows}, [r["kind"] for r in rows]

    def test_withdrawal_rates(self):
        r = self._out(1000, self._acct("PEA", 15000, 10000, "2020-01-01"))[0]["PEA"]
        self.assertAlmostEqual(r["gross"], 1000 / (1 - 0.186 / 3), 4)
        self.assertAlmostEqual(r["left"], 15000 - r["gross"])
        self.assertIsNone(r["wait"])
        # moins de 5 ans : tout sort, et attendre coûte moins
        r = self._out(1000, self._acct("PEA", 15000, 10000, "2023-01-01"))[0]["PEA"]
        self.assertTrue(r["closes"])
        self.assertAlmostEqual(r["tax"], 5000 * 0.314)
        self.assertEqual((r["left"], r["missing"]), (0, 0))
        self.assertEqual(r["wait"]["date"], "2028-01-01")
        self.assertAlmostEqual(r["wait"]["tax"], 1000 / (1 - 0.186 / 3) - 1000, 4)

    def test_withdrawal_av(self):
        old = self._acct("AV", 30000, 20000, "2015-01-01")
        r = self._out(9000, old)[0]["AV"]  # 3 000 € de gains environ : sous l'abattement
        self.assertAlmostEqual(r["tax"], r["gross"] / 3 * 0.172, 4)
        r = self._out(21000, old)[0]["AV"]
        self.assertAlmostEqual(r["tax"], (r["gross"] / 3 - 4600) * 0.075 + r["gross"] / 3 * 0.172, 4)
        self.assertAlmostEqual(r["net"], 21000, 4)
        r = self._out(9000, dict(old, flows=[dict(date="2026-02-01", amount=-500)]))[0]["AV"]
        self.assertIn("entamé", " ".join(r["notes"]))
        r = self._out(9000, self._acct("AV", 30000, 20000, "2019-01-01"))[0]["AV"]
        self.assertAlmostEqual(r["tax"], r["gross"] / 3 * 0.3, 4)
        self.assertEqual(r["wait"]["years"], 8)
        self.assertLess(r["wait"]["tax"], r["tax"])

    def test_withdrawal_order_and_limits(self):
        r, order = self._out(2000, self._acct("PER", 12000, 10000, "2024-01-01", avail="Bloqué"), self._acct("CTO", 9000, 6000, "2020-01-01"),
                             self._acct("PEA", 15000, 10000, "2023-01-01"), self._acct("SCPI", 1500, 1500, "2020-01-01"),
                             self._acct("Livret", 7000, 7000, "2010-01-01", track_perf=0, avail="Immédiat"),
                             self._acct("CAT", 5000, 5000, "2025-01-01", track_perf=0, maturity="2030-01-01"))
        self.assertEqual(order[:4], ["Livret", "CTO", "PEA", "SCPI"])  # suffisants, puis fermeture du plan, puis insuffisant
        self.assertEqual(set(order[4:]), {"PER", "CAT"})
        self.assertAlmostEqual(r["SCPI"]["missing"], 500)
        self.assertEqual((r["Livret"]["gross"], r["Livret"]["tax"]), (2000, 0))
        self.assertIn("5 mois", " ".join(r["Livret"]["notes"]))  # réserve : 7 mois, puis 5 pour 6 visés
        self.assertIsNone(r["CAT"]["tax"])
        self.assertTrue(r["PER"]["locked"])

    def test_withdrawal_of_everything_matches_estimate(self):
        """Vider un compte coûte l'impôt affiché dans le tableau « Si tu retirais tout »."""
        for a in (self._acct("PEA", 15000, 10000, "2020-01-01"), self._acct("AV", 30000, 20000, "2015-01-01"), self._acct("AV", 400000, 300000, "2010-01-01"),
                  self._acct("PER", 12000, 10000, "2024-01-01"), self._acct("SCPI", 13000, 10000, "2004-01-01"), self._acct("CTO", 9000, 6000, "2020-01-01")):
            r, t = self._out(10 ** 7, a)[0][a["kind"]], self._tax(a)[a["kind"]]
            self.assertAlmostEqual(r["tax"], t["tax"])
            self.assertAlmostEqual(r["left"], 0)

    def test_tax_per_scpi_livret_loss(self):
        t = self._tax(self._acct("PER", 12000, 10000, "2024-01-01"), self._acct("SCPI", 13000, 10000, "2004-01-01"),
                      self._acct("Livret", 5000, 5000, "2010-01-01", track_perf=0), self._acct("CTO", 8000, 10000, "2020-01-01"))
        self.assertAlmostEqual(t["PER"]["tax"], 10000 * 0.30 + 2000 * 0.314)
        ir, ps = self.c.immo_abatt(22)
        self.assertEqual(ir, 1.0)
        self.assertAlmostEqual(t["SCPI"]["tax"], 3000 * 0.172 * (1 - ps))
        self.assertEqual(t["Livret"]["tax"], 0)
        cat = self._tax(self._acct("CAT", 20000, 20000, "2025-01-01", track_perf=0))["CAT"]
        self.assertEqual(cat["tax"], 0)
        self.assertIn("Compte à terme", cat["rule"])
        self.assertEqual(t["CTO"]["tax"], 0)  # moins-value : pas d'impôt
        self.assertEqual(self.c.immo_abatt(30), (1.0, 1.0))


class ObjectifsBase(unittest.TestCase):
    def test_scheduled_by_class(self):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        run(db, "init", EX)
        code = ("import cairn,json;c=cairn.connect();"
                "add=lambda **k:cairn.do_op(c,dict(type='addrecurring',day=1,next_due='2026-07-01',**k));"
                "add(account='pea',amount=300,alloc='prorata');add(account='pea',amount=50,alloc='cash');"
                "add(account='pea',amount=999,alloc='cash',end='2026-06-01');"
                "add(account='pea',amount=999,alloc='cash');"
                "c.execute('UPDATE recurring SET active=0 WHERE id=(SELECT MAX(id) FROM recurring)');"
                "cairn.do_op(c,{'type':'settings','key':'targets','value':{'targets':{'Actions':60,'Fonds euros':20,'Obligations':20}}});"
                "o=cairn.build(c);print(json.dumps([o['scheduled'],o['allocation']['amount']]))")
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        s, amount = json.loads(r.stdout)
        row = {x["cls"]: x for x in s["rows"]}
        self.assertEqual({c: round(x["amount"], 2) for c, x in row.items()},  # terminés et inactifs exclus
                         {"Actions": 300, "Fonds euros": 100, "Immobilier": 100, "Espèces": 50, "Obligations": 0})
        self.assertAlmostEqual(s["total"], 550)
        self.assertAlmostEqual(row["Actions"]["target_pct"], 0.75)  # sur les 400 € des classes ciblées
        self.assertIsNone(row["Immobilier"]["target_pct"])
        self.assertEqual(amount, 0)  # le programmé n'est pas à répartir

    def test_settings_saved_exported_and_used(self):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        run(db, "init", EX)
        code = ("import cairn,json;c=cairn.connect();"
                "cairn.do_op(c,{'type':'settings','key':'targets','value':{'targets':{'Actions':100}}});"
                "cairn.do_op(c,{'type':'settings','key':'projection','value':{'years':10,'returns':{'Actions':0},'reinvest':'cash'}});"
                "o=cairn.build(c);print(json.dumps([o['allocation']['rows'][0]['cls'],len(o['projection']['points']),"
                "o['settings']['projection']['returns']['Immobilier'],o['projection']['final_by_class']['Actions']]))")
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        cls, npts, immo, actions = json.loads(r.stdout)
        self.assertEqual((cls, npts, immo), ("Actions", 11, 3.5))
        self.assertAlmostEqual(actions, 850)  # rendement 0 %, aucun versement sur le PEA, échéance laissée en liquidités
        a = os.path.join(d, "a.json"); run(db, "export", a)
        self.assertIn("settings:targets", [m["key"] for m in json.load(open(a))["meta"]])
        bad = subprocess.run([sys.executable, "-c", "import cairn;cairn.do_op(cairn.connect(),{'type':'settings','key':'x','value':{}})"],
                             capture_output=True, text=True, env=e, cwd=ROOT)
        self.assertNotEqual(bad.returncode, 0)


    def test_goal_from_4_percent_rule(self):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        run(db, "init", EX)
        code = ("import cairn,json;c=cairn.connect();"
                "cairn.do_op(c,{'type':'settings','key':'targets','value':{'expenses':2000}});"
                "cairn.do_op(c,{'type':'settings','key':'projection','value':{'goal':1,'goal_real':False,'goal_mode':'swr','swr':4}});"
                "p=cairn.build(c)['projection'];print(json.dumps([p['goal'],p['goal_real'],p['goal_mode']]))")
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        self.assertEqual(json.loads(r.stdout), [600000, True, "swr"])  # 25 × 24 000 €, en euros d'aujourd'hui


class Echeances(unittest.TestCase):
    """Échéances de supports et de comptes, calendrier fiscal."""

    @classmethod
    def setUpClass(cls):
        os.environ["CAIRN_TODAY"] = "2026-06-15"
        sys.path.insert(0, ROOT)
        import cairn
        cls.c = cairn

    def _acct(self, kind, opened, positions=(), maturity=None, value=10000):
        return dict(id=kind.lower(), name=kind, kind=kind, opened=opened, maturity=maturity, value=value, positions=list(positions))

    def test_milestones(self):
        pos = [dict(name="Autocall", cls="Produits structurés", value=5000, maturity="2028-01-10"),
               dict(name="Vieux structuré", cls="Produits structurés", value=3000, maturity="2026-01-10")]
        ms = self.c.milestones([self._acct("PEA", "2024-03-01"), self._acct("AV", "2015-01-01", pos), self._acct("SCPI", "2010-02-01"),
                                self._acct("Tontine", "2020-01-01", maturity="2035-01-01"), self._acct("PER", "2020-01-01", maturity="2050-01-01"),
                                self._acct("CAT", "2025-01-01", maturity="2027-01-01")])
        got = [(m["date"], m["title"], m["overdue"]) for m in ms]
        self.assertIn(("2029-03-01", "Le PEA a 5 ans", False), got)
        self.assertNotIn("L'assurance-vie a 8 ans", [g[1] for g in got])  # seuil déjà passé
        self.assertIn(("2032-02-01", "SCPI : 22 ans de détention", False), got)
        self.assertIn(("2026-01-10", "Échéance : Vieux structuré", True), got)  # dépassée mais encore détenue
        self.assertIn(("2035-01-01", "Tontine : dénouement", False), got)
        self.assertIn(("2027-01-01", "Compte à terme : échéance", False), got)
        self.assertEqual([m["date"] for m in ms], sorted(m["date"] for m in ms))
        ev = {(m["account"], m["event"]) for m in ms}  # libellé court, lu après le nom du compte
        self.assertTrue({("PEA", "5 ans"), ("SCPI", "22 ans de détention"), ("Tontine", "dénouement"), ("PER", "départ à la retraite"),
                         ("AV", "Échéance : Autocall")} <= ev, ev)
        start = {m["title"]: m["start"] for m in ms}  # départ de la jauge du calendrier
        self.assertEqual((start["Le PEA a 5 ans"], start["Tontine : dénouement"], start["Échéance : Autocall"]), ("2024-03-01", "2020-01-01", None))
        self.assertEqual(self.c.add_years(self.c.D("2024-02-29"), 5).isoformat(), "2029-02-28")

    def _proj(self, reinvest, years=10):
        cfg = dict(self.c.DEFAULTS["projection"], years=years, reinvest=reinvest, spread=0, inflation=0,
                   returns=dict(self.c.DEFAULTS["projection"]["returns"], **{"Produits structurés": 0, "Actions": 0, "Espèces": 0}))
        accts = [dict(id="av", name="AV", kind="AV", maturity=None,
                      positions=[dict(name="Autocall", cls="Produits structurés", value=1000, maturity="2028-06-01"),
                                 dict(name="ETF", cls="Actions", value=1000, maturity=None)]),
                 dict(id="per", name="PER", kind="PER", maturity="2030-01-01",
                      positions=[dict(name="Fonds", cls="Actions", value=500, maturity=None)])]
        conn = self.c.sqlite3.connect(":memory:"); conn.row_factory = self.c.sqlite3.Row; conn.executescript(self.c.SCHEMA)
        return self.c.projection(conn, {"Produits structurés": 1000, "Actions": 1500}, cfg, {"targets": {"Actions": 100}}, accts)

    def test_term_deposit_anniversary_exit(self):
        """Compte à terme renouvelé chaque année : seul le prochain anniversaire est annoncé, jamais au-delà de l'échéance."""
        cat = dict(self._acct("CAT", "2025-03-01", maturity="2030-03-01"), anniv_exit=True)
        got = [(m["date"], m["title"], m["kind"]) for m in self.c.milestones([cat])]
        self.assertEqual([m["start"] for m in self.c.milestones([cat])], ["2026-03-01", "2025-03-01"])
        self.assertEqual(got, [("2027-03-01", "Compte à terme : 2 ans", "retrait"), ("2030-03-01", "Compte à terme : échéance", "echeance")])
        self.assertEqual([m["kind"] for m in self.c.milestones([dict(cat, anniv_exit=False)])], ["echeance"])
        last = dict(cat, opened="2021-03-01", maturity="2027-03-01")  # dernier anniversaire = échéance : pas de doublon
        self.assertEqual([m["kind"] for m in self.c.milestones([last])], ["echeance"])

    def test_projection_reinvests_at_maturity(self):
        p = self._proj("target")
        self.assertEqual([(m["name"], m["month"]) for m in p["maturities"]], [("Autocall", "2028-06")])  # le PER n'est pas une sortie
        self.assertAlmostEqual(p["final_by_class"]["Actions"], 2500)
        self.assertAlmostEqual(p["final_by_class"].get("Produits structurés", 0), 0)
        self.assertAlmostEqual(p["final"], 2500)
        p = self._proj("cash")
        self.assertAlmostEqual(p["final_by_class"]["Espèces"], 1000)
        p = self._proj("target", years=1)  # échéance au-delà de l'horizon
        self.assertIsNone(p["maturities"][0]["month"])
        self.assertAlmostEqual(p["final_by_class"]["Produits structurés"], 1000)

    def test_tontine_without_asset_is_its_own_class(self):
        """Une tontine saisie comme un simple montant compte en « Tontine », pas en « Espèces », et sort à son dénouement."""
        conn = self.c.sqlite3.connect(":memory:"); conn.row_factory = self.c.sqlite3.Row; conn.executescript(self.c.SCHEMA)
        self.c.do_op(conn, {"type": "addaccount", "name": "Ma tontine", "kind": "Tontine", "avail": "Bloqué",
                            "opened": "2021-01-01", "maturity": "2030-01-01"})
        self.c.do_op(conn, {"type": "deposit", "account": "ma_tontine", "amount": 4848, "date": "2021-01-01"})
        o = self.c.build(conn)
        self.assertAlmostEqual(o["by_class"]["Tontine"], 4848)
        self.assertNotIn("Espèces", o["by_class"])
        self.assertEqual((o["tracked_value"], o["tracked_invested"]), (0, 0))  # hors performance globale
        self.assertIsNone(o["accounts"][0]["gain"])
        p = o["projection"]
        self.assertEqual([(m["name"], m["month"]) for m in p["maturities"]], [("Ma tontine", "2030-01")])
        self.assertAlmostEqual(p["final_by_class"].get("Tontine", 0), 0)

    def test_term_deposit_is_its_own_guaranteed_class(self):
        """Un compte à terme compte en « Compte à terme », hors performance, et sort à son échéance."""
        conn = self.c.sqlite3.connect(":memory:"); conn.row_factory = self.c.sqlite3.Row; conn.executescript(self.c.SCHEMA)
        self.c.do_op(conn, {"type": "addaccount", "name": "Mon CAT", "kind": "CAT", "avail": "Bloqué",
                            "opened": "2026-01-01", "maturity": "2028-01-01", "track_perf": 0})
        self.c.do_op(conn, {"type": "deposit", "account": "mon_cat", "amount": 10000, "date": "2026-01-01"})
        o = self.c.build(conn)
        self.assertAlmostEqual(o["by_class"]["Compte à terme"], 10000)
        self.assertNotIn("Espèces", o["by_class"])
        self.assertEqual((o["tracked_value"], o["tracked_invested"]), (0, 0))
        self.assertIn("Compte à terme", self.c.GUARANTEED)
        p = o["projection"]
        self.assertEqual([(m["name"], m["month"]) for m in p["maturities"]], [("Mon CAT", "2028-01")])
        self.assertAlmostEqual(p["final_by_class"].get("Compte à terme", 0), 0)

    def test_old_database_is_migrated(self):
        import sqlite3
        d = tempfile.mkdtemp(); db = os.path.join(d, "old.db")
        old = sqlite3.connect(db)
        old.executescript("CREATE TABLE accounts(id TEXT PRIMARY KEY, name TEXT, kind TEXT, avail TEXT, opened TEXT, track_perf INTEGER DEFAULT 1,"
                          " status TEXT DEFAULT 'ok', cash REAL DEFAULT 0, note TEXT DEFAULT '');"
                          "CREATE TABLE assets(id TEXT PRIMARY KEY, name TEXT, isin TEXT, cls TEXT, source TEXT DEFAULT 'auto', ticker TEXT,"
                          " whole_units INTEGER DEFAULT 0, note TEXT DEFAULT '', last_status TEXT DEFAULT '');"
                          "INSERT INTO accounts(id,name,kind,avail,opened) VALUES('t','Tontine','Tontine','Bloqué','2020-01-01');")
        old.commit(); old.close()
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        code = ("import cairn,json;c=cairn.connect();cairn.do_op(c,{'type':'editaccount','account':'t','maturity':'2031-05-01'});"
                "o=cairn.build(c);print(json.dumps([m['title'] for m in o['milestones']]))")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        self.assertEqual(json.loads(r.stdout), ["Tontine : dénouement"], r.stderr)
        cols = [r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(accounts)")]
        self.assertIn("anniv_exit", cols)


def ft_page(cur, price, isin="", name="Titre"):
    return ('<h1 class="mod-tearsheet-overview__header__name mod-tearsheet-overview__header__name--large">%s</h1>'
            '<span>Price (%s)</span><span class="mod-ui-data-list__value">%s</span><td>%s</td>' % (name, cur, price, isin))


def bourso_page(isin, price, cur="EUR", sym="MP-1", name="Titre", trade=None, nav=None, indicative=None):
    """Page de cotation Boursorama réduite à ce que lit Cairn. Le bandeau du site (Dow Jones) porte aussi une date."""
    init = lambda sy, d: '<div data-ist-init="%s"></div>' % json.dumps({"symbol": sy, "tradeDate": d}).replace('"', "&quot;")
    return ('<title>%s - %s - Cours - Boursorama</title>' % (name, isin) + init("$INDU", "2001-01-01 00:00:00") +
            '<div data-ist="%s"><span class="c-instrument c-instrument--last" data-ist-last>%s</span>'
            '<span class="c-faceplate__price-currency"> %s</span></div><h2 class="c-faceplate__isin">%s - Gérant</h2>' % (sym, price, cur, isin) +
            (init(sym, trade) if trade else "") + ("OPCVM dernier cours connu au %s" % nav if nav else "") +
            ('<span class="c-faceplate__indicative-value">%s EUR</span>' % indicative if indicative else ""))


def euodia_page(isin, price, date, name="Iroko next"):
    """Fiche de support Euodia réduite à ce que lit Cairn."""
    return ('<title> Support Assurance-vie %s - Euodia</title><section class="support-infos"><div>'
            '<div class="text-16 semibold info-tooltip">Valeur liquidative</div>\n  <div>au %s</div>\n'
            '  <div class="value">%s €</div></div></section><div class="infos">\n<div>Code ISIN</div>\n'
            '<div>%s</div></div>' % (name, date, price, isin))


class Cours(unittest.TestCase):
    """Récupération des cours, sans réseau : http_get est remplacé par des pages simulées."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, ROOT)
        import cairn
        cls.c = cairn

    def setUp(self):
        self.pages, self.calls = {}, []
        self._orig = self.c.http_get
        def fake(url, timeout=15):
            self.calls.append(url)
            for k, v in self.pages.items():
                if k in url:
                    if isinstance(v, Exception):
                        raise v
                    return v
            raise RuntimeError("404 " + url)
        self.c.http_get = fake
        self.c._fx.clear()
        self._today = os.environ.get("CAIRN_TODAY")
        os.environ["CAIRN_TODAY"] = "2026-06-15"

    def tearDown(self):
        self.c.http_get = self._orig
        if self._today is None:
            os.environ.pop("CAIRN_TODAY", None)
        else:
            os.environ["CAIRN_TODAY"] = self._today

    def search(self, *secs):
        return json.dumps({"data": {"security": [dict(symbol=s, url="~/%s/tearsheet/summary?s=%s" % (k, s), isPrimary=i == 0)
                                                 for i, (k, s) in enumerate(secs)]}})

    def test_isin_check(self):
        self.assertTrue(self.c.isin_ok("IE00B4L5Y983"))
        self.assertTrue(self.c.isin_ok("FR0000120271"))
        self.assertFalse(self.c.isin_ok("IE00B4L5Y984"))
        self.assertFalse(self.c.isin_ok("ABC"))

    def test_etf_in_euros_preferred_and_isin_checked(self):
        self.pages = {"searchsecurities": self.search(("etfs", "SWDA:LSE:GBX"), ("etfs", "IWDA:AEX:EUR")),
                      "s=IWDA:AEX:EUR": ft_page("EUR", "128.62", "IE00B4L5Y983")}
        price, ticker, src = self.c.fetch_ft({"isin": "IE00B4L5Y983", "ticker": None})
        self.assertEqual((price, ticker, src), (128.62, "ft:etfs/tearsheet/summary?s=IWDA:AEX:EUR", "ft:IWDA:AEX:EUR"))

    def test_page_of_another_security_is_rejected(self):
        self.pages = {"searchsecurities": self.search(("etfs", "XXX:PAR:EUR"), ("etfs", "SWDA:LSE:GBX")),
                      "s=XXX:PAR:EUR": ft_page("EUR", "50", "FR0000000000"),
                      "s=SWDA:LSE:GBX": ft_page("GBX", "10,784.00", "IE00B4L5Y983"),
                      "s=GBPEUR": ft_page("EUR", "1.2")}
        price, _, src = self.c.fetch_ft({"isin": "IE00B4L5Y983", "ticker": None})
        self.assertAlmostEqual(price, 10784 / 100 * 1.2)  # pence -> livres -> euros
        self.assertEqual(src, "ft:SWDA:LSE:GBX (GBX→EUR)")

    def test_stock_needs_matching_exchange(self):
        self.pages = {"searchsecurities": self.search(("equities", "FAR:LSE"), ("equities", "TTE:PAR")),
                      "s=FAR:LSE": ft_page("GBX", "1.5", name="Mauvais titre"), "s=TTE:PAR": ft_page("EUR", "76.5", name="TotalEnergies SE")}
        price, _, src = self.c.fetch_ft({"isin": "FR0000120271", "ticker": None})
        self.assertEqual(price, 76.5)
        self.assertIn("TotalEnergies SE", src)
        self.assertFalse(any("FAR:LSE" in u for u in self.calls))  # place de Londres écartée pour un ISIN français
        self.pages = {"searchsecurities": self.search(("equities", "FAR:LSE")), "s=FAR:LSE": ft_page("GBX", "1.5")}
        with self.assertRaises(RuntimeError):
            self.c.fetch_ft({"isin": "FR0010135103", "ticker": None})

    def test_cached_page_skips_search(self):
        self.pages = {"s=IWDA:AEX:EUR": ft_page("EUR", "128.62", "IE00B4L5Y983")}
        self.c.fetch_ft({"isin": "IE00B4L5Y983", "ticker": "ft:etfs/tearsheet/summary?s=IWDA:AEX:EUR"})
        self.assertEqual(len(self.calls), 1)

    def test_yahoo_429_stops_after_first(self):
        import sqlite3, urllib.error
        conn = sqlite3.connect(":memory:"); conn.row_factory = sqlite3.Row; conn.executescript(self.c.SCHEMA)
        for i, isin in enumerate(("IE00B4L5Y983", "FR0000120271")):
            conn.execute("INSERT INTO assets(id,name,isin,cls,source) VALUES(?,?,?,'Actions','auto')", ("a%d" % i, "A%d" % i, isin))
            conn.execute("INSERT INTO positions VALUES('pea',?,1,NULL)", ("a%d" % i,))
        self.pages = {"yahoo.com": urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)}
        mock, pause = self.c.MOCK, self.c.PAUSE
        self.c.MOCK, self.c.PAUSE = False, 0
        try:
            res = self.c.update_prices(conn)
        finally:
            self.c.MOCK, self.c.PAUSE = mock, pause
        self.assertEqual(res["fail"], 2)
        self.assertEqual(sum("yahoo.com" in u for u in self.calls), 1)
        self.assertIn("non essayé", res["details"][1])


    def db(self, *assets):
        import sqlite3
        conn = sqlite3.connect(":memory:"); conn.row_factory = sqlite3.Row; conn.executescript(self.c.SCHEMA)
        for i, (isin, ticker) in enumerate(assets):
            conn.execute("INSERT INTO assets(id,name,isin,cls,source,ticker) VALUES(?,?,?,'Actions','auto',?)", ("a%d" % i, "A%d" % i, isin, ticker))
            conn.execute("INSERT INTO positions VALUES('pea',?,1,NULL)", ("a%d" % i,))
        return conn

    def update(self, conn):
        mock, pause = self.c.MOCK, self.c.PAUSE
        self.c.MOCK, self.c.PAUSE = False, 0
        try:
            return self.c.update_prices(conn)
        finally:
            self.c.MOCK, self.c.PAUSE = mock, pause

    def test_bourso_fund_after_ft_with_nav_date(self):
        # FT ne trouve pas le fonds : Boursorama le trouve, et le cours est daté de la dernière valeur liquidative
        self.pages = {"boursorama.com/recherche/?query=FR0010135103": bourso_page("FR0010135103", "1\u00a0234,56", nav="12/06/2026")}
        conn = self.db(("FR0010135103", None))
        res = self.update(conn)
        self.assertEqual(res["ok"], 1, res["details"])
        self.assertEqual(tuple(conn.execute("SELECT date, price FROM prices").fetchone()), ("2026-06-12", 1234.56))
        a = conn.execute("SELECT ticker, last_status FROM assets").fetchone()
        self.assertEqual(a["ticker"], "bourso:MP-1")
        self.assertIn("(cours du 2026-06-12)", a["last_status"])
        self.assertFalse(any("yahoo.com" in u for u in self.calls))

    def test_bourso_stock_trade_date_and_currency(self):
        self.pages = {"query=US0378331005": bourso_page("US0378331005", "331,19", "USD", "AAPL", "APPLE Cours Action AAPL, Cotation Bourse NASDAQ",
                                                        trade="2026-06-15 16:03:40"),
                      "s=USDEUR": ft_page("EUR", "0.9")}
        price, ticker, src, date = self.c.fetch_bourso({"isin": "US0378331005", "ticker": None})
        self.assertAlmostEqual(price, 331.19 * 0.9)
        self.assertEqual((ticker, src, date), ("bourso:AAPL", "boursorama:AAPL (USD→EUR) · APPLE", "2026-06-15"))

    def test_bourso_page_of_another_security_or_no_result_rejected(self):
        self.pages = {"query=FR0010135103": bourso_page("FR0000120271", "76,5")}
        with self.assertRaisesRegex(RuntimeError, "autre titre"):
            self.c.fetch_bourso({"isin": "FR0010135103", "ticker": None})
        self.pages = {"query=FR0010135103": "<title>Recherche - Boursorama</title><div class=\"search__no-result\"></div>"}
        with self.assertRaisesRegex(RuntimeError, "aucune page"):
            self.c.fetch_bourso({"isin": "FR0010135103", "ticker": None})

    def test_bourso_tried_first_when_it_gave_last_price_and_ignored_by_yahoo(self):
        self.pages = {"query=FR0010135103": bourso_page("FR0010135103", "840,28", nav="12/06/2026")}
        conn = self.db(("FR0010135103", "bourso:MP-1"))
        self.assertEqual(self.update(conn)["ok"], 1)
        self.assertEqual(len(self.calls), 1)  # ni FT ni Yahoo
        self.assertIn("boursorama.com", self.calls[0])
        self.calls.clear()
        self.pages = {"finance/search": json.dumps({"quotes": []})}
        with self.assertRaises(RuntimeError):
            self.c.fetch_yahoo({"isin": "FR0010135103", "ticker": "bourso:MP-1"})
        self.assertFalse(any("chart/bourso" in u for u in self.calls))  # « bourso:… » n'est pas un symbole Yahoo

    def test_bourso_blocked_stops_after_first(self):
        import urllib.error
        self.pages = {"boursorama.com": urllib.error.HTTPError("u", 403, "Forbidden", {}, None)}
        res = self.update(self.db(("IE00B4L5Y983", None), ("FR0000120271", None)))
        self.assertEqual(res["fail"], 2)
        self.assertEqual(sum("boursorama.com" in u for u in self.calls), 1)
        self.assertIn("Boursorama : non essayé", res["details"][1])


    def test_euodia_unlisted_support_after_ft_and_bourso(self):
        # SCI d'assurance vie : ni FT ni Boursorama ; la fiche Euodia donne la valeur liquidative datée
        isin = "FR001400CVY1"
        self.pages = {"boursorama.com": "<title>Recherche - Boursorama</title>",
                      "euodia.fr/assurance-vie/support-" + isin + "/": euodia_page(isin, "129,92", "10/06/2026")}
        conn = self.db((isin, None))
        res = self.update(conn)
        self.assertEqual(res["ok"], 1, res["details"])
        self.assertEqual(tuple(conn.execute("SELECT date, price FROM prices").fetchone()), ("2026-06-10", 129.92))
        a = conn.execute("SELECT ticker, last_status FROM assets").fetchone()
        self.assertEqual(a["ticker"], "euodia:" + isin)
        self.assertIn("euodia:%s · Iroko next" % isin, a["last_status"])
        self.assertFalse(any("yahoo.com" in u for u in self.calls))
        # actualisation suivante : Euodia directement
        self.calls.clear()
        conn.execute("DELETE FROM prices")
        self.update(conn)
        self.assertIn("euodia.fr", self.calls[0])
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(RuntimeError):
            self.c.fetch_yahoo({"isin": isin, "ticker": "euodia:" + isin})
        self.assertFalse(any("chart/euodia" in u for u in self.calls))

    def test_euodia_other_support_unknown_or_stale_rejected(self):
        isin = "FR001400CVY1"
        self.pages = {"euodia.fr": euodia_page("FR0010135103", "129,92", "10/06/2026")}
        with self.assertRaisesRegex(RuntimeError, "autre support"):
            self.c.fetch_euodia({"isin": isin, "ticker": None})
        self.pages = {"euodia.fr": "<title>Assurance vie - Euodia</title><p>Liste des contrats</p>"}  # ISIN inconnu : page de liste
        with self.assertRaisesRegex(RuntimeError, "aucune fiche"):
            self.c.fetch_euodia({"isin": isin, "ticker": None})
        self.pages = {"euodia.fr": euodia_page(isin, "114,25", "26/09/2024")}
        with self.assertRaises(self.c.Rejected):
            self.c.fetch_euodia({"isin": isin, "ticker": None})

    def test_bourso_abandoned_listing_rejected(self):
        # Coloplast : la recherche mène parfois à une cotation londonienne arrêtée en 2022
        self.pages = {"query=DK0060448595": bourso_page("DK0060448595", "15,88", "GBP", "1u0QBO.L", "COLOPLAST -B-", trade="2022-10-13 14:51:00"),
                      "s=GBPEUR": ft_page("EUR", "1.2")}
        with self.assertRaisesRegex(RuntimeError, "abandonnée : dernier cours le 2022-10-13"):
            self.c.fetch_bourso({"isin": "DK0060448595", "ticker": None})

    def test_bourso_conversion_checked_against_indicative_value(self):
        self.pages = {"query=DK0060448595": bourso_page("DK0060448595", "8 116,40", "GBP", "1u0QBO.L", trade="2026-06-15 10:00:00",
                                                        indicative="97,40"),  # cours affiché en pence sous l'étiquette GBP
                      "s=GBPEUR": ft_page("EUR", "1.2")}
        with self.assertRaisesRegex(RuntimeError, "conversion incohérente"):
            self.c.fetch_bourso({"isin": "DK0060448595", "ticker": None})
        self.pages["query=DK0060448595"] = bourso_page("DK0060448595", "81,164", "GBP", "1u0QBO.L", trade="2026-06-15 10:00:00", indicative="97,40")
        self.assertAlmostEqual(self.c.fetch_bourso({"isin": "DK0060448595", "ticker": None})[0], 81.164 * 1.2)

    def test_price_jump_rejected_for_any_source(self):
        self.pages = {"query=DK0060448595": bourso_page("DK0060448595", "9 739,68", trade="2026-06-15 10:00:00")}
        conn = self.db(("DK0060448595", None))
        conn.execute("INSERT INTO prices VALUES('a0','2026-06-10',62.28,'ft')")
        res = self.update(conn)
        self.assertEqual(res["fail"], 1)
        self.assertIn("cours écarté", res["details"][0])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0], 1)  # rien d'enregistré
        self.pages = {"query=DK0060448595": bourso_page("DK0060448595", "64,10", trade="2026-06-15 10:00:00")}
        self.assertEqual(self.update(conn)["ok"], 1)  # variation normale : acceptée

    def test_recap_lists_failures_rejections_and_blocked_sites(self):
        import urllib.error
        yahoo_ok = json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 64.1, "currency": "EUR"}}]}})
        self.pages = {
            # A0 : place Boursorama abandonnée, puis cours trouvé sur Yahoo -> à vérifier, cours retenu
            "query=DK0060448595": bourso_page("DK0060448595", "15,88", "GBP", "1u0QBO.L", trade="2022-10-13 14:51:00"),
            "q=DK0060448595": json.dumps({"quotes": [{"symbol": "COLO-B.CO"}]}), "chart/COLO-B.CO": yahoo_ok,
            # A1, A2 : introuvables ; Yahoo refuse (429) dès A1, puis n'est plus essayé pour A2
            "q=FR0010135103": urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None),
        }
        res = self.update(self.db(("DK0060448595", None), ("FR0010135103", None), ("FR0000120271", None)))
        self.assertEqual((res["ok"], res["fail"]), (1, 2))
        fails = [x for x in res["issues"] if not x["ok"]]
        self.assertEqual([x["isin"] for x in res["issues"]], ["FR0010135103", "FR0000120271", "DK0060448595"])  # échecs d'abord
        self.assertTrue(all(not any("non essayé" in r for r in x["reasons"]) for x in fails))
        warn = res["issues"][-1]
        self.assertTrue(warn["ok"])
        self.assertIn("abandonnée", warn["reasons"][0])
        self.assertIn("yahoo:COLO-B.CO", warn["kept"])
        self.assertEqual(len(res["blocked"]), 1)
        self.assertIn("429", res["blocked"][0])
        lines = self.c.recap_lines(res)
        self.assertTrue(lines[0].startswith("A1 (FR0010135103) : aucun cours"))

    def test_split_proposed_when_sources_agree_on_a_jump(self):
        # Amundi MSCI Water : FT et Boursorama donnent tous deux ~7,5 € contre 73,92 € la veille
        self.pages = {"funds/tearsheet/summary?s=FR0014002CH1:EUR": ft_page("EUR", "7.49", "FR0014002CH1"),
                      "query=FR0014002CH1": bourso_page("FR0014002CH1", "7,50", trade="2026-06-15 10:00:00")}
        conn = self.db(("FR0014002CH1", None))
        conn.execute("INSERT INTO prices VALUES('a0','2026-06-12',73.92,'ft')")
        res = self.update(conn)
        self.assertEqual(res["fail"], 1)
        d = res["issues"][0]["decision"]
        self.assertEqual((d["price"], d["sources"], d["split"], d["prev"]["price"]), (7.49, ["FT", "Boursorama"], 10.0, 73.92))
        self.assertIn("division d'actions par 10 probable", "\n".join(self.c.recap_lines(res)))

    def test_decision_split_detection(self):
        pd = lambda prev, price: self.c.price_decision(dict(price=prev, date="2026-06-12"), [dict(source="FT", price=price, ticker=None, src="ft", date=None)])
        self.assertEqual(pd(5.0, 50.4)["split"], 0.1)  # regroupement de 10 parts en 1
        self.assertEqual(pd(100.0, 33.0)["split"], 3.0)
        self.assertIsNone(pd(73.92, 30.0)["split"])  # rapport 2,46 : pas une division plausible
        self.assertIsNone(pd(101.2, 9739.68)["split"])  # ÷ 96,2 : erreur d'unité plutôt qu'un regroupement

    def test_accept_price_split_adjusts_positions(self):
        conn = self.db(("FR0014002CH1", None))
        conn.execute("UPDATE positions SET qty=12, avg_cost=70 WHERE asset='a0'")
        conn.execute("INSERT INTO prices VALUES('a0','2026-06-12',73.92,'ft')")
        self.c.accept_price(conn, "a0", 7.49, "2026-06-15", "ft:WAT:PAR:EUR", "ft:etfs/x", 10)
        self.assertEqual(tuple(conn.execute("SELECT qty, avg_cost FROM positions").fetchone()), (120.0, 7.0))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0], 2)  # l'historique est gardé
        a = conn.execute("SELECT ticker, last_status FROM assets").fetchone()
        self.assertEqual(a["ticker"], "ft:etfs/x")
        self.assertIn("division par 10", a["last_status"])

    def test_accept_price_drops_wrong_history_only(self):
        conn = self.db(("FR0014002CH1", None))
        conn.execute("UPDATE positions SET qty=12 WHERE asset='a0'")
        conn.executemany("INSERT INTO prices VALUES('a0',?,?,'x')", [("2026-06-01", 7.3), ("2026-06-08", 73.0), ("2026-06-12", 73.92)])
        self.c.accept_price(conn, "a0", 7.49, "2026-06-15", drop_wrong=True)
        self.assertEqual([tuple(r) for r in conn.execute("SELECT date, price FROM prices ORDER BY date")],
                         [("2026-06-01", 7.3), ("2026-06-15", 7.49)])
        self.assertEqual(conn.execute("SELECT qty FROM positions").fetchone()[0], 12)


class Serveur(unittest.TestCase):
    """Serveur réel sur un port libre : seul le tableau de bord local peut lire ou modifier la base."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.srv = self.c.ThreadingHTTPServer(("127.0.0.1", 0), self.c.H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, **headers):
        h = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h.request(method, path, json.dumps(body) if body is not None else None, headers)
            r = h.getresponse()
            return r.status, json.loads(r.read())
        finally:
            h.close()

    def test_only_local_dashboard(self):
        add = {"type": "addaccount", "name": "Livret", "kind": "Livret", "avail": "Immédiat"}
        for origin in ("https://evil.example", "null", "http://127.0.0.1:1", "http://127.0.0.1"):
            self.assertEqual(self.req("POST", "/api/op", add, Origin=origin)[0], 403, origin)
        for host in ("evil.example:%d" % self.port, "127.0.0.1.evil.example", "[", ""):
            self.assertEqual(self.req("GET", "/api/export", Host=host)[0], 403, host)
            self.assertEqual(self.req("POST", "/api/op", add, Host=host, Origin="http://" + host)[0], 403, host)
        self.assertEqual(self.req("GET", "/api/overview")[1]["accounts"], [])
        for host in ("127.0.0.1", "localhost", "[::1]"):
            host += ":%d" % self.port
            self.assertEqual(self.req("GET", "/api/overview", Host=host)[0], 200)
            self.assertEqual(self.req("POST", "/api/op", dict(add, name=host), Host=host, Origin="http://" + host)[0], 200)
        self.assertEqual(self.req("POST", "/api/op", add)[0], 200)  # sans navigateur (curl)
        self.assertEqual(len(self.req("GET", "/api/overview")[1]["accounts"]), 4)

    def test_exported_date(self):
        """La lecture de l'export ne note rien ; la page le signale ensuite, et elle seule."""
        last = lambda: self.req("GET", "/api/overview")[1]["meta"].get("last_export")
        self.req("GET", "/api/export")
        self.assertIsNone(last())
        self.assertEqual(self.req("POST", "/api/exported", {}, Origin="https://evil.example")[0], 403)
        self.assertIsNone(last())
        self.assertEqual(self.req("POST", "/api/exported", {})[0], 200)
        self.assertEqual(last(), self.c.today())

    def test_static_files(self):
        """Seuls la police et les six galets sont servis, et seulement au tableau de bord local."""
        def get(path, **headers):
            h = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                h.request("GET", path, headers=headers)
                r = h.getresponse()
                return r.status, r.getheader("Content-Type"), r.read()
            finally:
                h.close()
        page = get("/")[2].decode("utf-8")
        for path, ctype in dict({"/galets/galet-%d.webp" % i: "image/webp" for i in range(6)}, **{"/font/geologica.woff2": "font/woff2"}).items():
            with open(os.path.join(ROOT, "mobile", *path[1:].split("/")), "rb") as f:
                self.assertEqual(get(path), (200, ctype, f.read()), path)
        self.assertIn("font/geologica.woff2", page)
        self.assertEqual(get("/galets/galet-0.webp", Host="evil.example")[0], 403)
        for path in ("/galets/galet-6.webp", "/galets/", "/font/OFL.txt", "/galets/../../cairn.py", "/galets/%2e%2e/app.js", "/data/cairn.db", "/mobile/app.js"):
            self.assertEqual(get(path)[0], 404, path)


class Annulation(unittest.TestCase):
    """Annuler une opération rétablit exactement la base, sans perdre ce qui est arrivé depuis."""
    def setUp(self):
        self.c = load_cairn()
        self.d = tempfile.mkdtemp()
        self.c.DB = os.path.join(self.d, "p.db")
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        with open(EX, encoding="utf-8") as f:
            self.c._load_seed(self.conn, json.load(f))
        self.conn.commit()
        self.pea = self.conn.execute("SELECT id FROM accounts WHERE kind='PEA'").fetchone()["id"]
        self.asset = self.conn.execute("SELECT asset FROM positions WHERE account=?", (self.pea,)).fetchone()["asset"]

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def undo(self):
        return self.op("undo", id=self.c.last_undo(self.conn)["id"])

    def copies(self):
        d = os.path.join(self.d, "sauvegardes")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_every_operation(self):
        rec = self.conn.execute("SELECT id FROM recurring").fetchone()["id"]
        flow = self.conn.execute("SELECT id FROM flows").fetchone()["id"]
        ops = [("deposit", dict(account=self.pea, amount="50 000")), ("withdrawal", dict(account=self.pea, amount=100)),
               ("income", dict(account=self.pea, amount=12.5)), ("deleteincome", dict(id=1)), ("setprice", dict(asset=self.asset, price=1)),
               ("acceptprice", dict(asset=self.asset, price=1, split=2, drop_wrong=True)),
               ("statement", dict(account=self.pea, positions=[], cash=3)), ("editaccount", dict(account=self.pea, kind="AV", name="Z")),
               ("addaccount", dict(name="Neuf", kind="Livret", avail="Immédiat")), ("addasset", dict(name="Truc", cls="Actions")),
               ("editasset", dict(asset=self.asset, name="Autre", ticker="ft:x")),
               ("addrecurring", dict(account=self.pea, amount=5, day=1, next_due="2030-01-01")), ("editrecurring", dict(id=rec, amount=1)),
               ("editflow", dict(id=flow, amount="-12,5", date="2026-01-05")), ("income", dict(account=self.pea, amount=9)), ("editincome", dict(id=2, amount=8, date="2026-01-05")),
               ("closeaccount", dict(account=self.pea, amount=100, date=self.c.today())), ("reopenaccount", dict(account=self.pea)),
               ("deleterecurring", dict(id=rec)), ("deleteflow", dict(id=flow)),
               ("saveproperty", dict(name="Maison", usage="principale", value=300000)), ("saveproperty", dict(id=1, name="Maison", usage="autre", value=1)),
               ("saveloan", dict(name="Prêt", rate=2, payment=900, end="2040-01-05", property=1)),
               ("deleteproperty", dict(id=1)), ("deleteloan", dict(id=1)), ("settings", dict(key="tax", value={"tmi": 41}))]
        states = []
        for t, k in ops:
            states.append(self.c._db_state(self.conn))
            self.op(t, **k)
            self.assertNotEqual(self.c._db_state(self.conn), states[-1], t)
            self.assertNotEqual(self.c.last_undo(self.conn)["label"], t)
        for (t, _), st in reversed(list(zip(ops, states))):
            self.undo()
            self.assertEqual(self.c._db_state(self.conn), st, t)
        self.assertIsNone(self.c.last_undo(self.conn))

    def test_recurring_input_checked(self):
        rec = self.conn.execute("SELECT id FROM recurring").fetchone()["id"]
        row = lambda: tuple(self.conn.execute("SELECT amount,day,next_due FROM recurring WHERE id=?", (rec,)).fetchone())
        self.op("editrecurring", id=rec, amount="62,50", day="7", next_due="2030-01-07")
        self.assertEqual(row(), (62.5, 7, "2030-01-07"))
        for bad in (dict(amount="abc"), dict(amount=""), dict(amount="-5"), dict(day="32"), dict(day="0"), dict(day="1,5"), dict(next_due="")):
            with self.assertRaises(ValueError, msg=bad):
                self.op("editrecurring", id=rec, **bad)
            self.assertEqual(row(), (62.5, 7, "2030-01-07"), bad)
        with self.assertRaises(ValueError):
            self.op("addrecurring", account=self.pea, amount="10", day="1", next_due="")
        self.c.build(self.conn)

    def test_bad_number_message(self):
        for bad in ("abc", "nan", "1.234,5"):
            with self.assertRaisesRegex(ValueError, "n'est pas un nombre"):
                self.op("deposit", account=self.pea, amount=bad)
        with self.assertRaisesRegex(ValueError, "à renseigner"):
            self.op("deposit", account=self.pea, amount="")
        self.assertEqual(self.c.num("1\u202f250,50"), 1250.5)

    def test_ambiguous_amount_is_refused(self):
        """« 1.250 » : mille deux cent cinquante ou un virgule vingt-cinq ? Cairn demande au lieu de choisir."""
        for txt, why in (("1.250", "écris 1250 ou 1,250"), ("-12.500", "écris -12500 ou -12,500"), ("1.250.000", "écris 1250000")):
            with self.subTest(txt=txt), self.assertRaisesRegex(ValueError, why):
                self.c.money(txt)
        for txt, v in (("1250", 1250), ("1 250", 1250), ("1,250", 1.25), ("1.25", 1.25), ("0.125", .125), ("1234.567", 1234.567), (1.125, 1.125)):
            self.assertEqual(self.c.money(txt), v)
        for t in ("deposit", "income"):
            with self.subTest(t=t), self.assertRaises(self.c.FieldError) as e:
                self.op(t, account=self.pea, amount="1.250")
            self.assertEqual(e.exception.field, "amount")
        with self.assertRaisesRegex(ValueError, "ambigu"):
            self.c.check_number("1.500", "Objectif", 0, 1e12, "€")
        self.assertEqual(self.c.check_number("2.125", "Taux", 0, 100, "%"), None)  # un taux n'a pas de milliers

    def test_future_flow_is_refused(self):
        for t in ("deposit", "withdrawal"):
            with self.subTest(t=t), self.assertRaisesRegex(self.c.FieldError, "futur") as e:
                self.op(t, account=self.pea, amount=10, date="2099-01-01")
            self.assertEqual(e.exception.field, "date")

    def test_preview(self):
        """L'aperçu annonce exactement ce que l'enregistrement fera, sans rien écrire."""
        pv = lambda **k: self.c.preview_op(self.conn, k)
        day, acc = self.c.today(), lambda i: next(a for a in self.c.build(self.conn)["accounts"] if a["id"] == i)
        self.conn.execute("UPDATE accounts SET cash=100 WHERE id='scpi'")
        self.conn.commit()
        for d in (dict(type="deposit", account=self.pea, amount="1 234,5", date=day), dict(type="deposit", account="scpi", amount="250", date=day),
                  dict(type="withdrawal", account=self.pea, amount="100", date=day, mode="asset:" + self.asset),
                  dict(type="income", account=self.pea, amount="12", date=day, kind="dividend", dest="cash"),
                  dict(type="income", account="scpi", amount="12", date=day, kind="scpi", dest="out"),
                  dict(type="setprice", asset="fe", price="1,1", date=day)):
            st, sent = self.c._db_state(self.conn), dict(d)
            r = self.c.preview_op(self.conn, d)
            self.assertEqual(self.c._db_state(self.conn), st, d)
            self.assertEqual(d, sent)
            self.assertFalse(self.conn.in_transaction)
            self.op(**d)
            self.assertAlmostEqual(r["total"][1], self.c.build(self.conn)["total"], places=6, msg=d)
            if d.get("account"):
                self.assertAlmostEqual(r["accounts"][0]["value"][1], acc(d["account"])["value"], places=6, msg=d)
                self.assertAlmostEqual(r["accounts"][0]["gain"][1], acc(d["account"])["gain"], places=6, msg=d)
            else:
                self.assertEqual(len(r["accounts"]), 2)  # le fonds euro est dans deux comptes
        self.assertRegex(" ".join(pv(type="deposit", account=self.pea, amount="1234.5", date=day)["warnings"]), "déjà enregistré")
        with self.assertRaisesRegex(ValueError, "retrait trop grand"):
            pv(type="withdrawal", account=self.pea, amount="999999", date=day)
        self.assertRegex(" ".join(pv(type="deposit", account=self.pea, amount="999999", date=day)["warnings"]), "Plafond dépassé")
        self.assertRegex(" ".join(pv(type="setprice", asset="fe", price="110", date=day)["warnings"]), "Plus du double")
        self.assertRegex(" ".join(pv(type="setprice", asset="fe", price="1", date="2020-01-01")["warnings"]), "plus récent")
        for bad in (dict(type="deposit", account="x", amount="1"), dict(type="deposit", account=self.pea, amount="abc"), dict(type="undo"), dict(type="setprice", asset="fe", price="0")):
            with self.assertRaises(ValueError, msg=bad):
                pv(**bad)

    def test_preview_warns_before_pea_closes(self):
        """Un retrait d'un PEA de moins de 5 ans, à la date du retrait, annonce la fermeture du plan."""
        pv = lambda **k: self.c.preview_op(self.conn, dict(dict(type="withdrawal", account=self.pea, amount="10", date="2026-06-01"), **k))
        opened = lambda v: (self.conn.execute("UPDATE accounts SET opened=? WHERE id=?", (v, self.pea)), self.conn.commit())
        said = lambda r: [w for w in r["warnings"] if "ferme le plan" in w]
        opened("2021-06-02")
        self.assertIn("5 ans le 02/06/2026", said(pv())[0])
        self.assertEqual(pv()["close"], self.pea)
        for k in (dict(date="2026-06-02"), dict(type="deposit"), dict(account="scpi")):
            r = pv(**k)
            self.assertEqual((said(r), r["close"]), ([], None), k)
        opened(None)
        self.assertIn("inconnue", said(pv())[0])

    def test_preview_statement(self):
        """Le relevé d'un compte montre son effet, et signale une valeur qui double."""
        acc = lambda: next(a for a in self.c.build(self.conn)["accounts"] if a["id"] == self.pea)
        a = acc()
        self.assertTrue(a["positions"])
        st = lambda k=1, **more: dict(dict(type="statement", account=self.pea, date=self.c.today(), cash=a["cash"], positions=[
            dict(asset=p["asset"], qty=p["qty"] * k, price=p["price"], avg_cost=p["avg_cost"]) for p in a["positions"]]), **more)
        before = self.c._db_state(self.conn)
        self.assertEqual(self.c.preview_op(self.conn, st())["warnings"], [])
        r = self.c.preview_op(self.conn, st(3))
        self.assertIn("plus du double", " ".join(r["warnings"]))
        self.assertIn("futur", " ".join(self.c.preview_op(self.conn, st(date="2099-01-01"))["warnings"]))
        self.assertIn("plus récent", " ".join(self.c.preview_op(self.conn, st(date="2020-01-01"))["warnings"]))
        self.assertEqual(self.c._db_state(self.conn), before)
        self.op(**st(3))
        self.assertAlmostEqual(acc()["value"], r["accounts"][0]["value"][1], places=6)
        self.assertAlmostEqual(self.c.build(self.conn)["total"], r["total"][1], places=6)

    def test_withdrawal_limited(self):
        """Un retrait ne dépasse jamais ce qui est là ; vider un compte prend aussi les liquidités."""
        acc = lambda i: next(a for a in self.c.build(self.conn)["accounts"] if a["id"] == i)
        self.conn.execute("UPDATE accounts SET cash=100 WHERE id='scpi'")
        self.conn.commit()
        value, st = acc("scpi")["value"], self.c._db_state(self.conn)
        for k in (dict(amount=value + 1), dict(amount=101, mode="cash"), dict(amount=value - 50, mode="asset:scpi_part"), dict(amount=1, mode="asset:fe")):
            with self.assertRaisesRegex(ValueError, "retrait trop grand", msg=k):
                self.op("withdrawal", account="scpi", **k)
            self.assertEqual(self.c._db_state(self.conn), st, k)
        gain = acc("scpi")["gain"]
        self.op("withdrawal", account="scpi", amount=value)
        self.assertAlmostEqual(acc("scpi")["value"], 0, places=6)
        self.assertAlmostEqual(acc("scpi")["gain"], gain, places=6)
        self.assertEqual(acc("scpi")["positions"], [])
        # produit structuré : jamais vendu au prorata, seulement s'il est choisi
        av = acc("av")
        fe = next(p["value"] for p in av["positions"] if p["asset"] == "fe")
        with self.assertRaisesRegex(ValueError, "produits structurés"):
            self.op("withdrawal", account="av", amount=fe + 1)
        self.op("withdrawal", account="av", amount=100, mode="asset:autocall")
        self.assertAlmostEqual(acc("av")["value"], av["value"] - 100, places=6)
        self.assertAlmostEqual(next(p["value"] for p in acc("av")["positions"] if p["asset"] == "fe"), fe, places=6)
        # compte à compléter : sa valeur n'est pas suivie, le mouvement est seulement noté
        self.conn.execute("UPDATE accounts SET status='todo' WHERE id='per'")
        self.conn.commit()
        self.op("withdrawal", account="per", amount=999999)

    def test_valuations(self):
        q = lambda sql, *a: self.conn.execute(sql, a).fetchone()
        self.op("addasset", name="Euro", cls="Fonds euros", source="manual"); self.op("setprice", asset="euro", price=1, date="2026-01-02")
        self.op("addaccount", name="Contrat", kind="AV", avail="Disponible")
        self.op("statement", account="contrat", date="2026-01-02", positions=[{"asset": "euro", "qty": 1000, "avg_cost": 1}], cash=0)
        st, total = self.c._db_state(self.conn), self.c.build(self.conn)["total"]
        day = self.c.today()
        rows = [dict(kind="balance", account="contrat", asset="euro", value="1 025,00"), dict(kind="cash", account="contrat", value="10"),
                dict(kind="price", asset=self.asset, value="1234,5")]
        qty = q("SELECT SUM(qty) s FROM positions WHERE asset=?", self.asset)["s"]
        old = self.c.latest_price(self.conn, self.asset)[0]
        self.op("valuations", date=day, rows=rows)
        self.assertAlmostEqual(self.c.build(self.conn)["total"], total + 35 + qty * (1234.5 - old), places=2)
        p = q("SELECT qty, avg_cost FROM positions WHERE account='contrat'")
        self.assertAlmostEqual(p["qty"] * p["avg_cost"], 1000)  # les intérêts sont un gain
        self.assertEqual(q("SELECT value FROM meta WHERE key='releve:contrat:euro'")["value"], day)
        self.assertEqual(self.c.last_undo(self.conn)["label"], "3 relevés")
        self.undo()  # une seule annulation pour tout
        self.assertEqual(self.c._db_state(self.conn), st)
        # une seule ligne refusée : rien n'est enregistré
        for bad in (dict(rows[1], value="abc"), dict(rows[1], value="-1"), dict(rows[2], value="0"), dict(rows[0], asset="x"), dict(rows[1], account="x"), dict(kind="?")):
            with self.assertRaises(ValueError, msg=bad):
                self.op("valuations", date=day, rows=[rows[0], bad])
            self.assertEqual(self.c._db_state(self.conn), st, bad)
        for k in (dict(date="2999-01-01", rows=rows), dict(date="", rows=rows), dict(date=day, rows=[]), dict(date="2025-12-31", rows=rows[:1])):
            with self.assertRaises(ValueError, msg=k):
                self.op("valuations", **k)

    def test_keeps_later_prices(self):
        total = self.c.build(self.conn)["total"]
        self.op("deposit", account=self.pea, amount=50000)
        self.assertAlmostEqual(self.c.build(self.conn)["total"], total + 50000, places=2)
        self.conn.execute("INSERT INTO prices VALUES(?,?,?,?)", (self.asset, "2099-01-01", 7, "ft"))
        self.conn.execute("UPDATE assets SET last_status='ok', ticker='ft:y'")
        self.conn.commit()
        self.undo()
        self.assertEqual(self.c.latest_price(self.conn, self.asset)[0], 7)

    def test_refused_after_recurring_buy(self):
        self.op("deposit", account=self.pea, amount=500)
        self.conn.execute("UPDATE positions SET qty=qty+1 WHERE account=?", (self.pea,))
        self.conn.commit()
        st = self.c._db_state(self.conn)
        with self.assertRaisesRegex(ValueError, "impossible d'annuler"):
            self.undo()
        self.assertEqual(self.c._db_state(self.conn), st)
        self.assertIsNotNone(self.c.last_undo(self.conn))

    def test_only_the_displayed_one(self):
        self.op("income", account=self.pea, amount=1)
        first = self.c.last_undo(self.conn)["id"]
        self.op("income", account=self.pea, amount=2)
        with self.assertRaises(ValueError):
            self.op("undo", id=first)

    def test_failed_operation_leaves_nothing(self):
        st = self.c._db_state(self.conn)
        with self.assertRaises(Exception):
            self.op("statement", account=self.pea, positions=[{"asset": self.asset, "qty": 1}, {"asset": "x", "qty": "abc"}])
        self.assertEqual(self.c._db_state(self.conn), st)
        self.assertIsNone(self.c.last_undo(self.conn))
        self.assertEqual(self.copies(), [])

    def test_backups(self):
        st = self.c._db_state(self.conn)
        self.op("deposit", account=self.pea, amount=500)
        self.op("settings", key="tax", value={"tmi": 41})
        self.assertEqual(len(self.copies()), 1)
        b = sqlite3.connect(os.path.join(self.d, "sauvegardes", self.copies()[0]))
        b.row_factory = sqlite3.Row
        self.assertEqual(self.c._db_state(b), st)  # l'état d'avant l'opération
        b.close()
        self.c.BACKUP_KEEP = 3
        first = self.copies()[0]
        for i in range(4):
            self.op("income", account=self.pea, amount=1)
        self.assertEqual(len(self.copies()), 3)
        self.assertNotIn(first, self.copies())


class IndiceEtFrais(unittest.TestCase):
    def setUp(self):
        self.c = load_cairn()
        self.d = tempfile.mkdtemp()
        self.c.DB = os.path.join(self.d, "p.db")
        self.c.today = lambda: "2026-06-15"
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addaccount", name="AV", kind="AV", avail="Disponible", opened="2020-01-01")
        self.op("addasset", name="Fonds", cls="Actions", source="manual")
        self.op("setprice", asset="fonds", price=10)

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def bench(self, *rows):
        self.conn.executemany("INSERT OR REPLACE INTO benchmark VALUES(?,?)", rows)
        self.conn.commit()

    def test_same_flows_on_index(self):
        self.op("deposit", account="av", amount=1000, date="2024-06-15", mode="asset:fonds")
        self.op("withdrawal", account="av", amount=300, date="2025-06-14", mode="asset:fonds")
        self.assertEqual(self.c.build(self.conn)["compare"]["missing"], ["AV"])  # pas encore d'historique
        self.bench(("2024-06-14", 50), ("2025-06-13", 60), ("2026-06-12", 80))  # week-ends : dernière clôture
        x = self.c.build(self.conn)["compare"]
        self.assertAlmostEqual(x["total"]["index_value"], (1000 / 50 - 300 / 60) * 80)
        self.assertAlmostEqual(x["total"]["diff"], 700 - 1200)
        self.assertAlmostEqual(x["total"]["irr"], 0, places=6)
        self.assertGreater(x["total"]["index_irr"], 0.2)
        self.assertEqual(x["rows"][0]["index_value"], x["total"]["index_value"])

    def test_flow_older_than_index_is_not_compared(self):
        self.op("deposit", account="av", amount=1000, date="2005-01-03", mode="asset:fonds")
        self.bench(("2010-01-04", 20), ("2026-06-12", 80))
        x = self.c.build(self.conn)["compare"]
        self.assertEqual((x["total"], x["missing"]), (None, ["AV"]))

    def test_curve_ignores_snapshots_with_other_flows(self):
        self.op("deposit", account="av", amount=1000, date="2026-01-05", mode="asset:fonds")
        self.bench(*[("2026-%02d-05" % m, 50 + m) for m in range(1, 7)], ("2026-06-12", 60))
        for d, inv in (("2026-02-05", 0), ("2026-03-05", 1000), ("2026-04-05", 1000)):
            self.conn.execute("INSERT INTO snapshots VALUES(?,?,?,?)", (d, 1000, 1000, inv))
        self.assertEqual([p[0] for p in self.c.build(self.conn)["compare"]["curve"]], ["2026-03-05", "2026-04-05", "2026-06-15"])

    HIST = ('<tr><td class="x"><span class="a">Friday, June 12, 2026</span><span class="b">Fri, Jun 12, 2026</span></td><td>1,130.79</td>'
            '<td>1,131.00</td><td>1,129.00</td><td>1,130.57</td><td><span class="a">56,642</span></td></tr>')

    def test_history_download_and_split(self):
        self.op("deposit", account="av", amount=1000, date="2024-06-15", mode="asset:fonds")
        self.c.http_get = lambda url, timeout=15: json.dumps({"html": "<table><tr><th>Date</th></tr>" + self.HIST + "</table>"})
        self.assertEqual(self.c.ft_history("1", "2024-01-01", "2026-06-15"), [("2026-06-12", 1130.57)])
        calls = []
        def hist(k):
            def f(xid, start, end):
                calls.append(start)
                return [(d, p / k) for d, p in (("2024-06-10", 50.0), ("2026-06-11", 80.0), ("2026-06-12", 81.0)) if d >= start]
            return f
        rows = lambda: [r[1] for r in self.conn.execute("SELECT * FROM benchmark ORDER BY date")]
        self.c.ft_history = hist(1); self.c.update_benchmark(self.conn); self.c.update_benchmark(self.conn)
        self.assertEqual(calls, ["2024-06-05", "2026-06-02"])  # puis seulement les derniers jours
        self.c.ft_history = hist(10); self.c.update_benchmark(self.conn)  # parts divisées par 10 : tout est repris
        self.assertEqual(rows(), [5.0, 8.0, 8.1])
        def boom(*a): raise OSError("réseau")
        self.c.ft_history = boom; self.c.update_benchmark(self.conn)
        self.assertEqual(rows(), [5.0, 8.0, 8.1])

    def test_fees(self):
        self.op("addasset", name="Euro", cls="Fonds euros", source="manual"); self.op("setprice", asset="euro", price=1)
        self.op("statement", account="av", positions=[{"asset": "fonds", "qty": 100}, {"asset": "euro", "qty": 1000}], cash=0)
        f = lambda: self.c.build(self.conn)["fees"]
        self.assertEqual(f()["missing"], ["Fonds", "contrat AV"])
        self.conn.execute("UPDATE assets SET fee_auto=1.5 WHERE id='fonds'"); self.conn.commit()
        self.op("editaccount", account="av", fee="0,6")
        x = f()
        self.assertEqual((x["missing"], round(x["support"], 6), round(x["contract"], 6)), ([], 15, 6))  # contrat : pas sur le fonds euros
        self.assertAlmostEqual(x["rate"], 21 / 2000)
        g = (0.05 + 0.025) / 2
        self.assertAlmostEqual(x["impact"], 2000 * (1 + g) ** 20 * (1 - (1 - 21 / 2000) ** 20), places=4)
        self.op("editasset", asset="fonds", fee="2")
        self.assertEqual(f()["support"], 20)  # la saisie l'emporte
        self.op("editasset", asset="fonds", fee="")
        self.assertEqual(f()["support"], 15)
        for bad in ("-1", "abc", "50"):
            with self.assertRaises(ValueError):
                self.op("editasset", asset="fonds", fee=bad)

    def test_fee_read_on_pages(self):
        self.assertEqual(self.c.ft_fee("<th>Ongoing charge</th><td>0.20%</td>"), 0.2)
        self.assertIsNone(self.c.ft_fee("<th>Ongoing charge</th><td>--</td>"))
        self.assertEqual(self.c.bourso_fee("<p>Droits d&#039;entrée * 4 %</p><p>Frais courant <i>dont frais de gestion</i></p><p>1,8 %</p><p>1,5 %</p>"), 1.8)
        self.assertEqual(self.c.bourso_fee("<li>Frais d'entrée</li><li>0 %</li><li>Frais de gestion maximum</li><li>0,2 %</li>"), 0.2)
        self.assertIsNone(self.c.bourso_fee("<p>Frais de notaire</p>"))


class Cloture(unittest.TestCase):
    """Clôturer un compte, le rouvrir, et corriger un mouvement ou un revenu déjà enregistré."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.day = "2025-06-15"
        self.c.today = lambda: self.day
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addasset", name="Parts", cls="Actions", source="manual")
        self.op("setprice", asset="parts", price=10, date="2024-06-15")
        for n in ("Ancien", "Actuel"):
            self.op("addaccount", name=n, kind="PEA", avail="Disponible", opened="2024-06-15")
            self.op("deposit", account=n.lower(), amount=1000, date="2024-06-15", mode="asset:parts")
        self.op("addrecurring", account="ancien", amount=50, day=1, next_due="2030-01-01")
        self.day = "2026-06-15"

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def build(self):
        return self.c.build(self.conn)

    def close(self, **k):
        return self.op("closeaccount", **dict(dict(account="ancien", amount="1 200", date="2026-03-01"), **k))

    def test_close_keeps_gain_and_leaves_lists(self):
        self.close()
        o = self.build()
        self.assertEqual([a["id"] for a in o["accounts"]], ["actuel"])
        z = o["closed"][0]
        self.assertEqual((z["id"], z["closed"], z["value"], z["gain"], z["positions"], z["monthly"]), ("ancien", "2026-03-01", 0, 200, [], 0))
        self.assertAlmostEqual(z["irr"], 1.2 ** (365 / 624) - 1, places=2)
        self.assertEqual((o["total"], o["tracked_gain"], o["monthly"]), (1000, 200, 0))
        self.assertGreater(o["irr"], 0)
        self.assertEqual([r["id"] for r in o["tax"]["rows"]], ["actuel"])
        self.assertEqual(len(o["benchmarks"]["ceilings"]["rows"]), 1)
        self.assertEqual({m["account_id"] for m in o["milestones"]}, {"actuel"})

    def test_history_goes_to_zero_on_closing_day(self):
        self.close()  # une photo du 15/06/2025 valait 2 000 € ; la clôture est antérieure à la photo du jour
        pts = {p["date"]: p for p in self.build()["evolution"]["points"]}
        self.assertEqual((pts["2025-06-15"]["value"], pts["2025-06-15"]["invested"]), (2000, 2000))
        self.assertEqual((pts["2026-03-01"]["value"], pts["2026-03-01"]["invested"]), (1000, 800))
        self.assertEqual(pts["2026-06-15"]["value"], 1000)
        self.op("reopenaccount", account="ancien")
        pts = {p["date"]: p["value"] for p in self.build()["evolution"]["points"]}
        self.assertEqual((pts["2025-06-15"], pts["2026-03-01"], pts["2026-06-15"]), (2000, 1000, 1000))

    def test_benchmark_total_includes_closed(self):
        self.conn.executemany("INSERT INTO benchmark VALUES(?,?)", [("2024-06-14", 100), ("2026-02-27", 100), ("2026-06-12", 110)])
        self.close()
        C = self.build()["compare"]
        self.assertEqual([r["id"] for r in C["rows"]], ["actuel"])
        self.assertAlmostEqual(C["total"]["index_value"], (20 - 12) * 110)
        self.assertAlmostEqual(C["total"]["diff"], 1000 - 880)

    def test_closed_account_refuses_movements(self):
        self.close()
        rec = self.conn.execute("SELECT id FROM recurring").fetchone()["id"]
        before = self.c._db_state(self.conn)
        for t, k in (("deposit", dict(account="ancien", amount=1)), ("income", dict(account="ancien", amount=1)), ("statement", dict(account="ancien", positions=[], cash=5)),
                     ("closeaccount", dict(account="ancien", amount=0, date="2026-03-01")), ("editrecurring", dict(id=rec, active=1)),
                     ("valuations", dict(date=self.day, rows=[dict(kind="cash", account="ancien", value=5)]))):
            with self.assertRaises(ValueError, msg=t):
                self.op(t, **k)
        self.assertEqual(self.c._db_state(self.conn), before)

    def test_close_input_checked(self):
        before = self.c._db_state(self.conn)
        for k in (dict(date="2026-07-01"), dict(date="2024-01-01"), dict(date=""), dict(amount="-1"), dict(amount=""), dict(account="absent")):
            with self.assertRaises(ValueError, msg=k):
                self.close(**k)
        self.assertEqual(self.c._db_state(self.conn), before)
        self.op("deposit", account="ancien", amount=5, date="2026-05-01", mode="cash")
        with self.assertRaisesRegex(ValueError, "01/05/2026"):
            self.close()
        self.close(amount=0, date=self.day)  # compte sans valeur : aucun retrait noté
        self.assertEqual(len(self.build()["closed"][0]["flows"]), 2)

    def test_short_lived_account_not_annualised(self):
        self.op("closeaccount", account="ancien", amount=1100, date="2024-08-15")  # tenu deux mois, clôturé depuis bientôt deux ans
        z = self.build()["closed"][0]
        self.assertEqual((z["gain"], z["irr"]), (100, None))

    def test_same_name_after_closing(self):
        self.close()
        self.op("addaccount", name="Ancien", kind="PEA", avail="Disponible")
        self.assertEqual({a["id"] for a in self.build()["accounts"]}, {"actuel", "ancien_2"})

    def test_edit_flow_changes_history_only(self):
        f = self.build()["accounts"][0]["flows"][0]["id"]
        value = self.build()["total"]
        self.op("editflow", id=f, amount="800,50", date="2024-07-01", label="versement")
        o = self.build()
        self.assertEqual((o["total"], o["tracked_invested"]), (value, 1800.5))
        self.op("editflow", id=f, amount="-10", date="2024-07-01")
        self.assertEqual(self.conn.execute("SELECT label FROM flows WHERE id=?", (f,)).fetchone()["label"], "retrait")
        for k in (dict(amount=0), dict(amount="abc"), dict(date="2026-07-01"), dict(date=""), dict(id=99)):
            with self.assertRaises(ValueError, msg=k):
                self.op("editflow", **dict(dict(id=f, amount=5, date="2024-07-01"), **k))

    def test_edit_income(self):
        self.op("income", account="actuel", amount=30, date="2026-01-01", kind="dividend", dest="cash", asset="parts")
        self.op("income", account="actuel", amount=30, date="2026-01-01", kind="dividend", dest="in")
        value = self.build()["total"]
        self.op("editincome", id=1, amount=20, date="2026-02-01", kind="coupon", asset="")
        self.assertEqual(tuple(self.conn.execute("SELECT date,amount,kind,dest,asset FROM incomes WHERE id=1").fetchone()), ("2026-02-01", 20, "coupon", "cash", None))
        self.op("editincome", id=2, amount=30, date="2026-01-01", dest="out")
        self.assertEqual((self.build()["total"], self.build()["income"]["paid_out"]), (value, 30))
        for k in (dict(id=1, dest="out"), dict(id=2, dest="cash"), dict(id=2, amount=0), dict(id=2, date="2027-01-01"), dict(id=2, kind="x"), dict(id=9)):
            with self.assertRaises(ValueError, msg=k):
                self.op("editincome", **dict(dict(amount=5, date="2026-01-01"), **k))


class IndiceMelangeEtSuppressions(unittest.TestCase):
    """Indice à la répartition du compte ; suppression d'un compte, d'un actif et d'un cours saisis par erreur."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.c.today = lambda: "2026-06-15"
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        for n, cls in (("Monde", "Actions"), ("Euro", "Fonds euros")):
            self.op("addasset", name=n, cls=cls, source="manual")
            self.op("setprice", asset=n.lower(), price=10, date="2025-06-15")
        self.op("addaccount", name="AV", kind="AV", avail="Disponible", opened="2025-06-15")
        self.conn.executemany("INSERT INTO benchmark VALUES(?,?)", [("2025-06-15", 100), ("2026-06-15", 120)])
        self.conn.commit()

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def test_blended_index(self):
        for a, amt in (("monde", 250), ("euro", 750)):
            self.op("deposit", account="av", amount=amt, date="2025-06-15", mode="asset:" + a)
        x = self.c.build(self.conn)["compare"]
        self.assertAlmostEqual(x["total"]["index_value"], 1200)  # l'indice seul ne change pas
        r = self.c.settings(self.conn)["projection"]["returns"]["Fonds euros"] / 100
        self.assertAlmostEqual(x["mix"]["share"], 0.25)
        self.assertAlmostEqual(x["mix"]["total"]["index_value"], 250 * 1.2 + 750 * (1 + r), 0)
        self.assertAlmostEqual(x["mix"]["rows"][0]["diff"], x["mix"]["total"]["diff"])
        # tout en actions : les deux comparaisons se rejoignent
        self.op("statement", account="av", positions=[dict(asset="monde", qty=100), dict(asset="euro", qty=0)])
        x = self.c.build(self.conn)["compare"]
        self.assertAlmostEqual(x["mix"]["total"]["index_value"], x["total"]["index_value"])

    def test_closed_account_takes_whole_mix(self):
        self.op("addaccount", name="Vieux", kind="PEA", avail="Disponible", opened="2025-06-15")
        self.op("deposit", account="vieux", amount=100, date="2025-06-15", mode="asset:monde")
        self.op("deposit", account="av", amount=1000, date="2025-06-15", mode="asset:euro")
        self.op("closeaccount", account="vieux", amount="100", date="2026-06-15")
        x = self.c.build(self.conn)["compare"]["mix"]
        self.assertEqual([r["id"] for r in x["rows"]], ["av"])
        self.assertAlmostEqual(x["share"], 0)

    def test_delete_account(self):
        self.op("addrecurring", account="av", amount=50, day=1, next_due="2030-01-01")
        self.op("deposit", account="av", amount=100, date="2026-06-01", mode="asset:monde")
        with self.assertRaisesRegex(ValueError, "versements ou retraits, des supports, un versement récurrent"):
            self.op("deleteaccount", account="av")
        self.op("addaccount", name="Doublon", kind="Livret", avail="Immédiat")
        self.op("deleteaccount", account="doublon")
        self.assertEqual([a["id"] for a in self.c.build(self.conn)["accounts"]], ["av"])
        self.op("undo", id=self.c.last_undo(self.conn)["id"])
        self.assertIn("doublon", [a["id"] for a in self.c.build(self.conn)["accounts"]])

    def test_delete_asset(self):
        self.op("addrecurring", account="av", amount=50, day=1, next_due="2030-01-01", alloc=json.dumps([dict(asset="euro", pct=100)]))
        with self.assertRaisesRegex(ValueError, "versement récurrent de AV"):
            self.op("deleteasset", asset="euro")
        self.op("deposit", account="av", amount=100, date="2026-06-01", mode="asset:monde")
        with self.assertRaisesRegex(ValueError, "détenu dans AV"):
            self.op("deleteasset", asset="monde")
        self.op("addasset", name="Faux", cls="Actions", source="manual")
        self.op("setprice", asset="faux", price=3)
        self.op("deleteasset", asset="faux")
        self.assertIsNone(self.c.latest_price(self.conn, "faux"))
        self.op("undo", id=self.c.last_undo(self.conn)["id"])
        self.assertEqual(self.c.latest_price(self.conn, "faux")[0], 3)

    def test_delete_price(self):
        self.op("deposit", account="av", amount=100, date="2025-06-15", mode="asset:monde")
        with self.assertRaisesRegex(ValueError, "seul cours"):
            self.op("deleteprice", asset="monde", date="2025-06-15")
        self.op("setprice", asset="monde", price=1000, date="2026-06-10")
        self.op("deleteprice", asset="monde", date="2026-06-10")
        self.assertEqual(self.c.latest_price(self.conn, "monde")[0], 10)
        with self.assertRaisesRegex(ValueError, "introuvable"):
            self.op("deleteprice", asset="monde", date="2026-06-10")


class Retraite(unittest.TestCase):
    """Phase de retraite de la projection, en euros d'aujourd'hui."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.c.today = lambda: "2026-01-15"
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addaccount", name="Livret", kind="Livret", avail="Immédiat")
        self.op("deposit", account="livret", amount=120000, date="2026-01-15")

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def ret(self, **k):
        base = dict(inflation=0, spread=0, retire_return=0, retire_year=2026, returns={"Livrets": 0, "Espèces": 0})
        self.op("settings", key="projection", value=dict(base, **k))
        return self.c.build(self.conn)["retirement"]

    def test_duration(self):
        r = self.ret(retire_spend=1500, pension=500, retire_years=10)
        m = r["scenarios"]["mid"]
        self.assertTrue(r["now"])
        self.assertEqual((r["tax"], m["months"], m["until"], m["covers"]), (0, 120, "2036-01", True))
        self.assertAlmostEqual(m["spend"], 1500)  # 120 000 € sur 120 mois, plus la pension
        self.assertAlmostEqual(m["needed"], 120000)
        k = r["scenarios"]["crash"]
        self.assertEqual((k["start"], k["months"], k["covers"]), (84000, 84, False))
        self.assertEqual((r["points"][0]["mid"], r["points"][-1]["mid"]), (120000, 0))
        r = self.ret(retire_spend=1500, pension=1500)
        self.assertIsNone(r["scenarios"]["crash"]["until"])  # pension suffisante : épargne intacte

    def test_rates_are_real(self):
        """Un rendement égal à l'inflation revient à un rendement nul ; dépenser la somme possible épuise juste l'épargne."""
        r = self.ret(retire_spend=1000, retire_years=10, inflation=3, retire_return=3)
        self.assertEqual(r["scenarios"]["mid"]["months"], 120)
        r = self.ret(retire_years=25, inflation=2, retire_return=4, spread=1)
        S = r["scenarios"]
        self.assertTrue(S["low"]["spend"] < S["mid"]["spend"] < S["high"]["spend"])
        r = self.ret(retire_years=25, inflation=2, retire_return=4, retire_spend=S["mid"]["spend"])
        self.assertAlmostEqual(r["points"][-1]["mid"], 0, places=2)
        self.assertEqual(r["scenarios"]["mid"]["months"], 300)

    def test_late_pension(self):
        k = dict(retire_spend=1500, retire_income=500, pension=700, pension_year=2031, retire_years=10)
        r = self.ret(**k)
        m = r["scenarios"]["mid"]
        self.assertEqual((r["pension_start"], r["wait"], r["draw"]), ("2031-01", 60, (1000, 300)))
        self.assertEqual((m["months"], m["until"]), (260, "2047-09"))  # 60 mois à 1 000 €, puis 200 mois à 300 €
        self.assertAlmostEqual(m["needed"], 60 * 1000 + 60 * 300)
        self.assertAlmostEqual(m["spend"], 500 + (120000 + 700 * 60) / 120)
        # dépense possible inférieure à la pension : seule l'attente entame l'épargne
        self.assertAlmostEqual(self.ret(**dict(k, pension=5000))["scenarios"]["mid"]["spend"], 500 + 120000 / 60)
        self.assertEqual(self.ret(**dict(k, pension_year=2020))["wait"], 0)

    def test_locked_savings(self):
        """Un PER bloqué ne finance pas les années d'avant son déblocage."""
        self.op("addaccount", name="PER", kind="PER", avail="Bloqué", maturity="2036-01-01")
        self.op("deposit", account="per", amount=120000, date="2026-01-15")
        self.op("settings", key="tax", value={"per_deducted": False})
        r = self.ret(retire_spend=1500, retire_years=12)
        m = r["scenarios"]["mid"]
        self.assertEqual((r["tax"], m["start"], m["months"], m["stuck"], m["covers"]), (0, 240000, 80, 120000, False))
        self.assertAlmostEqual(m["spend"], 1000)  # 120 000 € sur les 120 premiers mois, bien que le total permette 1 667 €
        self.assertAlmostEqual(m["needed"] - m["start"], 1500 * 120 - 120000)
        m = self.ret(retire_spend=1000, retire_years=20)["scenarios"]["mid"]
        self.assertEqual((m["months"], m["stuck"], m["covers"]), (240, 0, True))
        self.op("editaccount", account="per", maturity="")
        r = self.ret(retire_spend=1000)
        self.assertEqual((r["locked"], r["undated"]), ([], ["PER"]))

    def test_possible_spend_is_exact(self):
        """La dépense annoncée tient juste sur la durée ; un peu plus ne tient pas."""
        self.op("addaccount", name="PER", kind="PER", avail="Bloqué", maturity="2034-05-01")
        self.op("deposit", account="per", amount=90000, date="2026-01-15")
        k = dict(retire_year=2030, retire_years=25, inflation=2, retire_return=4, pension=600, pension_year=2039, retire_income=50, returns={"Livrets": 2, "Espèces": 1})
        s = self.ret(**k)["scenarios"]["mid"]["spend"]
        self.assertTrue(self.ret(**dict(k, retire_spend=s - 0.01))["scenarios"]["mid"]["covers"])
        self.assertFalse(self.ret(**dict(k, retire_spend=s + 1))["scenarios"]["mid"]["covers"])

    def test_departure(self):
        self.assertIsNone(self.ret(retire_year=None))
        self.op("settings", key="targets", value={"horizon": 2040, "expenses": 900})
        r = self.ret(retire_year=None, years=5)  # départ au-delà de l'horizon de la projection
        self.assertEqual((r["source"], r["start"], r["spend"], r["months"]), ("horizon", "2040-01", 900, 168))
        self.assertEqual(r["scenarios"]["mid"]["start"], 120000)
        self.op("addaccount", name="PER", kind="PER", avail="Bloqué", maturity="2050-10-01")
        r = self.ret(retire_year=None)
        self.assertEqual((r["source"], r["start"], r["locked"]), ("PER", "2050-10", []))
        self.op("deposit", account="per", amount=100, date="2026-01-15")
        self.assertEqual([(x["name"], x["month"]) for x in self.ret(retire_year=2045)["locked"]], [("PER", "2050-10")])

    def test_tax(self):
        self.op("addasset", name="Parts", cls="Actions", source="manual")
        self.op("setprice", asset="parts", price=10)
        self.op("addaccount", name="Titres", kind="CTO", avail="Disponible", opened="2020-01-01")
        self.op("deposit", account="titres", amount=60000, date="2026-01-15", mode="asset:parts")
        self.op("setprice", asset="parts", price=20)
        r = self.ret(retire_spend=1000)
        P = self.c.tax_rates(self.c.DEFAULTS["tax"])
        tax = 60000 * (P["pfu_ir"] + P["ps"]) / 240000  # la moitié du CTO est du gain, le livret n'est pas imposé
        self.assertAlmostEqual(r["tax"], tax)
        self.assertAlmostEqual(r["draw"][0], 1000 / (1 - tax))
        # la part de gains, donc l'impôt, augmente jusqu'au départ
        self.assertGreater(self.ret(retire_year=2036, returns={"Livrets": 0, "Actions": 7})["tax"], tax)

    def test_invalid_settings(self):
        for k in (dict(retire_years="abc"), dict(retire_years=0), dict(retire_return=-150, spread=5), dict(retire_year=9999), dict(retire_year=1990), dict(pension=-10), dict(pension=10, pension_year=9999), dict(pension=10, pension_year=1990)):
            # refusées à la saisie, ces valeurs peuvent rester d'une ancienne version : le calcul doit les supporter
            v = dict(inflation=0, spread=0, retire_return=0, retire_year=2026, retire_spend=1000, returns={"Livrets": 0, "Espèces": 0})
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES('settings:projection',?)", (json.dumps(dict(v, **k)),))
            self.conn.commit()
            r = self.c.build(self.conn)["retirement"]
            json.dumps(r, allow_nan=False)
            self.assertLessEqual(r["months"], 600)


class Restauration(unittest.TestCase):
    """Remplacer la base par une copie automatique ou un export, depuis la page Réglages."""
    def setUp(self):
        self.c = load_cairn()
        self.d = tempfile.mkdtemp()
        self.c.DB = os.path.join(self.d, "p.db")
        self.c.today = lambda: "2026-06-15"
        self.add("Un")
        self.add("Deux")

    def add(self, name):
        with contextlib.closing(self.c.connect()) as k:
            self.c.do_op(k, dict(type="addaccount", name=name, kind="Livret", avail="Immédiat"))

    def names(self):
        with contextlib.closing(self.c.connect()) as k:
            return sorted(r["name"] for r in k.execute("SELECT name FROM accounts"))

    def test_copy(self):
        L = self.c.list_copies()
        self.assertEqual([(x["accounts"], x["last"]) for x in L], [(1, "nouveau compte Un"), (0, None)])
        r = self.c.restore(dict(copy=L[0]["name"], dry=True))
        self.assertEqual((r["current"]["accounts"], r["new"]["accounts"]), (2, 1))
        self.assertEqual((self.names(), len(self.c.list_copies())), (["Deux", "Un"], 2))  # simple comparaison : rien n'a changé
        self.c.restore(dict(copy=L[0]["name"]))
        self.assertEqual(self.names(), ["Un"])
        self.c.restore(dict(copy=self.c.list_copies()[0]["name"]))  # la première ligne permet de revenir en arrière
        self.assertEqual(self.names(), ["Deux", "Un"])

    def test_oldest_copy_survives_rotation(self):
        """La copie faite avant de restaurer chasse la plus ancienne : celle qu'on restaure est déjà lue."""
        self.c.BACKUP_KEEP = 2
        self.c.restore(dict(copy=self.c.list_copies()[-1]["name"]))
        self.assertEqual(self.names(), [])
        self.assertEqual(len(self.c.list_copies()), 2)

    def test_refused(self):
        before = self.names()
        os.rename(os.path.join(self.d, "sauvegardes", self.c.list_copies()[0]["name"]), os.path.join(self.d, "autre.db"))
        for d, msg in ((dict(copy="../autre.db"), "introuvable"), (dict(copy=os.path.join(self.d, "autre.db")), "introuvable"), (dict(data=[]), "non reconnu"),
                       (dict(), "non reconnu"), (dict(data=dict(format="cairn-export", version=99, accounts=[])), "plus récente"),
                       (dict(data=dict(format="cairn-export", version=1, accounts=[3])), "abîmé")):
            with self.assertRaisesRegex(ValueError, msg):
                self.c.restore(d)
        self.c.JOB["running"] = True
        with self.assertRaisesRegex(ValueError, "actualisation est en cours"):
            self.c.restore(dict(copy=self.c.list_copies()[0]["name"]))
        self.assertEqual(self.names(), before)

    def test_export_file(self):
        with contextlib.closing(self.c.connect()) as k:
            data = json.loads(json.dumps(self.c.export_data(k)))
        self.add("Trois")
        self.c.restore(dict(data=data))
        self.assertEqual(self.names(), ["Deux", "Un"])
        with contextlib.closing(self.c.connect()) as k:
            self.assertEqual(self.c.build(k)["meta"]["last_export"], "2026-06-15")

    def test_failed_command_line_import_keeps_database(self):
        """import --replace vérifie le fichier avant de toucher à la base."""
        bad = os.path.join(self.d, "bad.json")
        with open(bad, "w") as f:
            json.dump(dict(format="cairn-export", version=99, accounts=[]), f)
        r = run(self.c.DB, "import", bad, "--replace")
        self.assertEqual(r.returncode, 1)
        self.assertIn("plus récente", r.stderr)
        self.assertEqual(self.names(), ["Deux", "Un"])


class BilanAnnuel(unittest.TestCase):
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.day = "2024-03-01"
        self.c.today = lambda: self.day
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addasset", name="Parts", cls="Actions", source="manual")
        self.op("setprice", asset="parts", price=10)
        self.op("addaccount", name="Titres", kind="CTO", avail="Disponible", opened="2024-03-01")
        self.op("deposit", account="titres", amount=1000, date="2024-03-01", mode="asset:parts")

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def years(self):
        return {y["year"]: y for y in self.c.build(self.conn)["years"]}

    def test_years(self):
        self.day = "2024-12-28"  # photo trois jours avant la fin de l'année
        self.op("setprice", asset="parts", price=12)
        self.day = "2025-06-30"
        self.op("deposit", account="titres", amount=120, date="2024-12-30", mode="asset:parts")  # versé après la photo
        self.op("income", account="titres", amount=50, date="2025-05-01", kind="dividend", dest="out")
        self.op("setprice", asset="parts", price=15)
        self.op("withdrawal", account="titres", amount=150, date="2025-06-30", mode="prorata")
        Y = self.years()
        a, b = Y[2024], Y[2025]
        self.assertEqual((a["partial"], b["partial"]), (False, True))
        self.assertEqual((a["start"], a["deposits"]), (0, 1120))
        self.assertAlmostEqual(a["end"], 1320)
        self.assertAlmostEqual(a["gain"], 200)
        self.assertAlmostEqual(b["start"], 1320)
        self.assertEqual((b["deposits"], b["withdrawals"], b["income"]), (0, 150, 50))
        self.assertAlmostEqual(b["gain"], b["end"] - 1320 + 150 + 50)
        self.assertAlmostEqual(b["rate"], b["gain"] / 1320)
        # les gains des années s'additionnent jusqu'à la plus-value totale
        self.assertAlmostEqual(a["gain"] + b["gain"], self.c.build(self.conn)["tracked_gain"])

    def test_unknown_values(self):
        self.day = "2026-02-01"  # aucune photo fin 2024 ni fin 2025
        Y = self.years()
        self.assertIsNone(Y[2024]["end"])
        self.assertEqual((Y[2024]["deposits"], Y[2024]["gain"], Y[2024]["since"]), (1000, None, None))
        self.assertNotIn(2025, Y)  # ni valeur connue ni mouvement : rien à montrer
        self.assertIsNone(Y[2026]["gain"])
        self.assertAlmostEqual(Y[2026]["since"], self.c.build(self.conn)["tracked_gain"])

    def test_closed_and_estimated(self):
        self.conn.execute("INSERT INTO account_history VALUES('2024-12-31','titres',1100,1,NULL)")
        self.conn.commit()
        self.day = "2025-04-01"
        self.op("closeaccount", account="titres", amount="1300", date="2025-04-01")
        Y = self.years()
        self.assertTrue(Y[2024]["est"])
        self.assertAlmostEqual(Y[2024]["gain"], 100)
        self.assertEqual(Y[2025]["end"], 0)
        self.assertAlmostEqual(Y[2025]["gain"], 200)
        self.day = "2026-04-01"
        self.assertNotIn(2026, self.years())  # compte clôturé : plus rien à dire


class LivretEtPeriodes(BilanAnnuel):
    """Mêmes versements sur un Livret A ou sur l'ETF, par année et depuis le début."""
    test_years = test_unknown_values = test_closed_and_estimated = None

    def periods(self):
        return {p["year"]: p for p in self.c.build(self.conn)["compare"]["periods"]}

    def bench(self, *rows):
        self.conn.executemany("INSERT OR REPLACE INTO benchmark VALUES(?,?)", rows)
        self.conn.commit()

    def test_livret_growth(self):
        D, g = self.c.D, self.c.livret_growth
        self.assertEqual([d for d, r in self.c.LIVRET_RATES], sorted(d for d, r in self.c.LIVRET_RATES))
        self.assertEqual(g(D("2024-03-01"), D("2024-03-01")), 1)
        self.assertAlmostEqual(g(D("2022-12-31"), D("2023-12-31")), 1 + (32 * 2 + 333 * 3) / 36500)
        y23, y24 = g(D("2022-12-31"), D("2023-12-31")), g(D("2023-12-31"), D("2024-12-31"))
        self.assertAlmostEqual(y24, 1 + 0.03 * 366 / 365)
        self.assertAlmostEqual(g(D("2022-12-31"), D("2024-12-31")), y23 * y24)  # capitalisation au 31 décembre
        self.assertAlmostEqual(g(D("2025-01-31"), D("2025-02-02")), 1 + (3 + 2.4) / 36500)  # changement de taux

    def test_since_opening(self):
        self.bench(("2024-03-01", 100), ("2025-02-28", 110))
        self.day = "2025-03-01"
        self.op("setprice", asset="parts", price=10.5)
        p = self.periods()[None]
        g = self.c.livret_growth(self.c.D("2024-03-01"), self.c.D("2025-03-01"))
        self.assertAlmostEqual(p["gain"], 50)
        self.assertAlmostEqual(p["livret"]["gain"], 1000 * (g - 1))
        self.assertAlmostEqual(p["index"]["gain"], 100)
        self.assertAlmostEqual(p["livret"]["diff"], 50 - p["livret"]["gain"])
        self.assertAlmostEqual(p["index"]["rate"], 0.1, 3)
        self.assertEqual(p["rows"][0]["livret"], p["livret"]["gain"])

    def test_year_starts_from_known_value(self):
        self.day = "2024-12-31"
        self.op("setprice", asset="parts", price=12)
        self.day = "2025-06-30"
        self.op("deposit", account="titres", amount=600, date="2025-03-31", mode="asset:parts")
        self.op("income", account="titres", amount=50, date="2025-05-01", kind="dividend", dest="out")
        self.bench(("2024-12-31", 100), ("2025-03-31", 80), ("2025-04-30", 100), ("2025-06-30", 110))
        p, y, D, g = self.periods()[2025], self.years()[2025], self.c.D, self.c.livret_growth
        end = D("2025-06-30")
        self.assertAlmostEqual(p["gain"], y["gain"])
        self.assertAlmostEqual(p["rate"], y["rate"])
        self.assertAlmostEqual(p["index"]["gain"], 1200 * 1.1 + 600 * 110 / 80 - 50 * 1.1 + 50 - 1800)
        self.assertAlmostEqual(p["livret"]["gain"], sum(e * (g(D(d), end) - 1) for d, e in (("2024-12-31", 1200), ("2025-03-31", 600), ("2025-05-01", -50))))
        self.assertEqual(p["curve"][0][:4], ["2024-12-31", 0, 0, 0])
        self.assertEqual(p["curve"][-1][:2], ["2025-06-30", round(p["gain"], 2)])

    def test_missing_prices_and_unknown_year(self):
        self.day = "2026-02-01"  # valeur fin 2025 inconnue, aucun cours de l'ETF
        P = self.periods()
        self.assertEqual(list(P), [None])
        self.assertIsNone(P[None]["index"])
        self.assertIsNone(P[None]["rows"][0]["index"])
        self.assertGreater(P[None]["livret"]["gain"], 0)

    def test_closed_account_stops_at_closing(self):
        self.day = "2025-03-01"
        self.op("closeaccount", account="titres", amount="1000", date="2025-03-01")
        a = self.periods()[None]["livret"]["gain"]
        self.day = "2026-12-01"
        self.assertAlmostEqual(self.periods()[None]["livret"]["gain"], a)


class VariationEtExport(unittest.TestCase):
    """Variation sur 30 jours (versé, gains, reste) et date du dernier export."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.day = "2026-01-01"
        self.c.today = lambda: self.day
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addasset", name="Parts", cls="Actions", source="manual")
        self.op("setprice", asset="parts", price=10, date="2026-01-01")
        self.op("addaccount", name="Titres", kind="Compte-titres", avail="Disponible", opened="2025-01-01")
        self.op("deposit", account="titres", amount=1000, date="2026-01-01", mode="asset:parts")

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def month(self):
        return self.c.build(self.conn)["month"]

    def test_split(self):
        self.assertIsNone(self.month())  # pas de photo assez ancienne
        self.c.snapshot(self.conn)
        self.day = "2026-02-05"
        self.op("deposit", account="titres", amount=200, date="2026-02-01", mode="asset:parts")
        self.op("setprice", asset="parts", price=11, date="2026-02-05")
        m = self.month()
        self.assertEqual(m["date"], "2026-01-01")
        self.assertAlmostEqual(m["delta"], 320)
        self.assertAlmostEqual(m["split"]["deposits"], 200)
        self.assertAlmostEqual(m["split"]["gain"], 120)
        self.assertAlmostEqual(m["split"]["other"], 0)
        # un revenu sorti est un gain, compensé par la sortie
        self.op("income", account="titres", amount=30, date="2026-02-03", kind="dividend", dest="out")
        s = self.month()["split"]
        self.assertAlmostEqual(s["paid_out"], 30)
        self.assertAlmostEqual(s["gain"], 150)
        self.assertAlmostEqual(s["deposits"] + s["gain"] - s["paid_out"] + s["other"], self.month()["delta"])

    def test_no_split_when_past_flow_added(self):
        """Un versement antidaté gonfle le versé sans mouvement dans la période : pas de répartition trompeuse."""
        self.c.snapshot(self.conn)
        self.day = "2026-02-05"
        self.op("deposit", account="titres", amount=500, date="2025-06-01", mode="asset:parts")
        m = self.month()
        self.assertIsNone(m["split"])
        self.assertGreater(m["delta"], 0)

    def test_last_export(self):
        last = lambda c: self.c.build(c)["meta"].get("last_export")
        self.assertIsNone(last(self.conn))
        path = os.path.join(tempfile.mkdtemp(), "e.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.c.export_json(path)
            self.assertEqual(last(self.conn), "2026-01-01")
            self.day = "2026-03-01"
            self.c.DB = os.path.join(tempfile.mkdtemp(), "r.db")
            self.c.import_json(path)  # restaurer : la date du fichier relu
        r = self.c.connect()
        self.addCleanup(r.close)
        self.assertEqual(last(r), "2026-01-01")


class Bareme(unittest.TestCase):
    """Rappels de vérification du barème, plafonds et garanties réglables."""
    def setUp(self):
        self.c = load_cairn()
        self.c.DB = os.path.join(tempfile.mkdtemp(), "p.db")
        self.day = "2026-12-30"
        self.c.today = lambda: self.day
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.c.RATES_DATE = "2026-12-29"

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def set(self, key, **v):
        self.op("settings", key=key, value=dict(self.c.settings(self.conn)[key], **v))

    def due(self, day):
        self.day = day
        r = self.c.build(self.conn)["rates"]
        return r["due"], r["change"]

    def stored(self, key):
        return json.loads(self.conn.execute("SELECT value FROM meta WHERE key=?", ("settings:" + key,)).fetchone()["value"])

    def test_review_dates(self):
        self.assertEqual(self.due("2026-12-31"), (None, None))
        self.assertEqual(self.due("2027-01-01"), ("year", "2027-01-01"))
        self.set("tax", checked="2027-01-01")
        self.assertEqual(self.due("2027-02-01"), (None, None))  # aucun livret réglementé
        self.op("addaccount", name="Livret A", kind="Livret", avail="Immédiat", track_perf=0)
        self.assertEqual(self.due("2027-01-31"), (None, None))
        self.assertEqual(self.due("2027-02-01"), ("livrets", "2027-02-01"))
        self.assertEqual(self.due("2027-08-02"), ("livrets", "2027-08-01"))
        self.set("tax", checked="2027-08-02")
        self.assertEqual(self.due("2027-12-31"), (None, None))
        self.assertEqual(self.due("2028-03-01"), ("year", "2028-01-01"))
        with self.assertRaises(ValueError):
            self.set("tax", checked="2028-03-02")

    def test_limits_are_used(self):
        self.op("addaccount", name="Livret A", kind="Livret", avail="Immédiat", track_perf=0)
        self.op("deposit", account="livret_a", amount=24000, mode="cash")
        row = lambda: self.c.build(self.conn)["benchmarks"]["ceilings"]["rows"][0]
        self.assertTrue(row()["full"])
        self.set("limits", livretA="25 000", g_livrets=20000)
        self.assertEqual((row()["cap"], row()["left"], row()["full"]), (25000, 1000, False))
        self.assertEqual(self.c.build(self.conn)["benchmarks"]["guarantees"]["over"][0]["excess"], 4000)
        self.set("limits", livretA="")
        self.assertEqual((row()["cap"], self.stored("limits")), (22950, {"g_livrets": 20000}))
        for bad in ("abc", "-1"):
            with self.assertRaises(ValueError):
                self.set("limits", livretA=bad)

    def test_settings_refused(self):
        bad = [("projection", dict(years="abc"), "Horizon : « abc » n'est pas un nombre"), ("projection", dict(years=-5), "Horizon : entre 1 et 50 ans"),
               ("projection", dict(years="2,5"), "entier"), ("projection", dict(inflation="1e999"), "Inflation"), ("projection", dict(swr=0), "entre 0,1 et 100 %"),
               ("projection", dict(retire_year="50"), "quatre chiffres"), ("projection", dict(extra=-1), "négative"), ("projection", dict(goal=True), "nombre"),
               ("projection", dict(returns={"Actions": "x"}), "Rendement Actions"), ("projection", dict(returns=3), "inconnu"),
               ("targets", dict(targets={"Actions": "abc"}), "Cible Actions"), ("targets", dict(targets={"Actions": -5}), "négative"),
               ("targets", dict(horizon="bientôt"), "par exemple 2050"), ("targets", dict(line_max=150), "entre 0 et 100 %"),
               ("tax", dict(ps="beaucoup"), "Prélèvements sociaux"), ("tax", dict(pfu_ir=101), "entre 0 et 100 %"), ("limits", dict(pea="abc"), "Plafond")]
        for key, v, msg in bad:
            before = self.c.settings(self.conn)
            with self.subTest(v=v), self.assertRaisesRegex(ValueError, msg):
                self.set(key, **v)
            self.assertEqual(self.c.settings(self.conn), before)

    def test_settings_accepted(self):
        self.set("projection", years="25", inflation="-0,5", extra="1 250,50", retire_year="2050", returns={"Actions": "-2"})
        self.set("targets", contrib=None, horizon="2040", targets={"Actions": "60", "Fonds euros": 40})
        p = self.c.build(self.conn)["settings"]["projection"]
        self.assertEqual((p["years"], p["extra"], p["returns"]["Actions"]), ("25", "1 250,50", "-2"))
        # champ vidé : valeur par défaut
        self.set("projection", years="", inflation=" ", retire_year="", returns={"Actions": ""})
        p = self.c.settings(self.conn)["projection"]
        self.assertEqual((p["years"], p["inflation"], p["retire_year"], p["returns"]["Actions"]), (20, 2.0, None, 5.0))
        self.set("tax", ps="")
        self.assertEqual(self.c.settings(self.conn)["tax"]["ps"], 18.6)

    def test_refused_field_is_named(self):
        self.op("addaccount", name="PEA", kind="PEA", avail="Disponible", opened="2020-01-01")
        loan = dict(name="Prêt", rate=1, payment=500, end="2040-01-01")
        bad = [("deposit", dict(account="pea", amount="12x"), "amount", None, "« 12x » n'est pas un nombre"),
               ("withdrawal", dict(account="pea", amount=50), "amount", None, "retrait trop grand"),
               ("income", dict(account="pea", amount=5, date="2030-01-01"), "date", None, "futur"),
               ("statement", dict(account="pea", positions=[dict(asset="fonds", qty="abc")]), "qty", "fonds", "« abc »"),
               ("editaccount", dict(account="pea", fee=-1), "fee", None, "la valeur ne peut pas être négative"),
               ("editaccount", dict(account="pea", fee=30), "fee", None, "20 au plus"),
               ("addrecurring", dict(account="pea", amount=0, day=1, next_due="2027-02-01"), "amount", None, "supérieure à zéro"),
               ("addrecurring", dict(account="pea", amount=5, day=32, next_due="2027-02-01"), "day", None, "entre 1 et 31"),
               ("saveloan", dict(loan, rate="x"), "rate", None, "« x » n'est pas un nombre"),
               ("saveloan", dict(loan, steps=[{}, {"from": "2030-01-01", "payment": ""}]), "steps.payment", 1, "à renseigner")]
        for t, d, field, item, why in bad:
            with self.subTest(t=t, d=d), self.assertRaises(self.c.FieldError) as e:
                self.op(t, **d)
            self.assertEqual((e.exception.field, e.exception.item), (field, item))
            self.assertIn(why, e.exception.short)

    def test_account_name_is_unique(self):
        new = lambda name: self.op("addaccount", name=name, kind="PEA", avail="Disponible", opened="2020-01-01")
        names = lambda: [tuple(r) for r in self.conn.execute("SELECT id,name FROM accounts ORDER BY rowid")]
        new(" PEA ")
        new("Livret")
        for name, why in (("pea", "« PEA » existe déjà"), ("", "à renseigner"), ("  ", "à renseigner")):
            for act in (lambda: new(name), lambda: self.op("editaccount", account="livret", name=name)):
                with self.subTest(name=name), self.assertRaises(self.c.FieldError) as e:
                    act()
                self.assertEqual(e.exception.field, "name")
                self.assertIn(why, e.exception.short)
        self.assertEqual(names(), [("pea", "PEA"), ("livret", "Livret")])
        self.op("editaccount", account="pea", name="Pea")  # changer la casse de son propre nom
        self.op("editaccount", account="pea", name="Bourse")
        new("PEA")  # l'identifiant « pea » reste celui du compte renommé
        self.assertEqual(names(), [("pea", "Bourse"), ("livret", "Livret"), ("pea_2", "PEA")])

    def test_new_asset_never_replaces_another(self):
        new = lambda name, isin="": self.op("addasset", name=name, isin=isin, cls="Actions", source="manual")
        rows = lambda: [tuple(r) for r in self.conn.execute("SELECT id,name,isin,fee FROM assets ORDER BY rowid")]
        start = rows()
        new(" ETF Un ", "ie00b4l5 y983")
        new("Fonds A")
        self.op("editasset", asset="IE00B4L5Y983", fee="0,2")
        self.op("setprice", asset="IE00B4L5Y983", price=10, date="2026-01-02")
        for name, isin, field, why in (("Autre", "IE00B4L5Y983", "isin", "déjà celui de « ETF Un »"), ("Autre", "ie00b4l5y983", "isin", "déjà celui"),
                                       ("fonds a", "", "name", "« Fonds A » existe déjà"), ("ETF UN", "FR0000000000", "name", "existe déjà"), (" ", "", "name", "à renseigner")):
            with self.subTest(name=name, isin=isin), self.assertRaises(self.c.FieldError) as e:
                new(name, isin)
            self.assertEqual(e.exception.field, field)
            self.assertIn(why, e.exception.short)
        new("Fonds-A")  # nom différent, même identifiant de base
        self.assertEqual(rows()[len(start):], [("IE00B4L5Y983", "ETF Un", "IE00B4L5Y983", 0.2), ("fonds_a", "Fonds A", "", None), ("fonds_a_2", "Fonds-A", "", None)])
        self.assertEqual(self.conn.execute("SELECT price FROM prices WHERE asset='IE00B4L5Y983'").fetchone()[0], 10)

    def test_unreadable_terms_are_refused(self):
        self.op("addasset", name="Structuré", cls="Produits structurés", source="manual")
        ok = dict(nominal="1 000", underlying="", autocall="-0,5", coupon_month="0,8334", obs_every="", start="2026-01-01")
        self.op("editasset", asset="structuré", terms=ok)
        read = lambda: self.conn.execute("SELECT terms FROM assets WHERE id='structuré'").fetchone()[0]
        before = read()
        self.assertEqual([json.loads(before)[k] for k in ("nominal", "autocall", "obs_every")], [1000, -0.5, 1])
        for k, v, why in (("autocall", "8O", "« 8O » n'est pas un nombre"), ("protection", "x", "« x »"), ("coupon_month", "-1", "négative"),
                          ("nominal", "0", "supérieure à zéro"), ("obs_every", "1,5", "entier"), ("fixed_coupons", "2,5", "entier"),
                          ("first_obs", "2026-13-01", "n'est pas une date"), ("underlying", "é ?", "inconnu")):
            with self.subTest(k=k), self.assertRaises(self.c.FieldError) as e:
                self.op("editasset", asset="structuré", terms=dict(ok, **{k: v}))
            self.assertEqual(e.exception.field, k)
            self.assertIn(why, e.exception.short)
        self.assertEqual(read(), before)

    def test_old_invalid_setting_does_not_block(self):
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES('settings:projection','{\"years\": \"abc\"}')")
        self.conn.commit()
        self.set("projection", inflation="3")
        self.assertEqual(self.c.settings(self.conn)["projection"]["inflation"], "3")

    def test_calendar_text_follows_rates(self):
        self.op("addaccount", name="AV", kind="AV", avail="Disponible", opened="2020-01-01")
        raw = lambda: self.c.build(self.conn)["milestones"][0]["detail"]
        text = lambda: re.sub(r"\s", " ", raw().replace("\u2060", ""))
        self.assertEqual(raw().count("\u2060\u00a0€"), 2)  # montants publics : jamais masqués
        self.assertIn("4 600 € (9 200 € pour un couple), puis d'un impôt de 7,5 % au lieu de 12,8 %", text())
        self.set("tax", av_abatt="5 000", av_ir_8y=8)
        self.assertIn("5 000 € (10 000 € pour un couple), puis d'un impôt de 8 % au lieu de 12,8 %", text())

    def test_untouched_rates_follow_updates(self):
        self.set("tax", tmi=41, ps="18,6", ps_av="17,5")
        self.assertEqual(self.stored("tax"), {"tmi": 41, "ps_av": "17,5"})
        self.c.DEFAULTS["tax"]["ps"] = 20.0  # barème d'une version suivante
        t = self.c.settings(self.conn)["tax"]
        self.assertEqual((t["ps"], t["ps_av"], t["tmi"]), (20.0, "17,5", 41))


class Revenus(unittest.TestCase):
    def setUp(self):
        self.c = load_cairn()
        self.d = tempfile.mkdtemp()
        self.c.DB = os.path.join(self.d, "p.db")
        self.c.today = lambda: "2026-06-15"
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)
        self.op("addaccount", name="SCPI", kind="SCPI", avail="Peu liquide", opened="2024-06-15")
        self.op("addasset", name="Parts", cls="Immobilier", source="manual")
        self.op("setprice", asset="parts", price=10)
        self.op("deposit", account="scpi", amount=1000, date="2024-06-15", mode="asset:parts")

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def acc(self):
        return self.c.build(self.conn)["accounts"][0]

    def test_paid_out_counts_as_gain_not_as_value(self):
        self.op("income", account="scpi", amount="50", date="2025-06-15", kind="scpi", dest="out", asset="parts")
        self.op("income", account="scpi", amount=50, date="2026-06-15", kind="scpi", dest="out")
        o, a = self.c.build(self.conn), self.acc()
        self.assertEqual((a["value"], a["cash"], a["invested"], a["gain"], a["paid_out"]), (1000, 0, 1000, 100, 100))
        self.assertAlmostEqual(a["irr"], 0.05, places=4)  # 1 000 € qui versent 5 % par an et gardent leur valeur
        self.assertAlmostEqual(o["irr"], 0.05, places=4)
        self.assertEqual((o["tracked_gain"], o["tracked_gain_pct"]), (100, 0.1))
        self.assertEqual(sum(r["gain"] or 0 for r in o["tax"]["rows"]), 0)  # la plus-value imposable à la revente n'en dépend pas

    def test_kept_or_already_counted(self):
        self.op("income", account="scpi", amount=30, dest="cash", kind="interest")
        self.assertEqual((self.acc()["value"], self.acc()["gain"]), (1030, 30))
        self.op("income", account="scpi", amount=30, dest="in", kind="interest")
        self.assertEqual((self.acc()["value"], self.acc()["gain"], self.acc()["paid_out"]), (1030, 30, 0))
        self.op("deleteincome", id=1)
        self.assertEqual((self.acc()["value"], len(self.acc()["incomes"])), (1030, 1))  # historique seulement

    def test_summary(self):
        for d, e, k in (("2025-01-10", 10, "scpi"), ("2025-06-15", 20, "scpi"), ("2025-06-16", 30, "scpi"), ("2026-02-01", 40, "other")):
            self.op("income", account="scpi", amount=e, date=d, kind=k, dest="out")
        i = self.c.build(self.conn)["income"]
        self.assertEqual((i["last12"], i["total"], i["paid_out"]), (70, 100, 100))  # du 16 juin 2025 au 15 juin 2026
        self.assertEqual([(y["year"], y["total"], y["kinds"]) for y in i["years"]], [(2026, 40, {"other": 40}), (2025, 60, {"scpi": 60})])
        self.assertAlmostEqual(i["accounts"][0]["rate"], 0.07)
        self.op("addaccount", name="Neuf", kind="CTO", avail="Disponible", opened="2026-05-01")
        self.op("income", account="neuf", amount=5, dest="cash")
        self.assertIsNone(self.c.build(self.conn)["income"]["accounts"][1]["rate"])  # moins d'un an de recul

    def test_index_pays_the_same_income(self):
        self.op("income", account="scpi", amount=100, date="2025-06-13", kind="scpi", dest="out")
        self.conn.executemany("INSERT INTO benchmark VALUES(?,?)", [("2024-06-14", 50), ("2025-06-13", 50), ("2026-06-12", 50)])
        self.conn.execute("INSERT INTO snapshots VALUES('2025-06-20',1000,1000,1000)")
        x = self.c.build(self.conn)["compare"]
        self.assertEqual((x["total"]["invested"], x["total"]["value"], x["total"]["index_value"], x["total"]["diff"]), (1000, 1000, 900, 100))
        self.assertTrue(all(p[1:] == [1000, 900] for p in x["curve"]) and x["curve"])
        self.assertAlmostEqual(x["total"]["index_irr"], 0, places=6)

    def test_refused(self):
        ok = dict(account="scpi", amount=5, dest="out", kind="scpi")
        for bad in (dict(amount=""), dict(amount=-5), dict(amount="abc"), dict(date="2026-06-16"), dict(kind="x"), dict(dest="x"),
                    dict(asset="absent"), dict(account="absent")):
            with self.assertRaises(ValueError, msg=bad):
                self.op("income", **dict(ok, **bad))
        self.assertEqual(self.acc()["incomes"], [])

    def test_export_and_seed(self):
        self.op("income", account="scpi", amount=50, dest="out", kind="scpi")
        self.assertEqual(len(self.c.export_data(self.conn)["incomes"]), 1)
        self.c._load_seed(self.conn, {"accounts": [], "assets": [], "incomes": [
            {"account": "scpi", "date": "2025-01-01", "amount": 7, "kind": "interest"},
            {"account": "scpi", "date": "2025-01-01", "amount": 8, "kind": "scpi", "dest": "out"}]})
        self.assertEqual((self.acc()["cash"], self.acc()["paid_out"], len(self.acc()["incomes"])), (0, 58, 3))


class ImmobilierCredits(unittest.TestCase):
    def setUp(self):
        self.c = load_cairn()
        self.d = tempfile.mkdtemp()
        self.c.DB = os.path.join(self.d, "p.db")
        self.c.today = lambda: "2026-06-15"
        self.conn = self.c.connect()
        self.addCleanup(self.conn.close)

    def op(self, type, **k):
        return self.c.do_op(self.conn, dict(k, type=type))

    def w(self):
        return self.c.build(self.conn)["wealth"]

    def loan(self, **k):
        return dict(dict(kind="amort", rate=0.0, payment=None, amount=None, first=None, end="2030-01-05"), **k)

    def test_balance_matches_amortization_table(self):
        """Tableau d'amortissement recalculé mois par mois : 200 000 € à 3 % sur 20 ans, première mensualité le 05/02/2020."""
        import datetime as dt
        i, n = 0.03 / 12, 240
        pay = 200000 * i / (1 - (1 + i) ** -n)
        l, left, y, m = self.loan(rate=3, payment=pay, end="2040-01-05"), 200000.0, 2020, 2
        self.assertAlmostEqual(self.c.loan_balance(l, dt.date(2020, 2, 4)), left, places=4)
        for _ in range(n):
            left = left * (1 + i) - pay
            self.assertAlmostEqual(self.c.loan_balance(l, dt.date(y, m, 5)), left, places=3)
            self.assertAlmostEqual(self.c.loan_balance(l, dt.date(y, m, 28)), left, places=3)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        self.assertEqual(self.c.loan_balance(l, dt.date(2041, 1, 1)), 0)

    def test_steps_match_amortization_table(self):
        """Trois paliers : le capital emprunté est celui que les mensualités remboursent exactement."""
        import datetime as dt
        steps = [{"from": "2028-01-01", "payment": 1100}, {"from": "2033-01-05", "payment": 700}]
        l, i = self.loan(rate=2.4, payment=800, end="2036-12-05", steps=steps), 0.002
        pays = [800] * 24 + [1100] * 60 + [700] * 48  # de janvier 2026 à décembre 2036
        left = sum(p / (1 + i) ** (k + 1) for k, p in enumerate(pays))
        self.assertAlmostEqual(self.c.loan_balance(l, dt.date(2026, 1, 4)), left, places=6)
        for k, p in enumerate(pays):
            left = left * (1 + i) - p
            self.assertAlmostEqual(self.c.loan_balance(l, dt.date(2026 + k // 12, k % 12 + 1, 5)), left, places=5)
        self.assertAlmostEqual(left, 0, places=5)

    def test_steps_saved_and_announced(self):
        p = dict(name="P", rate=0, payment=100, insurance=10, end="2027-06-05", share=50)
        self.op("saveloan", steps=[{"from": "2027-01-01", "payment": "300"}, {"from": "2026-09-01", "payment": 200}, {"from": "", "payment": ""}], **p)
        l = self.w()["loans"][0]
        self.assertEqual([x["payment"] for x in l["steps"]], [200, 300])
        self.assertEqual((l["balance"], l["monthly"], l["interest_left"]), ((2 * 100 + 4 * 200 + 6 * 300) / 2, 55, 0))
        self.assertEqual([(x["date"], x["before"], x["after"]) for x in l["changes"]], [("2026-09-05", 55, 105), ("2027-01-05", 105, 155)])
        self.assertEqual([m["date"] for m in self.c.build(self.conn)["milestones"]], ["2026-09-05", "2027-01-05", "2027-06-05"])
        for bad in ([{"from": "", "payment": 5}], [{"from": "2026-09-01", "payment": ""}], [{"from": "2030-01-01", "payment": 5}],
                    [{"from": "2026-09-01", "payment": 5}, {"from": "2026-09-01", "payment": 6}]):
            with self.assertRaises(ValueError, msg=bad):
                self.op("saveloan", id=1, steps=bad, **p)
        self.op("saveloan", id=1, steps=[], **p)
        self.assertEqual(self.w()["loans"][0]["balance"], 600)

    def test_zero_rate_deferred_infine_and_month_end(self):
        import datetime as dt
        b = self.c.loan_balance
        self.assertEqual(b(self.loan(payment=100, end="2026-12-05"), dt.date(2026, 6, 15)), 600)
        late = self.loan(payment=100, first="2030-01-05", end="2030-10-05")
        self.assertEqual(b(late, dt.date(2026, 6, 15)), 1000)  # différé : rien n'est encore remboursé
        self.assertEqual(b(late, dt.date(2030, 1, 5)), 900)
        fine = self.loan(kind="infine", amount=50000, rate=2)
        self.assertEqual([b(fine, dt.date(2030, 1, 4)), b(fine, dt.date(2030, 1, 5))], [50000, 0])
        eom = self.loan(payment=100, end="2026-08-31")
        self.assertEqual([b(eom, dt.date(2026, 6, 29)), b(eom, dt.date(2026, 6, 30))], [300, 200])

    def test_deferred_loan_pays_interest_only(self):
        """Avant la première mensualité : intérêts et assurance seulement, puis la mensualité prévue est annoncée."""
        p = dict(payment=100, insurance=10, first="2027-01-05", end="2027-10-05", share=50)
        self.op("saveloan", name="PTZ", rate=0, **p)
        w = self.w()
        self.assertEqual((w["loans"][0]["deferred"], w["loans"][0]["balance"], w["monthly"]), (True, 500, 5))
        self.assertEqual(w["loans"][0]["changes"], [dict(date="2027-01-05", before=5, after=55)])
        self.op("saveloan", id=1, name="Taux", rate=12, steps=[{"from": "2027-03-01", "payment": 200}], **p)
        l = self.w()["loans"][0]
        self.assertAlmostEqual(l["monthly"], (l["balance_full"] * 0.01 + 10) / 2)
        self.assertEqual([(c["date"], c["after"]) for c in l["changes"]], [("2027-01-05", 55), ("2027-03-05", 105)])
        self.op("saveloan", id=1, name="Commencé", rate=0, **dict(p, first="2026-01-05"))
        l = self.w()["loans"][0]
        self.assertEqual((l["deferred"], l["monthly"], l["changes"]), (False, 55, []))

    def test_net_wealth_and_share(self):
        self.op("addaccount", name="L", kind="Livret", avail="Immédiat")
        self.op("deposit", account="l", amount=10000, mode="cash")
        before = self.c.build(self.conn)
        self.assertFalse(before["wealth"]["any"])
        self.assertEqual(before["wealth"]["net"], 10000)
        self.op("saveproperty", name="Maison", usage="principale", value="300 000", share=50)
        self.op("saveloan", name="Prêt", rate=0, payment=1000, insurance=20, end="2027-06-05", share=50, property=1)
        o = self.c.build(self.conn)
        w = o["wealth"]
        self.assertEqual([w["property"], w["debt"], w["net"], w["monthly"]], [150000, 6000, 154000, 510])
        self.assertEqual(w["properties"][0]["net"], 144000)
        for k in ("total", "by_class", "allocation", "benchmarks", "projection"):  # les placements ne bougent pas
            self.assertEqual(o[k], before[k], k)
        self.assertAlmostEqual(w["points"][0]["net"], w["net"])
        self.assertAlmostEqual(w["points"][1]["property"], 151500)
        self.assertEqual(w["points"][1]["debt"], 0)
        self.assertEqual([m["event"] for m in o["milestones"]], ["dernière mensualité"])
        self.op("deleteproperty", id=1)
        self.assertEqual([l["property"] for l in self.w()["loans"]], [None])

    def test_sale_tax(self):
        self.op("saveproperty", name="A", usage="principale", value=200000, price=100000, bought="2020-01-01")
        self.op("saveproperty", name="B", usage="locatif", value=200000, price=100000, bought="2024-01-01")
        self.op("saveproperty", name="C", usage="locatif", value=200000, price=100000, bought="1990-01-01")
        self.op("saveproperty", name="D", usage="locatif", value=200000)
        self.assertEqual({p["name"]: p["tax"] and round(p["tax"], 6) for p in self.w()["properties"]}, {"A": 0, "B": 36200, "C": 0, "D": None})

    def test_rejects_bad_input(self):
        p, l = dict(name="M", usage="principale", value=1), dict(name="P", rate=1, payment=1, end="2030-01-01")
        for bad in ({"name": " "}, {"usage": "x"}, {"value": ""}, {"value": "abc"}, {"value": -1}, {"share": 101}, {"bought": "hier"}, {"id": 99}):
            with self.assertRaises(ValueError, msg=bad):
                self.op("saveproperty", **dict(p, **bad))
        for bad in ({"end": ""}, {"payment": ""}, {"rate": -1}, {"first": "2031-01-01"}, {"property": 9}, {"kind": "infine"}, {"id": 99}):
            with self.assertRaises(ValueError, msg=bad):
                self.op("saveloan", **dict(l, **bad))
        self.assertFalse(self.w()["any"])

    def test_export_import_and_seed(self):
        seed = os.path.join(self.d, "s.json")
        with open(seed, "w", encoding="utf-8") as f:
            json.dump({"accounts": [], "assets": [], "properties": [{"name": "Maison", "usage": "principale", "value": 300000}],
                       "loans": [{"name": "Prêt", "rate": 2, "payment": 900, "end": "2040-01-05", "property": "Maison"}]}, f)
        db, db2 = os.path.join(self.d, "a.db"), os.path.join(self.d, "b.db")
        out, out2 = os.path.join(self.d, "a.json"), os.path.join(self.d, "b.json")
        self.assertEqual(run(db, "init", seed).returncode, 0)
        self.assertNotEqual(run(db, "import", seed).returncode, 0)  # base non vide, même sans compte
        run(db, "export", out)
        self.assertEqual(run(db2, "import", out).returncode, 0)
        run(db2, "export", out2)
        with open(out, encoding="utf-8") as f, open(out2, encoding="utf-8") as g:
            a, b = json.load(f), json.load(g)
        self.assertEqual(a["loans"], b["loans"])
        self.assertEqual(a["view"]["wealth"], b["view"]["wealth"])
        self.assertEqual(a["loans"][0]["property"], a["properties"][0]["id"])


class Actualisation(unittest.TestCase):
    def test_job_items_show_what_changed(self):
        c = load_cairn()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        c.DB = os.path.join(d, "j.db")
        conn = c.connect()
        self.addCleanup(conn.close)
        conn.executescript("""
            INSERT INTO accounts(id,name) VALUES('x','X'),('y','Y');
            INSERT INTO assets(id,name,isin,source) VALUES('a','A','FR1','auto'),('b','B','FR2','auto');
            INSERT INTO positions(account,asset,qty) VALUES('x','a',2),('y','a',3),('x','b',4);
            INSERT INTO prices(asset,date,price) VALUES('a','2026-01-02',10),('b','2026-01-02',100);""")
        def fetch(conn, a, state=None, log=None):
            seen.append([i["state"] for i in c.job_status()["items"]])
            if a["id"] == "b":
                raise RuntimeError("FT : introuvable")
            return 11.0, None, "FT", None
        seen = []
        with mock.patch.object(c, "fetch_one", fetch), mock.patch.object(c, "PAUSE", 0), \
                mock.patch.object(c, "find_fee", lambda *a, **k: (None, False)):
            c.update_prices(conn, c._job_log)
        self.assertEqual(seen, [["run", "wait"], ["ok", "run"]])
        a, b = c.job_status()["items"]
        self.assertEqual((a["before"], a["after"]["price"], a["after"]["qty"], a["unit"]), (dict(price=10, date="2026-01-02", qty=5), 11, 5, "€"))
        self.assertEqual((b["state"], b["after"]), ("fail", None))
        c.accept_price(conn, "b", 50.0, split=2.0)  # division validée : les parts doublent, la valeur ne bouge pas
        c.job_resolve("b", "ok", c.quote_of(conn, "b"))
        b = c.job_status()["items"][1]
        self.assertEqual((b["state"], b["after"]["price"] * b["after"]["qty"]), ("ok", b["before"]["price"] * b["before"]["qty"]))

    def test_auto_export(self):
        """Fichier chiffré réécrit après chaque mise à jour ; phrase de passe au trousseau (simulé ici), jamais sur le disque."""
        c = load_cairn()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        c.DB, c.ICLOUD = os.path.join(d, "cairn.db"), os.path.join(d, "icloud")
        os.mkdir(c.ICLOUD)
        ring, pw, logs = {}, "une phrase à garder", []
        conn = c.connect()
        self.addCleanup(conn.close)
        read = lambda p: open(p, encoding="utf-8").read()
        on = lambda **k: c.auto_enable(conn, pw, **k)
        with mock.patch.multiple(c, keychain_get=lambda: ring.get("p"), keychain_set=lambda p: ring.update(p=p), keychain_delete=ring.clear,
                                 SECURITY=sys.executable), mock.patch.object(c.sys, "platform", "darwin"):
            self.assertFalse(c.auto_status()["on"])
            for bad, folder in (("court", None), (pw, "relatif"), (pw, os.path.join(d, "absent", "sous"))):
                with self.assertRaises(ValueError):
                    c.auto_enable(conn, bad, folder)
            os.mkdir(os.path.join(d, "autre"))
            other = os.path.join(d, "autre", "Cairn.json")
            with open(other, "w") as f:
                f.write("{}")
            with self.assertRaises(ValueError):  # un fichier étranger n'est jamais écrasé, même si on confirme
                on(folder=os.path.dirname(other), replace=True)
            self.assertEqual((ring, c.auto_config(), read(other)), ({}, None, "{}"))
            with mock.patch.object(c.os, "replace", side_effect=PermissionError), self.assertRaisesRegex(ValueError, "refuse l'accès"):
                on()
            self.assertEqual((ring, c.auto_config(), os.listdir(os.path.join(c.ICLOUD, "Cairn"))), ({}, None, []))

            self.assertEqual(on(), {})
            path = os.path.join(c.ICLOUD, "Cairn", "Cairn.json")
            self.assertEqual(json.loads(c.decrypt_export(json.loads(read(path)), pw))["format"], c.FORMAT)
            st = c.auto_status()
            self.assertEqual((st["on"], st["folder"], st["cloud"], st["error"]), (True, "iCloud Drive › Cairn", True, None))
            self.assertNotIn(pw, read(c._auto_path()) + read(path))
            self.assertNotIn("icloud", json.dumps(c.export_data(conn)))
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='last_export'").fetchone()[0], c.today())

            log = lambda m, level="info", **k: logs.append((level, m))
            before = read(path)
            with mock.patch.object(c, "update_benchmark", lambda *a: None):
                c.update_all(log)
                self.assertNotEqual(read(path), before)
                self.assertTrue(any(l == "ok" and "iCloud Drive › Cairn" in m for l, m in logs), logs)
                ring.clear()  # échec : la mise à jour aboutit, l'erreur est gardée, le dernier fichier aussi
                before = read(path)
                self.assertIn("prices", c.update_all(log))
            self.assertIn("trousseau", c.auto_status()["error"])
            self.assertEqual((logs[-1][0], read(path)), ("fail", before))

            c.auto_disable()
            self.assertEqual((c.auto_config(), os.path.exists(path)), (None, True))
            self.assertIn("exists", on())  # un export déjà là : confirmation demandée, rien n'est écrit
            self.assertEqual((ring, read(path)), ({}, before))
            self.assertEqual(on(replace=True), {})

    def test_background_job_logs_steps_and_keeps_db_writable(self):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        run(db, "init", EX)
        # cours simulés lents : pendant l'attente du 2e cours (0,8 s), après l'écriture du 1er, une autre connexion doit pouvoir
        # écrire en 0,3 s au plus : assez pour une machine lente, trop peu si la base restait bloquée pendant l'attente
        code = ("import cairn,json,sqlite3,time;"
                "k=cairn.connect();k.execute(\"INSERT INTO assets(id,name,isin,cls,source) VALUES('zz','ZZ','FR0000000000','Actions','auto')\");"
                "k.execute(\"INSERT INTO positions VALUES('pea','zz',1,NULL)\");k.commit();k.close();"
                "assert cairn.start_refresh();second=cairn.start_refresh();"
                "[time.sleep(0.01) for _ in range(1000) if cairn.job_status()['running'] and cairn.job_status()['done']<1];"
                "assert cairn.job_status()['running'];c=sqlite3.connect(cairn.DB,timeout=0.3);"
                "c.execute(\"INSERT OR REPLACE INTO meta VALUES('probe','1')\");c.commit();"
                "[time.sleep(0.05) for _ in range(100) if cairn.job_status()['running']];"
                "j=cairn.job_status();print(json.dumps([second,j['running'],j['done'],j['total'],j['result']['prices']['ok'],"
                "[l['msg'] for l in j['log'] if l['level']=='step'],j['log'][-1]['level']]))")
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_MOCK_DELAY="0.8", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        second, running, done, total, ok, steps, last = json.loads(r.stdout)
        self.assertFalse(second)  # une seule actualisation à la fois
        self.assertFalse(running)
        self.assertEqual((done, total, ok), (2, 2, 2))
        self.assertEqual(steps, ["Versements récurrents", "Cours", "Valeur du jour"])
        self.assertEqual(last, "done")


if __name__ == "__main__":
    unittest.main()


class VersementsRattrapes(unittest.TestCase):
    """Deux semaines sans ouvrir Cairn : le versement échu est investi au cours de son jour, pas au dernier connu."""
    CLOSES = [("2026-06-05", 101.0), ("2026-06-09", 103.0), ("2026-06-10", 104.0), ("2026-06-12", 110.0), ("2026-06-15", 108.0)]

    def setUp(self):
        self.c = c = load_cairn()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        c.DB, c.MOCK = os.path.join(d, "v.db"), False
        self.conn = c.connect()
        self.addCleanup(self.conn.close)
        self.asked, self.day = [], "2026-06-15"
        for p in (mock.patch.object(c, "today", lambda: self.day), mock.patch.object(c, "ft_closes", self.closes)):
            p.start(); self.addCleanup(p.stop)
        self.conn.executescript("""
            INSERT INTO accounts(id,name,kind,cash) VALUES('x','X','PEA',0);
            INSERT INTO assets(id,name,isin,source) VALUES('a','A','FR1','auto');
            INSERT INTO positions VALUES('x','a',10,90);
            INSERT INTO prices VALUES('a','2026-06-01',100,'FT');
            INSERT INTO recurring(account,amount,day,next_due,alloc) VALUES('x',520,10,'2026-06-10','asset:a');""")
        self.conn.commit()
        self.rows = self.CLOSES

    def closes(self, asset, start):
        self.asked.append((asset["id"], start))
        return self.rows

    def pos(self):
        return tuple(self.conn.execute("SELECT qty, avg_cost FROM positions WHERE account='x' AND asset='a'").fetchone())

    def cash(self):
        return self.conn.execute("SELECT cash FROM accounts WHERE id='x'").fetchone()[0]

    def pending(self):
        return self.c.pending_buys(self.conn)

    def test_price_of_the_due_day(self):
        self.c.process_recurring(self.conn)
        self.assertAlmostEqual(self.pos()[0], 15.2)  # provisoire, au cours du 1er juin
        self.assertEqual(self.asked, [])  # aucune requête à l'ouverture
        self.assertEqual(self.c.settle_buys(self.conn), 1)
        q, cost = self.pos()
        self.assertAlmostEqual(q, 15); self.assertAlmostEqual(cost, (900 + 520) / 15)
        self.assertEqual((self.pending(), self.asked), ({}, [("a", "2026-05-31")]))
        self.c.settle_buys(self.conn)  # une seule fois
        self.assertAlmostEqual(self.pos()[0], 15); self.assertEqual(len(self.asked), 1)

    def test_one_log_line_per_account(self):
        self.conn.executescript("""
            INSERT INTO assets(id,name,isin,source) VALUES('b','B','FR2','auto');
            INSERT INTO prices VALUES('b','2026-06-01',100,'FT');
            INSERT INTO recurring(account,amount,day,next_due,alloc) VALUES('x',50,12,'2026-06-12','asset:b');""")
        logs = []
        self.c.process_recurring(self.conn)
        self.assertEqual(self.c.settle_buys(self.conn, lambda m, level="info", **k: logs.append(m)), 2)
        self.assertEqual(logs, ["X : 2 achats refaits au cours du jour du versement (10/06/2026, 12/06/2026)"])

    def test_closed_market_takes_previous_close(self):
        self.conn.execute("UPDATE recurring SET next_due='2026-06-14', day=14")
        self.c.process_recurring(self.conn); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 10 + 520 / 110)

    def test_several_months(self):
        self.day, self.rows = "2026-07-15", self.CLOSES + [("2026-07-10", 130.0), ("2026-07-15", 131.0)]
        self.c.process_recurring(self.conn); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 10 + 5 + 4)

    def test_due_today_waits_for_todays_price(self):
        self.day, self.rows = "2026-06-10", self.CLOSES[:2]
        self.c.process_recurring(self.conn); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 15.2); self.assertIn("x", self.pending())
        self.conn.execute("INSERT INTO prices VALUES('a','2026-06-10',104,'FT')")
        self.asked.clear(); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 15); self.assertEqual((self.asked, self.pending()), ([], {}))

    def test_user_entry_wins(self):
        for change in ("UPDATE positions SET qty=14.9", "UPDATE positions SET qty=30.4, avg_cost=45", "DELETE FROM positions",
                       "INSERT INTO meta VALUES('releve:x:a','2026-06-12')", "UPDATE accounts SET closed='2026-06-15'"):
            with self.subTest(change):
                self.conn.execute("SAVEPOINT s")
                self.c.save_buys(self.conn, {"x": [dict(asset="a", date="2026-06-10", whole=False, money=520, price=100, qty=5.2, tries=0)]})
                self.conn.execute(change)
                self.assertEqual(self.pending(), {})
                self.conn.execute("ROLLBACK TO s")

    def test_without_history_keeps_price_then_gives_up(self):
        self.rows = []
        self.c.process_recurring(self.conn)
        for left in (True, True, False):
            self.c.settle_buys(self.conn)
            self.assertEqual("x" in self.pending(), left)
        self.assertAlmostEqual(self.pos()[0], 15.2)

    def test_absurd_close_is_ignored(self):
        self.rows = [(d, v / 10) for d, v in self.CLOSES]  # division d'actions pendant l'absence
        self.c.process_recurring(self.conn); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 15.2); self.assertEqual(self.pending(), {})

    def test_whole_units_conserve_money(self):
        self.conn.execute("UPDATE assets SET whole_units=1")
        self.day, self.rows = "2026-07-15", self.CLOSES + [("2026-07-10", 130.0), ("2026-07-15", 131.0)]
        self.c.process_recurring(self.conn)
        self.assertEqual((self.pos()[0], self.cash()), (20, 40))
        self.c.settle_buys(self.conn)  # 5 parts à 104 €, puis 4 à 130 €
        self.assertEqual((self.pos()[0], self.cash()), (19, 0))
        self.assertAlmostEqual(self.pos()[1], (900 + 1040) / 19)

    def test_manual_asset_is_left_alone(self):
        self.conn.execute("UPDATE assets SET source='manual'")
        self.c.process_recurring(self.conn); self.c.settle_buys(self.conn)
        self.assertAlmostEqual(self.pos()[0], 15.2); self.assertEqual((self.asked, self.pending()), ([], {}))

    def test_refresh_settles_before_the_snapshot(self):
        def prices(conn, log=None):
            conn.execute("INSERT INTO prices VALUES('a','2026-06-15',108,'FT')"); conn.commit()
            return {"ok": 1}
        with mock.patch.multiple(self.c, update_prices=prices, update_benchmark=lambda *a: None, auto_config=lambda: None):
            self.assertEqual(self.c.update_all()["recurring_added"], 1)
        self.assertAlmostEqual(self.conn.execute("SELECT total FROM snapshots WHERE date='2026-06-15'").fetchone()[0], 15 * 108)


class PeriodesSansPhoto(unittest.TestCase):
    """Entre deux photos éloignées, la courbe suit les cours passés au lieu d'une ligne droite."""
    def setUp(self):
        self.c = c = load_cairn()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        c.DB, c.MOCK = os.path.join(d, "g.db"), False
        self.conn = c.connect()
        self.addCleanup(self.conn.close)
        self.day, self.asked = "2026-06-15", 0
        # 100 €, chute à 80 € le 8 juin, puis 110 €
        self.rows = [("2026-05-20", 100.0), ("2026-06-01", 100.0), ("2026-06-08", 80.0), ("2026-06-10", 100.0), ("2026-06-15", 110.0)]
        def closes(asset, start):
            self.asked += 1
            return self.rows
        for p in (mock.patch.object(c, "today", lambda: self.day), mock.patch.object(c, "ft_closes", closes)):
            p.start(); self.addCleanup(p.stop)
        self.conn.executescript("""
            INSERT INTO accounts(id,name,kind,avail,cash) VALUES('x','X','PEA','lt',0),('l','L','Livret','now',1200);
            UPDATE accounts SET track_perf=0 WHERE id='l';
            INSERT INTO assets(id,name,isin,cls,source) VALUES('a','A','FR1','Actions','auto');
            INSERT INTO positions VALUES('x','a',10,90);
            INSERT INTO prices VALUES('a','2026-06-01',100,'FT'),('a','2026-06-15',110,'FT');
            INSERT INTO flows(account,date,amount) VALUES('x','2026-01-05',900);
            INSERT INTO snapshots VALUES('2026-06-01',2000,1000,900);
            INSERT INTO account_history VALUES('2026-06-01','x',1000,0,NULL);""")
        self.conn.commit()
        c.snapshot(self.conn)

    def est(self):
        return {r[0]: r[1] for r in self.conn.execute("SELECT date, value FROM account_history WHERE est=1 AND account='x' ORDER BY date")}

    def photos(self):
        return [tuple(r) for r in self.conn.execute("SELECT * FROM snapshots ORDER BY date")]

    def test_follows_prices_and_keeps_photos(self):
        before = self.photos()
        self.assertEqual(self.c.bridge_gaps(self.conn), 1)
        e = self.est()
        self.assertEqual((len(e), e["2026-06-08"], e["2026-06-10"]), (9, 800, 1000))  # jours ouvrés seulement
        self.assertEqual(self.photos(), before)
        o = self.c.build(self.conn)
        h = {p["date"]: p for p in o["history"]}
        self.assertEqual((h["2026-06-01"]["est"], h["2026-06-08"]["est"], h["2026-06-15"]["est"]), (0, 1, 0))
        # le livret passe de 1 000 à 1 200 € en ligne droite
        self.assertAlmostEqual(h["2026-06-08"]["total"], 800 + 1100)
        self.assertEqual((h["2026-06-08"]["tracked_value"], h["2026-06-08"]["tracked_invested"]), (800, 900))
        self.assertEqual([p["est"] for p in o["evolution"]["points"]], [False] + [True] * 9 + [False])
        self.assertIsNone(o["evolution"]["info"])

    def test_deposit_is_a_step_on_its_day(self):
        self.conn.execute("INSERT INTO flows(account,date,amount) VALUES('x','2026-06-10',500)")
        self.conn.execute("UPDATE positions SET qty=15"); self.conn.commit()
        self.c.snapshot(self.conn); self.c.bridge_gaps(self.conn)
        e = self.est()
        self.assertAlmostEqual(e["2026-06-08"], 800); self.assertAlmostEqual(e["2026-06-10"], 1500)
        h = {p["date"]: p["tracked_invested"] for p in self.c.build(self.conn)["history"]}
        self.assertEqual((h["2026-06-09"], h["2026-06-10"]), (900, 1400))

    def test_unexplained_change_is_spread(self):
        r = self.c.bridge_account(500, 1100, "2026-06-01", "2026-06-15", [], [(10, self.rows, [])], 0, ["2026-06-01", "2026-06-08", "2026-06-15"])
        self.assertEqual([round(v) for _, v, _ in r], [500, 550, 1100])  # 800 moins la moitié de l'écart de 500

    def test_closed_gap_is_asked_once(self):
        self.c.bridge_gaps(self.conn); self.c.bridge_gaps(self.conn)
        self.assertEqual(self.asked, 2)  # finit aujourd'hui : la photo peut encore changer
        self.day = "2026-06-16"
        self.c.snapshot(self.conn)
        for _ in range(3):
            self.c.bridge_gaps(self.conn)
        self.assertEqual(self.asked, 3)

    def test_no_history_gives_up(self):
        self.rows = []
        for _ in range(5):
            self.assertEqual(self.c.bridge_gaps(self.conn), 0)
        self.assertEqual((self.asked, self.est()), (3, {}))

    def test_clear_and_rebuild(self):
        self.c.bridge_gaps(self.conn)
        self.c.clear_estimate(self.conn)
        self.assertEqual((self.est(), self.c.bridge_gaps(self.conn)), ({}, 0))  # effacé pour de bon
        self.c.estimate_history(self.conn)
        e = self.est()
        self.assertIn("2026-06-08", e); self.assertLess(min(e), "2026-06-01")

    def test_short_gap_is_ignored(self):
        self.conn.execute("UPDATE snapshots SET date='2026-06-08' WHERE date='2026-06-01'")
        self.assertEqual((self.c.bridge_gaps(self.conn), self.asked), (0, 0))


class ProduitsStructures(unittest.TestCase):
    """Conditions d'un autocall, simulation sur une trajectoire du sous-jacent, source SGX."""
    EL = dict(type="athena", underlying="idx_ezms10dg", initial_level=1000, start="2026-07-03", first_obs="2027-07-05",
              obs_every=1, autocall=100, step_down=0.25, autocall_floor=73.25, coupon_month=0.8334,
              final_date="2036-07-03", final_coupon_barrier=50, protection=50, decrement_points=50)
    # Green-Got Harmonie Octobre 2026 : coupons garantis la 1re année, puis 1,5 % par trimestre si l'Euribor 12 mois
    # est à 2,95 % ou moins ; remboursé dès que les coupons atteignent 9 % ; capital rendu à l'échéance.
    HA = dict(type="phoenix", underlying="idx_euribor12m", level_mode="absolute", start="2026-10-30", first_obs="2028-01-17",
              obs_every=3, autocall="", coupon_month=0.5, coupon_barrier=2.95, coupon_condition="below", memory=False,
              fixed_coupons=4, target=9, final_date="2038-10-18")

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, ROOT)
        import cairn
        cls.c = cairn

    def setUp(self):
        self._today = os.environ.get("CAIRN_TODAY")
        os.environ["CAIRN_TODAY"] = "2026-12-20"

    def tearDown(self):
        if self._today is None:
            os.environ.pop("CAIRN_TODAY", None)
        else:
            os.environ["CAIRN_TODAY"] = self._today

    def outcome(self, growth, **kw):
        t = self.c.parse_terms(dict(self.EL, **kw))
        path = self.c.level_path(766.476, "2026-12-16", growth, t, "2036-07-17")
        return self.c.structured_outcome(t, "2036-07-17", path, "2026-12-20")

    def test_observations_step_down_to_floor(self):
        obs = self.c.observations(self.c.parse_terms(self.EL), "2036-07-17")
        self.assertEqual((obs[0][0].isoformat(), obs[0][1], obs[0][2]), ("2027-07-05", 100, 12))
        self.assertEqual((obs[1][0].isoformat(), obs[1][1]), ("2027-08-05", 99.75))
        self.assertEqual(obs[107][1], 73.25)  # plancher atteint à la dernière observation, en juin 2036
        self.assertEqual((len(obs), obs[-1][0].isoformat()), (108, "2036-06-05"))  # avant l'évaluation finale du 03/07/2036

    def test_athena_outcomes_depend_on_growth_and_decrement(self):
        o = self.outcome(0.07)  # le décrément de 50 points mange l'essentiel de la hausse : rappel tardif
        self.assertEqual((o["kind"], o["date"]), ("rappel", "2034-09-05"))
        self.assertAlmostEqual(o["pct"], 100 + 0.8334 * 98, places=4)
        o = self.outcome(0.04)  # jamais rappelé, mais au-dessus de 50 % à l'échéance : capital et tous les gains
        self.assertEqual((o["kind"], o["date"], round(o["pct"], 3)), ("échéance", "2036-07-17", 200.008))
        o = self.outcome(0.0)  # sous 50 % : perte égale à la baisse
        self.assertEqual(o["kind"], "perte")
        self.assertAlmostEqual(o["pct"], o["ratio"])
        self.assertLess(o["pct"], 50)

    def test_phoenix_coupons_with_and_without_memory(self):
        t = dict(type="phoenix", initial_level=100, start="2027-01-01", first_obs="2028-01-01", obs_every=12, autocall=100,
                 coupon_month=0.5, coupon_barrier=70, protection=60)
        levels = {2028: 80, 2029: 60, 2030: 105}  # coupon, rien, puis rappel
        path = lambda d: levels.get(d.year, 50)
        for memory, second in ((True, 12.0), (False, 6.0)):
            o = self.c.structured_outcome(self.c.parse_terms(dict(t, memory=memory)), "2035-01-01", path, "2027-06-01")
            self.assertEqual(o["kind"], "rappel")
            self.assertEqual([(d.isoformat(), round(p, 6)) for d, p in o["payments"]],
                             [("2028-01-01", 6.0), ("2030-01-01", second), ("2030-01-01", 100.0)])

    def _db(self):
        d, old = tempfile.mkdtemp(), self.c.DB
        self.c.DB = os.path.join(d, "s.db")
        c = self.c.connect()
        self.addCleanup(c.close)
        self.addCleanup(setattr, self.c, "DB", old)
        c.execute("INSERT INTO accounts(id,name,kind,avail,opened) VALUES('av','AV','AV','Disponible','2020-01-01')")
        c.execute("INSERT INTO assets(id,name,isin,cls,source,maturity) VALUES('el','European Leaders','FR0014018OO8',"
                  "'Produits structurés','manual','2036-07-17')")
        c.execute("INSERT INTO positions VALUES('av','el',5,1000)")
        c.execute("INSERT INTO prices VALUES('el','2026-12-01',880,'relevé')")
        c.commit()
        return c

    def test_terms_create_sgx_underlying_and_feed_projection(self):
        c = self._db()
        self.c.do_op(c, {"type": "editasset", "asset": "el", "terms": dict(self.EL, underlying="EZMS10DG")})
        u = c.execute("SELECT * FROM assets WHERE id='idx_ezms10dg'").fetchone()
        self.assertEqual((u["cls"], u["source"], u["ticker"]), ("Indice", "auto", "sgx:EZMS10DG"))
        self.assertEqual(self.c.underlyings_in_use(c), {"idx_ezms10dg"})
        st = self.c.build(c)["accounts"][0]["positions"][0]["struct"]
        self.assertIn("niveau du sous-jacent (actualise les cours)", st["missing"])
        c.execute("INSERT INTO prices VALUES('idx_ezms10dg','2026-12-16',766.476,'sgx')"); c.commit()
        o = self.c.build(c)
        st = o["accounts"][0]["positions"][0]["struct"]
        self.assertEqual((st["missing"], st["next_obs"], st["next_barrier"], st["next_likely"]), ([], "2027-07-05", 100, False))
        self.assertAlmostEqual(st["ratio"], 76.6476)
        self.assertEqual({m["start"] for m in o["milestones"] if "European" in m["title"]}, {st["terms"]["start"]})
        kinds = [(m["kind"], m["date"]) for m in o["milestones"] if "European" in m["title"]]
        self.assertEqual(kinds, [("observation", "2027-07-05"), ("echeance", "2036-07-17")])
        m = o["projection"]["maturities"][0]  # rendement Actions par défaut : 5 % ± 2
        self.assertEqual((m["struct"]["high"]["kind"], m["struct"]["flat"]["kind"]), ("rappel", "perte"))
        self.assertEqual((m["month"], round(m["value"], 2)), ("2036-07", round(5 * 1000 * 2.00008, 2)))

    def test_incomplete_terms_keep_generic_maturity(self):
        c = self._db()
        self.c.do_op(c, {"type": "editasset", "asset": "el", "terms": {"type": "athena", "coupon_month": "0,8334"}})
        o = self.c.build(c)
        self.assertIn("niveau initial", o["accounts"][0]["positions"][0]["struct"]["missing"])
        self.assertNotIn("struct", o["projection"]["maturities"][0])
        self.assertIn("Conditions du produit incomplètes", [m for m in o["milestones"] if m["kind"] == "echeance"][0]["detail"])

    def test_sgx_source(self):
        orig = self.c.http_get
        page = json.dumps({"data": [{"lp": 766.476, "pid": "EZMS10DG", "trading_time": "20261216_160000",
                                     "n": "iEdge Eurozone Multi Secteur 10 CW Decrement 50 Points GTR Index"}]})
        self.c.http_get = lambda url, timeout=15: page if "/pid/EZMS10DG/" in url else (_ for _ in ()).throw(RuntimeError(url))
        try:
            c = self._db()
            self.c.do_op(c, {"type": "editasset", "asset": "el", "terms": dict(self.EL, underlying="EZMS10DG")})
            a = c.execute("SELECT * FROM assets WHERE id='idx_ezms10dg'").fetchone()
            price, tk, src, date = self.c.fetch_one(c, a)
            self.assertEqual((price, tk, date), (766.476, None, "2026-12-17"))  # l'API date la clôture de la veille
            self.assertTrue(src.startswith("sgx:EZMS10DG · iEdge"))
            res = self.c.update_prices(c)  # l'indice n'est pas détenu, mais il est actualisé comme sous-jacent
            self.assertEqual(res["ok"], 1)
            self.assertEqual(self.c.latest_price(c, "idx_ezms10dg")[:2], (766.476, "2026-12-17"))
        finally:
            self.c.http_get = orig

    def test_rate_target_product(self):
        t = self.c.parse_terms(self.HA)
        self.assertIsNone(t["autocall"])
        run = lambda rate: self.c.structured_outcome(t, "2038-10-29", lambda d: rate, "2026-12-20")
        o = run(3.31)  # Euribor au-dessus de 2,95 % : seulement les 4 coupons garantis, capital à l'échéance
        self.assertEqual((o["kind"], o["date"], o["pct"]), ("échéance", "2038-10-29", 100.0))
        self.assertEqual([(d.isoformat(), p) for d, p in o["payments"][:-1]],
                         [("2027-01-30", 1.5), ("2027-04-30", 1.5), ("2027-07-30", 1.5), ("2027-10-30", 1.5)])
        o = run(2.5)  # coupons de janvier et avril 2028 : 9 % atteints, remboursement anticipé
        self.assertEqual((o["kind"], o["date"]), ("objectif", "2028-04-17"))
        self.assertEqual([p for d, p in o["payments"]], [1.5] * 6 + [100.0])
        o = self.c.structured_outcome(t, "2038-10-29", lambda d: 2.5 if d.year == 2038 else 3.5, "2026-12-20")
        self.assertEqual([p for d, p in o["payments"]][-3:], [1.5, 1.5, 100.0])  # juillet 2038, puis évaluation finale

    def test_euribor_from_ecb(self):
        orig = self.c.http_get
        csv = ("KEY,FREQ,TIME_PERIOD,OBS_VALUE,TITLE\n"
               "FM.M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA,M,2026-10,3.2385909,Euribor 1-year\n"
               "FM.M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA,M,2026-11,3.3139048,Euribor 1-year\n")
        self.c.http_get = lambda url, timeout=15: csv if "FM/M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA" in url else (_ for _ in ()).throw(RuntimeError(url))
        try:
            c = self._db()
            c.execute("UPDATE assets SET maturity='2038-10-29' WHERE id='el'")
            self.c.do_op(c, {"type": "editasset", "asset": "el", "terms": dict(self.HA, underlying="EURIBOR12M", level_mode="relative")})
            u = c.execute("SELECT * FROM assets WHERE id='idx_euribor12m'").fetchone()
            self.assertEqual((u["cls"], u["ticker"]), ("Taux", "ecb:FM/M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA"))
            self.assertEqual(self.c.update_prices(c)["ok"], 1)
            self.assertEqual(self.c.latest_price(c, "idx_euribor12m")[:2], (3.3139048, "2026-11-30"))  # moyenne de novembre
            o = self.c.build(c)
            st = o["accounts"][0]["positions"][0]["struct"]
            self.assertEqual((st["relative"], st["next_fixed"], st["next_obs"], st["next_coupon"]), (False, "2027-01-30", "2028-01-17", False))
            m = o["projection"]["maturities"][0]
            self.assertEqual((m["struct"]["mid"]["kind"], m["struct"]["high"]["kind"]), ("échéance", "objectif"))  # taux - 1 point
            self.assertEqual(round(m["struct"]["mid"]["coupons"]), 300)  # 5 titres × 1 000 € × 6 %
            titles = [x["title"] for x in o["milestones"] if x["kind"] != "fiscal"]
            self.assertEqual(titles, ["Coupon : European Leaders", "Observation : European Leaders", "Échéance : European Leaders"])
        finally:
            self.c.http_get = orig


class LigneDeCommande(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.db = os.path.join(self.d, "p.db")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_startup_info(self):
        c = load_cairn()
        c.DB = self.db
        conn = c.connect()
        self.addCleanup(conn.close)
        def info(day, last_flow=10**9):
            with mock.patch.dict(os.environ, {"CAIRN_TODAY": day}):
                return c.startup_info(conn, last_flow)
        self.assertEqual(info("2026-04-20").split("\n"), ["%-12s%s (aucun compte ouvert)" % ("Base", self.db)])
        conn.executescript("""
            INSERT INTO accounts(id,name) VALUES('pea','PEA'),('per','PER');
            INSERT INTO accounts(id,name,closed) VALUES('old','Ancien','2025-01-01');
            INSERT INTO assets(id,name,source) VALUES('a','A','auto'),('b','B','auto'),('m','M','manual');
            INSERT INTO positions(account,asset,qty) VALUES('pea','a',1),('pea','b',1),('pea','m',1);
            INSERT INTO prices(asset,date,price) VALUES('a','2026-04-01',1),('a','2026-04-17',1),('b','2026-04-17',1),('m','2025-01-01',1);
            INSERT INTO flows(account,date,amount) VALUES('pea','2026-01-05',777);
            INSERT INTO flows(account,date,amount) VALUES('pea','2026-03-05',777),('per','2026-03-05',777),('pea','2026-04-05',777);
            INSERT INTO snapshots(date,total) VALUES('2026-04-01',1);""")
        out = info("2026-04-20", 1)
        self.assertIn("(2 comptes)", out)
        self.assertIn("Cours       du 17/04/2026\n", out)
        self.assertIn("Versements  3 programmés ajoutés : PEA (2), PER", out)
        self.assertNotIn("777", out)  # jamais de montant
        self.assertNotIn("Export", out)
        conn.execute("DELETE FROM prices WHERE asset='b'")
        conn.execute("INSERT INTO prices(asset,date,price) VALUES('b','2026-04-02',1)")
        out = info("2026-05-20")
        self.assertIn("du 02/04/2026 au 17/04/2026 selon l'actif", out)
        self.assertNotIn("Versements", out)
        self.assertIn("Export      aucun noté", out)
        conn.execute("INSERT INTO meta VALUES('last_export','2026-04-20')")
        self.assertNotIn("Export", info("2026-05-25"))
        self.assertIn("Export      dernier le 20/04/2026", info("2026-08-01"))

    def test_logo(self):
        class Out(io.StringIO):
            encoding, tty = "utf-8", True
            isatty = lambda self: self.tty
        def logo(env=(), **attrs):
            out = Out()
            for k, v in attrs.items():
                setattr(out, k, v)
            with mock.patch.dict(os.environ, dict({"TERM": "xterm", "COLUMNS": "80", "WT_SESSION": "1"}, **dict(env))):
                if "NO_COLOR" not in dict(env):
                    os.environ.pop("NO_COLOR", None)
                return load_cairn().logo(out)
        self.assertIn("\033[38;5;172m", logo())
        plain = logo({"NO_COLOR": "1"})
        self.assertNotIn("\033", plain)
        self.assertIn("Cairn", plain)
        self.assertLessEqual(max(map(len, plain.split("\n"))), 60)
        self.assertEqual([logo(tty=False), logo(encoding="ascii"), logo({"TERM": "dumb"}), logo({"COLUMNS": "40"})], [""] * 4)

    def test_help(self):
        general = run(self.db, "--help")
        self.assertEqual(general.returncode, 0)
        for cmd in ("init", "import", "serve", "status", "update", "export"):
            self.assertIn("\n    %s " % cmd, general.stdout)
            r = run(self.db, "help", cmd)
            self.assertEqual((r.returncode, r.stdout), (0, run(self.db, cmd, "--help").stdout))
            self.assertTrue(r.stdout.startswith("usage : ./cairn %s" % cmd), r.stdout)
        self.assertEqual(run(self.db).stdout, general.stdout)
        self.assertEqual(run(self.db, "help").stdout, general.stdout)
        self.assertFalse(os.path.exists(self.db))

    def test_errors_in_french(self):
        for args, msg in ((("serv",), "tu voulais dire « serve » ?"), (("help", "exprot"), "tu voulais dire « export » ?"),
                          (("import",), "argument manquant : fichier"), (("update", "--zut"), "argument inconnu : --zut"),
                          (("serve", "--port", "abc"), "--port : nombre entier attendu, reçu 'abc'"),
                          (("serve", "--port"), "--port : valeur manquante")):
            r = run(self.db, *args)
            self.assertEqual(r.returncode, 2)
            self.assertIn(msg, r.stderr)

    def test_unreadable_file(self):
        bad = os.path.join(self.d, "bad.json")
        for content, msg in ((None, "Lecture impossible"), ("{", "JSON valide"), ("[]", "Fichier non reconnu")):
            if content:
                with open(bad, "w") as f:
                    f.write(content)
            r = run(self.db, "import", bad)
            self.assertEqual(r.returncode, 1)
            self.assertIn(msg, r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_db_option(self):
        """--db l'emporte sur CAIRN_DB, avant ou après la commande."""
        other = os.path.join(self.d, "autre.db")
        self.assertEqual(run(self.db, "--db", other, "init", EX).returncode, 0)
        self.assertTrue(os.path.exists(other))
        self.assertEqual(run(self.db, "status", "--db", other).returncode, 0)
        self.assertFalse(os.path.exists(self.db))

    def test_missing_db(self):
        for cmd in ("status", "update", "export"):
            r = run(self.db, cmd)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Base introuvable", r.stderr)
        self.assertFalse(os.path.exists(self.db))

    def test_init_existing(self):
        run(self.db, "init", EX)
        self.assertIn("existe déjà", run(self.db, "init").stdout)

    def test_status_changes_nothing(self):
        run(self.db, "init", EX)
        a, b = os.path.join(self.d, "a.json"), os.path.join(self.d, "b.json")
        run(self.db, "export", a)
        r = run(self.db, "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Total des placements", r.stdout)
        run(self.db, "export", b)
        with open(a) as fa, open(b) as fb:
            self.assertEqual(json.load(fa), json.load(fb))

    def test_export_warns_when_plain(self):
        run(self.db, "init", EX)
        r = run(self.db, "export", os.path.join(self.d, "a.json"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("--encrypt", r.stderr)
        r = run(self.db, "export", "--encrypt", os.path.join(self.d, "b.json"), CAIRN_PASSPHRASE="une phrase de passe")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_update_quiet(self):
        run(self.db, "init", EX)
        r = run(self.db, "update", "--quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Versements ajoutés", r.stdout)

    @unittest.skipIf(os.name == "nt", "lanceur sh")
    def test_launcher_through_symlink(self):
        link = os.path.join(self.d, "cairn")
        os.symlink(os.path.join(ROOT, "cairn"), link)
        r = subprocess.run([link, "--help"], capture_output=True, text=True, cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)


@unittest.skipIf(os.name == "nt", "pseudo-terminal")
class Terminal(unittest.TestCase):
    """Mise en page réservée à un terminal ; ailleurs, le texte reste simple."""
    STONE = "████████████▀"

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.db = os.path.join(self.d, "p.db")

    def tearDown(self):
        shutil.rmtree(self.d)

    def ok(self, *args, **kw):
        code, out = run_tty(self.db, *args, **kw)
        self.assertEqual(code, 0, out)
        return out

    def test_redirected_is_plain(self):
        """Fichier, tube ou cron : ni couleur, ni logo, ni ligne réécrite, et le même texte qu'avant."""
        out = {}
        for name, args in (("init", ("init", EX)), ("again", ("init",)), ("status", ("status",)), ("update", ("update",)),
                           ("export", ("export", os.path.join(self.d, "a.json"))), ("import", ("import", "--replace", EX)), ("help", ("help",))):
            r = run(self.db, *args)
            self.assertEqual(r.returncode, 0, r.stderr)
            out[name] = r.stdout
            for mark in ("\033", "\r", "█", "✓"):
                self.assertNotIn(mark, r.stdout + r.stderr, name)
        self.assertEqual(out["init"], "Import (seed) dans %s : 5 accounts, 5 assets, 6 positions, 4 flows, 2 recurring\n" % self.db)
        self.assertEqual(out["again"], "La base existe déjà, rien n'a changé : %s\n" % self.db)
        self.assertIn("PEA exemple               850,00 €\n", out["status"])
        self.assertIn("\n== Cours\n    1 actif(s) à coter\n", out["update"])
        self.assertIn("\nVersements ajoutés : 10 | cours mis à jour : 1 | échecs : 0\nRien à vérifier.\n", out["update"])
        self.assertEqual(out["export"], "Export écrit : %s\n" % os.path.join(self.d, "a.json"))
        self.assertTrue(out["import"].startswith("Copie de sécurité : "))

    def test_init(self):
        out = self.ok("init")
        self.assertIn(self.STONE, out)
        self.assertIn("✓ Base vide créée : " + self.db, on_screen(out))
        self.assertIn("rien n'a changé", self.ok("init"))
        self.db = os.path.join(self.d, "q.db")
        out = self.ok("init", EX)
        self.assertIn(self.STONE, out)
        self.assertIn("5 comptes, 5 actifs, 6 positions, 4 versements, 2 versements programmés", out)

    def test_help(self):
        for args in ((), ("help",), ("--help",)):
            self.assertIn(self.STONE, self.ok(*args))
        self.assertNotIn(self.STONE, self.ok("help", "update"))

    def test_status(self):
        run(self.db, "init", EX)
        out = self.ok("status")
        self.assertIn("\033[38;5;172m", out)
        text = on_screen(out)
        self.assertIn("Patrimoine au 15/06/2026", text)
        self.assertRegex(text, r"PEA exemple +850,00 € +\+6,2 % +█░+ +4 %")
        self.assertRegex(text, r"Total des placements +21\u202f290,00 €")
        self.assertIn("Cours de plus de 7 jours", text)
        self.assertIn("  Dernière valeur enregistrée  15/06/2026", text)
        self.assertIn("\nDernière valeur enregistrée : 15/06/2026\n", run(self.db, "status").stdout)
        plain = self.ok("status", NO_COLOR="1")
        self.assertNotIn("\033", plain)
        self.assertEqual([l.rstrip() for l in plain.split("\n")], [l.rstrip() for l in text.split("\n")])
        self.assertEqual(self.ok("status", TERM="dumb"), run(self.db, "status").stdout)

    def test_status_narrow(self):
        run(self.db, "init", EX)
        for width in (34, 50, 60, 80):
            out = on_screen(self.ok("status", columns=width))
            table = out[out.index("  Compte"):out.index("  Plus-value      ")]
            self.assertLessEqual(max(map(len, table.split("\n"))), width)
            self.assertIn("15\u202f400,00 €", table)

    def test_update(self):
        run(self.db, "init", EX)
        out = self.ok("update")
        self.assertIn("1 sur 1  ETF Monde (exemple)", out)
        text = on_screen(out)
        for gone in ("1 sur 1", "en cours…", "simulé", "2026-0"):
            self.assertNotIn(gone, text)
        self.assertRegex(text, r"ETF Monde \(exemple\)  \d+,\d\d €  ")
        self.assertIn("1 cours actualisé, 10 versements ajoutés, aucun échec", text)
        self.assertIn("✓ Rien à vérifier.", text)
        self.assertEqual(self.ok("update", "-q"), "")

    def test_live_log(self):
        """Une seule ligne de progression, plus courte que le terminal ; échecs et variations dans le tableau."""
        c = load_cairn()
        class Out(io.StringIO):
            encoding = "utf-8"
            isatty = lambda self: True
        out, quote = Out(), lambda p, d="2026-06-15": dict(price=p, date=d, qty=1)
        names = ["Fonds au nom vraiment interminable, part capitalisante", "B", "C", "D"]
        items = [dict(asset=str(i), name=n, state="wait", before=quote(10.0), after=None, unit="€") for i, n in enumerate(names)]
        items[2]["before"], items[3]["unit"] = quote(None), "%"
        with mock.patch.dict(os.environ, {"CAIRN_TODAY": "2026-06-15", "TERM": "xterm", "COLUMNS": "50"}):
            log = c.LiveLog(out)
            log("Cours", "step")
            log("4 actif(s) à coter", done=0, total=4, items=items)
            for i, after in enumerate((quote(9.0, "2026-06-12"), None, quote(5.0), quote(2.5))):
                log(names[i], "asset", current=names[i], item=dict(asset=str(i), state="run"))
                log("FT : essai", "warn")
                log("x", "ok" if after else "fail", done=i + 1, item=dict(asset=str(i), state="ok" if after else "fail", after=after))
            log("Indice : échec", "warn")
            log("Export écrit dans /tmp/2026-01-02", "ok")
            log.clear()
        raw = out.getvalue()
        for l in raw.split("\n"):
            for part in l.split("\r\033[K")[:-1]:
                self.assertLess(len(re.sub(r"\033\[[\d;]*m", "", part)), 50)
        self.assertIn("4 sur 4  D", raw)
        text = on_screen(raw)
        self.assertNotIn("essai", text)
        self.assertRegex(text, r"Fonds au nom.*…  +9,00 €  +-10,0 %")
        self.assertRegex(text, r"\n    B +aucun cours\n")
        self.assertRegex(text, r"\n    C +5,00 € +nouveau\n")
        self.assertRegex(text, r"\n    D +2,50 %\n")
        self.assertIn("! Indice : échec", text)
        self.assertIn("✓ Export écrit dans /tmp/2026-01-02", text)

    def test_import_asks(self):
        """Au clavier, import propose de remplacer la base ; dans un script, il refuse toujours sans attendre."""
        run(self.db, "init", EX)
        backups = lambda: [f for f in os.listdir(self.d) if ".bak-" in f]
        for typed in ("n\n", "\n", "\x04"):
            code, out = run_tty(self.db, "import", EX, typed=typed)
            self.assertEqual(code, 1)
            self.assertIn("Rien n'a changé", out)
        code, out = run_tty(self.db, "import", EX, script=True)
        self.assertEqual(code, 1)
        self.assertIn("Ajoute --replace", out)
        self.assertNotIn("[o/N]", out)
        self.assertEqual(backups(), [])
        self.assertIn("✓ Base chargée", on_screen(self.ok("import", EX, typed="o\n")))
        self.assertEqual(len(backups()), 1)
        self.assertNotIn("[o/N]", self.ok("import", "--replace", EX))

    def test_export(self):
        run(self.db, "init", EX)
        out = on_screen(self.ok("export", os.path.join(self.d, "a.json")))
        self.assertIn("✓ Export écrit : ", out)
        self.assertIn("! Attention : ce fichier est en clair", out)

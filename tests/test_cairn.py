"""Tests sans réseau : python3 -m unittest discover -s tests"""
import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples", "exemple.json")


def run(db, *args, **env):
    e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", **env)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "cairn.py"), *args], capture_output=True, text=True, env=e)
    return r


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
        a = self.c.allocation({"Actions": 400, "Fonds euros": 600, "Livrets": 5000}, {"targets": {"Actions": 60, "Fonds euros": 40}}, 100)
        self.assertEqual(a["base"], 1000)
        row = {r["cls"]: r for r in a["rows"]}
        self.assertAlmostEqual(row["Actions"]["gap"], 200)
        self.assertIsNone(row["Livrets"]["target"])
        self.assertAlmostEqual(row["Actions"]["plan"], 100)
        self.assertIsNone(self.c.allocation({"Actions": 1}, {"targets": {}}, 0))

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

    def test_tax_per_scpi_livret_loss(self):
        t = self._tax(self._acct("PER", 12000, 10000, "2024-01-01"), self._acct("SCPI", 13000, 10000, "2004-01-01"),
                      self._acct("Livret", 5000, 5000, "2010-01-01", track_perf=0), self._acct("CTO", 8000, 10000, "2020-01-01"))
        self.assertAlmostEqual(t["PER"]["tax"], 10000 * 0.30 + 2000 * 0.314)
        ir, ps = self.c.immo_abatt(22)
        self.assertEqual(ir, 1.0)
        self.assertAlmostEqual(t["SCPI"]["tax"], 3000 * 0.172 * (1 - ps))
        self.assertEqual(t["Livret"]["tax"], 0)
        self.assertEqual(t["CTO"]["tax"], 0)  # moins-value : pas d'impôt
        self.assertEqual(self.c.immo_abatt(30), (1.0, 1.0))


class ObjectifsBase(unittest.TestCase):
    def test_settings_saved_exported_and_used(self):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        run(db, "init", EX)
        code = ("import cairn,json;c=cairn.connect();"
                "cairn.do_op(c,{'type':'settings','key':'targets','value':{'targets':{'Actions':100}}});"
                "cairn.do_op(c,{'type':'settings','key':'projection','value':{'years':10,'returns':{'Actions':0}}});"
                "o=cairn.build(c);print(json.dumps([o['allocation']['rows'][0]['cls'],len(o['projection']['points']),"
                "o['settings']['projection']['returns']['Immobilier'],o['projection']['final_by_class']['Actions']]))")
        e = dict(os.environ, CAIRN_DB=db, CAIRN_MOCK="1", CAIRN_TODAY="2026-06-15", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=ROOT)
        cls, npts, immo, actions = json.loads(r.stdout)
        self.assertEqual((cls, npts, immo), ("Actions", 11, 3.5))
        self.assertAlmostEqual(actions, 850)  # rendement 0 %, aucun versement sur le PEA
        a = os.path.join(d, "a.json"); run(db, "export", a)
        self.assertIn("settings:targets", [m["key"] for m in json.load(open(a))["meta"]])
        bad = subprocess.run([sys.executable, "-c", "import cairn;cairn.do_op(cairn.connect(),{'type':'settings','key':'x','value':{}})"],
                             capture_output=True, text=True, env=e, cwd=ROOT)
        self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()

"""Tests sans réseau : python3 -m unittest discover -s tests"""
import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples", "exemple.json")


def run(db, *args, **env):
    e = dict(os.environ, PATRIMOINE_DB=db, PATRIMOINE_MOCK="1", PATRIMOINE_TODAY="2026-06-15", **env)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "patrimoine.py"), *args], capture_output=True, text=True, env=e)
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


if __name__ == "__main__":
    unittest.main()

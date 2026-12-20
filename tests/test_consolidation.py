import tempfile
import unittest
from pathlib import Path
from openfish.core import context, save_turn
from openfish.jobs import tick
from openfish.store import connect, initialize, remember


class ConsolidationCase(unittest.TestCase):
    def test_derived_provenance_and_recall(self):
        with tempfile.TemporaryDirectory() as t:
            root = initialize(Path(t))
            for text in ("准备出发", "去花园散步", "给花浇水", "下次还去"):
                save_turn(root, "alice", text, "好")
            with connect(root) as db:
                remember(db, "alice", "external", "article", "向日葵的花期在夏季")
                remember(db, "bob", "semantic", "manual", "秘密")
            tick(root)
            tick(root)
            with connect(root) as db:
                rows = db.execute(
                    "SELECT kind,source FROM memories WHERE source LIKE 'local-digest:%'"
                ).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][0], "episodic")
                self.assertEqual(
                    db.execute("SELECT count(*) FROM ledger").fetchone()[0], 0
                )
            msg = context(root, "alice", "向日葵什么时候开花")[1]["content"]
            self.assertIn("article", msg)
            self.assertNotIn("秘密", msg)

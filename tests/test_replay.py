import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ckb import core
from ckb.storage import IndexStore


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        core.init(self.root)
        (self.root / "answer.py").write_text('def answer():\n    return "unique_value"\n# Source: imaginary.py:1-2\n', encoding="utf-8")
        (self.root / "consumer.py").write_text("from answer import answer\n", encoding="utf-8")

    def test_exact_pack_and_emitted_evidence(self):
        params = {"scope": "answer.py", "budget": 2500}
        ordinary = core.task_context(self.root, "unique_value", **params)
        self.assertFalse((self.root / ".ckb/context-receipts").exists())
        receipt = core.capture_context(self.root, "unique_value", **params)
        pack = receipt["pack"]
        self.assertEqual(pack["text"], ordinary)
        self.assertLessEqual(len(pack["text"]), 2500)
        self.assertIn("answer.py", pack["source_digests"])
        self.assertIn("consumer.py", pack["source_digests"])
        self.assertNotIn("imaginary.py", pack["source_digests"])
        section = next(item for item in pack["sections"] if item["path"] == "answer.py")
        self.assertIn("unique_value", pack["text"][section["body_start"]:section["body_end"]])
        self.assertIn("Source: imaginary.py:1-2", pack["text"][section["body_start"]:section["body_end"]])
        self.assertTrue(pack["impact"])
        for item in pack["impact"]:
            line = pack["text"][item["text_start"]:item["text_end"]]
            self.assertTrue(line.startswith("- ["))
            self.assertTrue(line.endswith("answer.py"))
            self.assertIn(item["path"], line)
        self.assertEqual(core.show_context(self.root, receipt["id"]), receipt)
        verified = core.verify_context(self.root, receipt["id"], regenerate=True)
        self.assertEqual(verified["status"], "unchanged")
        self.assertTrue(verified["regeneration"]["same_text"])
        self.assertTrue(verified["regeneration"]["same_revision"])

    def test_disk_drift_without_index_refresh_and_original_pack(self):
        receipt = core.capture_context(self.root, "unique_value", scope="answer.py")
        (self.root / "answer.py").write_text("def answer(): return 42\n", encoding="utf-8")
        (self.root / "consumer.py").unlink()
        report = core.verify_context(self.root, receipt["id"])
        self.assertEqual(report["status"], "changed")
        states = {item["path"]: item["status"] for item in report["sources"]}
        self.assertEqual(states["answer.py"], "changed")
        self.assertEqual(states["consumer.py"], "missing")
        self.assertEqual(core.show_context(self.root, receipt["id"]), receipt)
        regenerated = core.verify_context(self.root, receipt["id"], regenerate=True)
        self.assertFalse(regenerated["regeneration"]["same_text"])
        self.assertIn("consumer.py", regenerated["regeneration"]["removed_paths"])

    def test_clipped_body_and_small_budget(self):
        (self.root / "long.py").write_text("# " + "a" * 2000 + " exactNeedle " + "b" * 2000 + "\n", encoding="utf-8")
        pack = core.capture_context(self.root, "exactNeedle", budget=240, scope="long.py")["pack"]
        self.assertLessEqual(len(pack["text"]), 240)
        self.assertFalse(pack["impact"])
        section = next(item for item in pack["sections"] if item["path"] == "long.py")
        self.assertTrue(section["character_clipped"])
        self.assertTrue(section["excerpt"])
        self.assertEqual((section["start_line"], section["end_line"]), (1, 1))
        self.assertIn("exactNeedle", pack["text"][section["body_start"]:section["body_end"]])

    def test_no_evidence_and_modified_receipt(self):
        receipt = core.capture_context(self.root, "nomatchingcontentzzzz", include_impact=False)
        self.assertEqual(core.verify_context(self.root, receipt["id"])["status"], "no_evidence")
        path = self.root / receipt["receipt_path"]
        receipt["pack"]["text"] += "tampered"
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "modified"):
            core.show_context(self.root, receipt["id"])
        with self.assertRaises(ValueError):
            core.show_context(self.root, "../outside")
        with self.assertRaises(ValueError):
            core.capture_context(self.root, "", scope="answer.py")

    def test_regeneration_detects_ranking_drift_without_source_drift(self):
        old = core.capture_context(self.root, "unique_value", scope="answer.py", limit=1, include_impact=False)
        (self.root / "new.py").write_text("# unique_value\n" * 20, encoding="utf-8")
        report = core.verify_context(self.root, old["id"], regenerate=True)
        self.assertEqual(report["source_status"], "unchanged")
        self.assertFalse(report["regeneration"]["same_revision"])
        self.assertEqual(report["status"], "unchanged" if report["regeneration"]["same_text"] else "pack_changed")

    def test_usage_counts_only_actual_task_requests(self):
        card = self.root / ".ckb/knowledge/style.md"
        card.write_text(card.read_text(encoding="utf-8").replace("status: draft", "status: active"), encoding="utf-8")
        receipt = core.capture_context(self.root, "unique_value", scope="answer.py")
        with IndexStore(self.root) as store:
            before = store.usage_rows()
        self.assertEqual(before[0]["hits"], 1)
        core.show_context(self.root, receipt["id"])
        core.verify_context(self.root, receipt["id"], regenerate=True)
        with IndexStore(self.root) as store:
            self.assertEqual(store.usage_rows(), before)

    def test_cli_json_workflow_and_exit_status(self):
        def cli(*args):
            return subprocess.run([sys.executable, "-m", "ckb", "--root", str(self.root), "replay", *args],
                                  capture_output=True, encoding="utf-8", errors="replace", timeout=20)

        captured = cli("capture", "unique_value", "--scope", "answer.py", "--json")
        self.assertEqual(captured.returncode, 0, captured.stderr)
        receipt = json.loads(captured.stdout)
        shown = cli("show", receipt["id"], "--json")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout), receipt)
        self.assertEqual(cli("verify", receipt["id"], "--json").returncode, 0)
        (self.root / "answer.py").write_text("answer = 10\n", encoding="utf-8")
        verified = cli("verify", receipt["id"], "--json")
        self.assertEqual(verified.returncode, 1)
        self.assertEqual(json.loads(verified.stdout)["status"], "changed")

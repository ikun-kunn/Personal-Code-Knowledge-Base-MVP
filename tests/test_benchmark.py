import json
import tempfile
import unittest
from pathlib import Path

from ckb import core
from ckb.storage import IndexStore


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        core.init(self.root)
        (self.root / "module.py").write_text("def token_needle(): return 1\n", encoding="utf-8")
        (self.root / "caller.py").write_text("import module\n", encoding="utf-8")
        self.card = ".ckb/knowledge/convention.md"
        (self.root / self.card).write_text("---\nkind: rule\nstatus: active\ntitle: Naming\nsummary: Naming convention\n"
                                          "scope: **\n---\n\nUse clear names.\n", encoding="utf-8")
        self.task = {"id": "a", "query": "token_needle", "scope": "module.py",
                     "required_sources": ["module.py", "caller.py"], "required_cards": [self.card]}

    def write_dataset(self, tasks):
        (self.root / "tasks.json").write_text(json.dumps({"version": 1, "tasks": tasks}), encoding="utf-8")

    def test_same_budget_with_reference_only_labels(self):
        self.write_dataset([self.task])
        result = core.benchmark_context(self.root, dataset="tasks.json", budget=2500)
        repeat = core.benchmark_context(self.root, dataset="tasks.json", budget=2500)
        self.assertEqual(result, repeat)
        metrics = result["tasks"][0]["metrics"]
        governed, baseline = metrics["governed"], metrics["search_only"]
        self.assertEqual(governed["content_source_recall"], 0.5)
        self.assertEqual(governed["reference_source_recall"], 1.0)
        self.assertEqual(governed["reference_only_sources"], ["caller.py"])
        self.assertEqual(governed["card_recall"], 1.0)
        self.assertEqual(baseline["card_recall"], 0.0)
        self.assertEqual(baseline["reference_source_recall"], 0.5)
        self.assertEqual(metrics["adaptive"]["target_content_hit"], 1.0)
        self.assertEqual(metrics["adaptive"]["duplicate_source_line_ratio"], 0.0)
        for item in metrics.values():
            self.assertLessEqual(item["characters"], 2500)
        self.assertFalse((self.root / ".ckb/context-receipts").exists())
        with IndexStore(self.root) as store:
            self.assertEqual(store.usage_rows(), [])

    def test_dataset_must_not_be_retrievable(self):
        self.write_dataset([self.task])
        config = self.root / ".ckb/config.json"
        value = json.loads(config.read_text(encoding="utf-8"))
        value["extensions"].append(".json")
        config.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "label leakage"):
            core.benchmark_context(self.root, dataset="tasks.json")

    def test_validation(self):
        for tasks in ([self.task, self.task], [{**self.task, "required_sources": ["../file"]}],
                      [{**self.task, "required_sources": ["missing.py"]}],
                      [{**self.task, "required_cards": ["module.py"]}], []):
            self.write_dataset(tasks)
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                core.benchmark_context(self.root, dataset="tasks.json")
        with self.assertRaises(ValueError):
            core.benchmark_context(self.root, dataset="../tasks.json")

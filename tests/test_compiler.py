import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.benchmark import _duplicate_source_lines
from ckb.contextpack import task_context_details


class CompilerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        core.init(self.root)

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def card(self, name, *, scope="**", status="active", kind="decision", anchors="", pinned=False):
        metadata = f"---\nkind: {kind}\nstatus: {status}\ntitle: {name}\nsummary: Design guidance\nscope: {scope}\n"
        if anchors:
            metadata += f"anchors: {anchors}\n"
        if pinned:
            metadata += "pinned: true\n"
        self.write(f".ckb/knowledge/{name}.md", metadata + "---\n\nPreserve stable behavior.\n")

    def pack(self, query, **kwargs):
        kwargs.setdefault("strategy", "adaptive")
        return task_context_details(self.root, query, include_impact=False, **kwargs)

    def test_exact_target_without_any_lexical_match(self):
        self.write("src/target.py", "def existing(): return 42\n")
        result = self.pack("nonexistentfeaturezzz", scope="src/target.py", budget=1400)
        self.assertEqual(result["strategy"], "adaptive")
        self.assertTrue(result["compiler"]["selected_target"])
        section = result["sections"][0]
        self.assertEqual(section["path"], "src/target.py")
        self.assertIn("target_path", section["selection_reasons"])
        self.assertIn("def existing()", result["text"])
        previous = self.pack("nonexistentfeaturezzz", scope="src/target.py", strategy="governed", budget=1400)
        self.assertFalse(previous["sections"])

    def test_exact_symbol_definition_precedes_many_mentions(self):
        self.write("src/implementation.py", "def build_widget(): return 1\n")
        for i in range(12):
            self.write(f"tests/test_decoy_{i}.py", "# build_widget\n" * 60)
        result = self.pack("build_widget", budget=800, limit=1)
        self.assertEqual(result["sections"][0]["path"], "src/implementation.py")
        self.assertIn("symbol_definition", result["sections"][0]["selection_reasons"])
        self.assertIn("def build_widget()", result["text"])

    def test_anchor_and_import_candidates_respect_card_scope(self):
        self.write("src/__init__.py", "")
        self.write("src/engine.py", "from .helper import read_value\ndef build_widget(): return read_value()\n")
        self.write("src/helper.py", "def read_value(): return 2\n")
        self.write("src/linked.py", "def stable_storage(): return 3\n")
        anchors = "src/engine.py:build_widget, src/linked.py:stable_storage"
        self.card("architecture", scope="src/**", anchors=anchors)
        self.card("unrelated", scope="other/**", anchors=anchors)
        self.card("unreviewed", scope="src/**", status="draft", anchors=anchors)
        result = self.pack("build_widget", scope="src/engine.py", budget=4000)
        sections = {item["path"]: item for item in result["sections"]}
        self.assertIn("target_anchor", sections[".ckb/knowledge/architecture.md"]["selection_reasons"])
        self.assertIn("query_symbol_anchor", sections[".ckb/knowledge/architecture.md"]["selection_reasons"])
        self.assertIn("declared_anchor", sections["src/linked.py"]["selection_reasons"])
        self.assertIn("direct_import", sections["src/helper.py"]["selection_reasons"])
        self.assertNotIn(".ckb/knowledge/unrelated.md", sections)
        self.assertNotIn(".ckb/knowledge/unreviewed.md", sections)

    def test_overlapping_chunks_are_emitted_only_once_and_offsets_are_exact(self):
        config_path = self.root / ".ckb/config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.update(chunk_lines=8, overlap_lines=4)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        lines = [f"# needle line {n:02d}" for n in range(36)]
        self.write("long.py", "\n".join(lines) + "\n")
        result = self.pack("needle", scope="long.py", budget=5000, limit=8)
        spans = []
        for section in result["sections"]:
            self.assertEqual(section["path"], "long.py")
            start, end = section["start_line"], section["end_line"]
            self.assertFalse(any(start <= b and a <= end for a, b in spans))
            spans.append((start, end))
            self.assertEqual(result["text"][section["body_start"]:section["body_end"]], "\n".join(lines[start - 1:end]))
        self.assertGreater(len(spans), 1)
        self.assertEqual(_duplicate_source_lines(result["sections"]), 0.0)
        previous = self.pack("needle", scope="long.py", budget=5000, limit=8, strategy="governed")
        self.assertGreater(_duplicate_source_lines(previous["sections"]), 0.0)

    def test_pins_first_tiny_budget_and_trace_consistency(self):
        self.write("target.py", "def target(): return 4\n")
        for i in range(3):
            self.card(f"pinned-{i}", kind="rule", pinned=True)
        full = self.pack("target", scope="target.py", budget=3000, limit=5)
        self.assertEqual(full["sections"][0]["selection_reasons"], ["pinned_rule"])
        self.assertTrue(full["compiler"]["selected_target"])
        self.assertEqual(full["compiler"]["omitted_pinned_rules"], [])
        tiny = self.pack("target", scope="target.py", budget=200, limit=1)
        self.assertLessEqual(len(tiny["text"]), 200)
        self.assertLessEqual(len(tiny["sections"]), 1)
        emitted = {item["path"] for item in tiny["sections"]}
        expected = {f".ckb/knowledge/pinned-{i}.md" for i in range(3)} - emitted
        self.assertEqual(set(tiny["compiler"]["omitted_pinned_rules"]), expected)
        self.assertIn(f"Warning: omitted pinned rules: {len(expected)}.", tiny["text"])
        self.assertEqual(core.task_context(self.root, "target", scope="target.py", budget=200, limit=1,
                                          include_impact=False, strategy="adaptive"), tiny["text"])
        self.assertEqual(core.task_context(self.root, "target", scope="target.py", budget=3000, limit=5,
                                          include_impact=False, strategy="adaptive"), full["text"])

    def test_metadata_only_pinned_rule_is_real_cited_evidence(self):
        rule = "---\nkind: rule\nstatus: active\ntitle: Return values\nsummary: Return a value.\nscope: **\npinned: true\n---"
        path = ".ckb/knowledge/metadata-only.md"
        self.write(path, rule + "\n\n")
        self.write("target.py", "def target(): return 4\n")
        self.assertEqual(core.validate(self.root), [])
        for strategy in ("governed", "adaptive", "symbolic"):
            with self.subTest(strategy=strategy):
                pack = self.pack("target", scope="target.py", budget=3000, limit=5, strategy=strategy)
                section = pack["sections"][0]
                self.assertEqual(section["path"], path)
                self.assertEqual((section["start_line"], section["end_line"]), (1, 8))
                self.assertEqual(pack["text"][section["body_start"]:section["body_end"]], rule)
                self.assertNotIn("Warning: omitted pinned rules", pack["text"])
                self.assertEqual(pack.get("compiler", {}).get("omitted_pinned_rules", []), [])

    def test_omitted_pins_are_reported_even_if_heading_fills_budget(self):
        self.card("fixed", kind="rule", pinned=True)
        pack = self.pack("x" * 500, budget=200, limit=1)
        self.assertLessEqual(len(pack["text"]), 200)
        self.assertTrue(pack["text"].endswith("Warning: omitted pinned rules: 1.\n"))
        self.assertEqual(pack["compiler"]["omitted_pinned_rules"], [".ckb/knowledge/fixed.md"])

    def test_old_receipt_regeneration_reports_policy_change(self):
        self.write("target.py", "def target(): return 4\n")
        with patch("ckb.replay.task_context_details", side_effect=lambda *args, **kwargs:
                   task_context_details(*args, **kwargs, strategy="governed")):
            receipt = core.capture_context(self.root, "target", scope="target.py", include_impact=False)
        self.assertEqual(receipt["pack"]["strategy"], "governed")
        result = core.verify_context(self.root, receipt["id"], regenerate=True)
        self.assertTrue(result["regeneration"]["strategy_changed"])
        self.assertEqual(result["regeneration"]["current_strategy"], core.DEFAULT_CONTEXT_STRATEGY)
        self.assertEqual(core.show_context(self.root, receipt["id"]), receipt)

    def test_selected_stale_card_displays_review_hint(self):
        self.write("target.py", "def target(): return 1\n")
        self.card("design", anchors="target.py:target")
        core.index(self.root)
        self.write("target.py", "def target(): return 2\n")
        result = self.pack("target", scope="target.py", budget=3000)
        card = next(item for item in result["sections"] if item["path"] == ".ckb/knowledge/design.md")
        self.assertTrue(card["review_required"])
        self.assertIn("Review: indexed knowledge evidence requires review.", result["text"][card["text_start"]:card["text_end"]])
        self.assertTrue(core.knowledge_health(self.root)["stale"])

    def test_cli_strategy_and_json_without_receipt(self):
        self.write("target.py", "def target(): return 1\n")
        for strategy in core.CONTEXT_STRATEGIES:
            output = subprocess.run([sys.executable, "-m", "ckb", "--root", str(self.root), "context", "target",
                                     "--scope", "target.py", "--refresh", "--json", "--strategy", strategy],
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=20)
            self.assertEqual(output.returncode, 0, output.stderr)
            pack = json.loads(output.stdout)
            self.assertEqual(pack["strategy"], strategy)
            self.assertIn("target.py", pack["source_digests"])
        self.assertFalse((self.root / ".ckb/context-receipts").exists())

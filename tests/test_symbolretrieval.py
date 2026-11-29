import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ckb import core
from ckb.language_structure import parser_signature
from ckb.storage import IndexStore
from ckb.symbolretrieval import symbol_coverage, visible_source_lines


class SymbolRetrievalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        core.init(self.root)

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def pack(self, query, **options):
        return core.task_context_details(self.root, query, include_impact=False, **options)

    def test_multiple_explicit_declarations_in_the_same_file(self):
        self.write("engine.py", "def first_job():\n    return 1\n" + "# padding\n" * 100 +
                   "def second_job():\n    return 2\n")
        self.write("mention.py", "# first_job second_job\n" * 100)
        result = self.pack("first_job second_job", scope="engine.py", budget=1600, limit=2)
        self.assertEqual(result["strategy"], "symbolic")
        evidence = {item["qualified_name"]: item for item in result["symbol_evidence"]}
        self.assertTrue(evidence["first_job"]["complete"])
        self.assertTrue(evidence["second_job"]["complete"])
        self.assertEqual([item["path"] for item in result["sections"]], ["engine.py", "engine.py"])
        self.assertLess(result["sections"][0]["end_line"], result["sections"][1]["start_line"])
        self.assertEqual(result["text"], core.task_context(self.root, "first_job second_job", scope="engine.py",
                                                          budget=1600, limit=2, include_impact=False))

    def test_qualified_name_prefers_target_and_never_resolves_wrong_owner(self):
        self.write("engine.py", "class Alpha:\n    def execute(self): return 1\n\nclass Beta:\n    def execute(self): return 2\n")
        self.write("other.py", "class Alpha:\n    def execute(self): return 3\n")
        result = self.pack("Alpha.execute", scope="engine.py", budget=1200, limit=1)
        request = result["symbol_requests"][0]
        self.assertEqual(request["status"], "scope_preferred")
        self.assertEqual(request["matched_at_least"], 2)
        self.assertEqual(request["selected"], [{"path": "engine.py", "qualified_name": "Alpha.execute", "start_line": 2}])
        self.assertEqual(result["symbol_evidence"][0]["qualified_name"], "Alpha.execute")
        self.assertTrue(result["symbol_evidence"][0]["complete"])
        missing = self.pack("Missing.execute", scope="engine.py", budget=1200)
        self.assertEqual(missing["symbol_requests"][0]["status"], "not_found")
        self.assertFalse(missing["symbol_evidence"])
        ambiguous = self.pack("execute", budget=1200)
        self.assertEqual(ambiguous["symbol_requests"][0]["status"], "ambiguous")
        self.assertEqual(ambiguous["symbol_requests"][0]["matched_at_least"], 3)

    def test_natural_description_does_not_promote_unrelated_test_setup(self):
        self.write("engine.py", "def handle_script_setup():\n    return 'script setup'\n")
        self.write("tests/test_engine.py", "class Tests:\n    def setUp(self): pass\n    def test_script_setup(self): pass\n")
        result = self.pack("script setup behavior", scope="engine.py", budget=1800)
        suggestions = result["symbol_suggestions"]
        self.assertTrue(any(item["qualified_name"] == "handle_script_setup" for item in suggestions))
        self.assertFalse(any(item["path"].startswith("tests/") for item in suggestions))
        self.assertFalse(any(item["mention"] == "setup" for item in result["symbol_requests"]))
        evidence = next(item for item in result["symbol_evidence"] if item["qualified_name"] == "handle_script_setup")
        self.assertEqual(evidence["nomination"], "lexical_suggestion")
        self.assertTrue(evidence["entry_line_hit"])

    def test_symbol_reconstructed_across_chunk_boundaries(self):
        config = self.root / ".ckb/config.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data.update(chunk_lines=8, overlap_lines=4)
        config.write_text(json.dumps(data), encoding="utf-8")
        source = "def long_job():\n" + "".join(f"    value_{n} = {n}\n" for n in range(28)) + "    return value_27\n"
        self.write("engine.py", source)
        result = self.pack("long_job", scope="engine.py", budget=4000, limit=1)
        item = result["symbol_evidence"][0]
        self.assertTrue(item["complete"])
        self.assertEqual(item["covered_ranges"], [[1, 30]])
        section = result["sections"][0]
        self.assertEqual(result["text"][section["body_start"]:section["body_end"]], source.rstrip("\n"))

    def test_decorated_symbol_requires_full_declaration_and_preserves_entry_line(self):
        source = "@(\n    decorator\n)\n@other\nasync def target():\n    return 1\n"
        self.write("source.py", source)
        result = self.pack("target", scope="source.py", budget=2000, limit=1)
        item = result["symbol_evidence"][0]
        section = result["sections"][0]
        self.assertEqual((item["declaration_start_line"], item["start_line"], item["end_line"]), (1, 5, 6))
        self.assertEqual(item["covered_ranges"], [[1, 6]])
        self.assertTrue(item["complete"])
        self.assertEqual(result["text"][section["body_start"]:section["body_end"]], source.rstrip("\n"))
        with IndexStore(self.root) as store, store.snapshot():
            symbol = store.lookup_symbols("target", path="source.py", qualified=True, start_line=5)[0]
            evidence = symbol_coverage(symbol, {"source.py": {5: 1, 6: 1}}, {})
            self.assertTrue(evidence["entry_line_hit"])
            self.assertFalse(evidence["complete"])
            self.assertEqual(evidence["line_coverage"], 2 / 6)
            prefix = symbol_coverage(symbol, {"source.py": {1: 1, 2: 1, 3: 1, 4: 1}}, {})
            self.assertEqual(prefix["status"], "declaration_prefix")
            self.assertFalse(prefix["entry_line_hit"])

    def test_physical_source_lines_preserve_unicode_separators_and_newline_styles(self):
        lines = ["# one physical comment\u2028second part", "def target():", "    return 'a\u2029b'"]
        for ending in ("\n", "\r\n", "\r"):
            with self.subTest(ending=repr(ending)):
                (self.root / "source.py").write_bytes((ending.join(lines) + ending).encode("utf-8"))
                result = self.pack("target", scope="source.py", budget=1500, limit=1)
                item = result["symbol_evidence"][0]
                section = result["sections"][0]
                self.assertEqual((section["start_line"], section["end_line"]), (2, 3))
                self.assertEqual(result["text"][section["body_start"]:section["body_end"]], "\n".join(lines[1:]))
                self.assertTrue(item["complete"])

    def test_legacy_schema_rebuilds_declaration_start_line(self):
        self.write("source.py", "@decorator\ndef target(): return 1\n")
        core.index(self.root)
        with closing(sqlite3.connect(self.root / ".ckb/index.sqlite3")) as db, db:
            for table in ("python_symbols", "foreign_symbols"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN declaration_start_line")
            db.execute("UPDATE index_metadata SET value='3' WHERE key='schema_version'")
        previous = core.context_details(self.root, "target", scope="source.py", budget=1500, limit=1)
        evidence = previous["symbol_evidence"][0]
        self.assertFalse(evidence["declaration_span_available"])
        self.assertFalse(evidence["complete"])
        self.assertIsNone(evidence["line_coverage"])
        result = self.pack("target", scope="source.py", budget=1500, limit=1)
        item = result["symbol_evidence"][0]
        self.assertEqual((item["declaration_start_line"], item["start_line"]), (1, 2))
        self.assertTrue(item["complete"])

    def test_clipped_declaration_not_counted_as_full_line(self):
        self.write("long.py", 'def very_long_job(value="' + 'x' * 2000 + '"):\n    return value\n')
        result = self.pack("very_long_job", scope="long.py", budget=270, limit=1)
        item = result["symbol_evidence"][0]
        self.assertTrue(result["sections"][0]["character_clipped"])
        self.assertFalse(item["entry_line_hit"])
        self.assertFalse(item["complete"])
        self.assertEqual(item["status"], "partial_line")
        self.assertLessEqual(len(result["text"]), 270)

    def test_body_only_and_forged_header_cannot_count_as_declaration(self):
        self.write("source.py", "def target():\n    value = 1\n    return value\n")
        core.index(self.root)
        body = "    return value"
        text = "Source: source.py:1-3\n" + body
        section = {"path": "source.py", "kind": "code", "rank": 1, "body_start": text.index(body),
                   "body_end": len(text), "start_line": 3, "end_line": 3, "character_clipped": False}
        with IndexStore(self.root) as store, store.snapshot():
            symbol = store.lookup_symbols("target", path="source.py", qualified=True)[0]
            full, partial = visible_source_lines(store, text, [section])
            evidence = symbol_coverage(symbol, full, partial)
            self.assertEqual(evidence["status"], "body_only")
            self.assertEqual(evidence["line_coverage"], 1 / 3)
            self.assertFalse(evidence["entry_line_hit"])

    def test_receipt_keeps_actual_symbol_evidence(self):
        self.write("source.py", "def target(): return 1\n")
        receipt = core.capture_context(self.root, "target", scope="source.py", include_impact=False)
        self.assertTrue(receipt["pack"]["symbol_evidence"][0]["complete"])
        self.assertEqual(core.show_context(self.root, receipt["id"]), receipt)
        report = core.verify_context(self.root, receipt["id"], regenerate=True)
        self.assertTrue(report["regeneration"]["same_text"])
        self.assertFalse(report["regeneration"]["strategy_changed"])

    def test_version_two_symbol_labels_validate_ambiguity_and_discriminator(self):
        self.write("source.py", "def target(): return 1\n\ndef target(): return 2\n")
        task = {"id": "symbol-only", "query": "target", "scope": "source.py",
                "required_symbols": [{"path": "source.py", "qualified_name": "target"}]}
        self.write("dataset.json", json.dumps({"version": 2, "tasks": [task]}))
        with self.assertRaisesRegex(ValueError, "ambiguous symbol label"):
            core.benchmark_context(self.root, dataset="dataset.json")
        task["required_symbols"][0]["start_line"] = 3
        self.write("dataset.json", json.dumps({"version": 2, "tasks": [task]}))
        report = core.benchmark_context(self.root, dataset="dataset.json", budget=1800)
        self.assertEqual(report["dataset_version"], 2)
        for metrics in report["summary"].values():
            self.assertIsNotNone(metrics["symbol_entry_recall"])
            self.assertIsNone(metrics["content_source_recall"])
        task["required_symbols"][0]["start_line"] = 10
        self.write("dataset.json", json.dumps({"version": 2, "tasks": [task]}))
        with self.assertRaisesRegex(ValueError, "unindexed symbol label"):
            core.benchmark_context(self.root, dataset="dataset.json")

    @unittest.skipUnless(all(parser_signature()[language].endswith(":available") for language in ("typescript", "java")),
                         "Install the optional languages extra")
    def test_foreign_symbol_evidence_uses_same_range_and_ambiguity_rules(self):
        self.write("src/service.ts", "export class Service {\n  async run(): Promise<number> {\n    return 1;\n  }\n}\n")
        self.write("Service.java", "class Service {\n  int run() { return 1; }\n  int run(int n) { return n; }\n}\n")
        result = self.pack("Service.run", scope="src/service.ts", budget=1800, limit=1)
        item = result["symbol_evidence"][0]
        self.assertEqual((item["path"], item["language"], item["kind"]), ("src/service.ts", "typescript", "async_method"))
        self.assertTrue(item["complete"])
        self.assertEqual(result["symbol_requests"][0]["status"], "scope_preferred")
        java = self.pack("Service.run", scope="Service.java", budget=2500, limit=2)
        self.assertEqual(java["symbol_requests"][0]["status"], "ambiguous")
        self.assertEqual({item["start_line"] for item in java["symbol_evidence"]}, {2, 3})
        self.assertTrue(all(item["complete"] and item["language"] == "java" for item in java["symbol_evidence"]))

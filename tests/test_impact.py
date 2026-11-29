import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from ckb import core
from ckb.cli import main
from ckb.impact import impact_context


class ImpactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        core.init(self.root)
        self.addCleanup(self.tmp.cleanup)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_reverse_multihop_citations_cycles_and_independent_limits(self):
        self.write("target.py", "import service\ndef changed(): pass\n")
        self.write("service.py", "# helper\nfrom target import changed\nimport web\n")
        self.write("web.py", "import service\n")
        self.write("main.py", "import web\n")
        core.index(self.root)
        full = core.analyze_impact(self.root, "target.py", max_depth=4)
        self.assertEqual(full.reachable_files, 3)
        self.assertFalse(full.depth_limited)
        self.assertFalse(full.result_limited)
        items = {item.path: item for item in full.results}
        self.assertEqual(set(items), {"service.py", "web.py", "main.py"})
        self.assertEqual(items["main.py"].depth, 3)
        self.assertEqual(items["main.py"].minimum_depth, 3)
        self.assertEqual(items["main.py"].confidence, "indexed_chain")
        self.assertEqual([(edge.source_path, edge.line, edge.target_path) for edge in items["main.py"].chain],
                         [("main.py", 1, "web.py"), ("web.py", 1, "service.py"),
                          ("service.py", 2, "target.py")])
        limited = core.analyze_impact(self.root, "target.py", max_depth=2, limit=1)
        self.assertEqual(limited.reachable_files, 2)
        self.assertTrue(limited.depth_limited)
        self.assertTrue(limited.result_limited)
        self.assertEqual(len(limited.results), 1)
        self.assertEqual(limited.results[0].path, "service.py")

    def test_stronger_indexed_chain_beats_shorter_candidate_and_uncertainty_propagates(self):
        self.write("pkg/__init__.py", "# package\n")
        self.write("pkg/util.py", "def changed(): pass\n")
        self.write("middle.py", "from pkg.util import changed\n")
        self.write("direct.py", "from pkg import util\nimport middle\n")
        self.write("candidate.py", "from pkg import util\n")
        self.write("outer.py", "import candidate\n")
        core.index(self.root)
        report = core.analyze_impact(self.root, "pkg/util.py", max_depth=4, symbol="changed")
        results = {item.path: item for item in report.results}
        self.assertEqual(results["direct.py"].confidence, "indexed_chain")
        self.assertEqual((results["direct.py"].minimum_depth, results["direct.py"].depth), (1, 2))
        self.assertEqual(results["candidate.py"].confidence, "possible_chain")
        self.assertEqual(results["outer.py"].confidence, "possible_chain")
        self.assertEqual(results["outer.py"].root_reference, "possible_submodule")
        self.assertEqual([edge.resolution for edge in results["outer.py"].chain],
                         ["indexed_module", "possible_submodule"])
        exact = core.analyze_impact(self.root, "pkg/util.py", include_candidates=False)
        self.assertEqual({item.path for item in exact.results}, {"middle.py", "direct.py"})
        shallow = core.analyze_impact(self.root, "pkg/util.py", max_depth=1)
        self.assertEqual({item.path: item.confidence for item in shallow.results}["direct.py"], "possible_chain")

    def test_symbol_specific_evidence_prioritizes_named_import_without_claiming_calls(self):
        self.write("target.py", "def changed(): pass\ndef different(): pass\n"
                   "class Service:\n    def run(self): pass\n")
        self.write("named.py", "import target\nfrom target import changed\n")
        self.write("other.py", "from target import different\n")
        self.write("nested.py", "from target import Service\n")
        self.write("wrapper.py", "import named\n")
        core.index(self.root)
        report = core.analyze_impact(self.root, "target.py", symbol="changed")
        self.assertEqual(report.symbol_definitions[0].start_line, 1)
        results = {item.path: item for item in report.results}
        self.assertEqual(results["named.py"].root_reference, "named_import")
        self.assertEqual(results["named.py"].chain[0].line, 2)
        self.assertEqual(results["other.py"].root_reference, "module_reference")
        self.assertEqual(results["wrapper.py"].root_reference, "named_import")
        self.assertEqual(results["wrapper.py"].depth, 2)
        nested = core.analyze_impact(self.root, "target.py", symbol="Service.run")
        result = {item.path: item for item in nested.results}["nested.py"]
        self.assertEqual(result.root_reference, "enclosing_name_import")
        self.assertEqual(nested.symbol_definitions[0].start_line, 4)
        with self.assertRaises(ValueError):
            core.analyze_impact(self.root, "target.py", symbol="missing")

    def test_duplicate_lexical_symbol_definitions_are_preserved(self):
        self.write("target.py", "if True:\n    def changed(): pass\nelse:\n    def changed(): pass\n")
        self.write("caller.py", "from target import changed\n")
        core.index(self.root)
        report = core.analyze_impact(self.root, "target.py", symbol="changed")
        self.assertEqual([definition.start_line for definition in report.symbol_definitions], [2, 4])
        self.assertEqual(report.results[0].root_reference, "named_import")

    def test_ambiguous_and_unparsed_sources_report_coverage_without_fabricated_target(self):
        self.write("dup.py", "def duplicate(): pass\n")
        self.write("src/dup.py", "def duplicate(): pass\n")
        self.write("consumer.py", "import dup\n")
        self.write("broken.py", "def invalid(\n")
        self.write("target.py", "def syntax_invalid(\n")
        self.write("direct.py", "import target\n")
        core.index(self.root)
        ambiguous = core.analyze_impact(self.root, "dup.py")
        self.assertEqual(ambiguous.reachable_files, 0)
        self.assertGreaterEqual(ambiguous.unresolved_references, 1)
        self.assertEqual(ambiguous.parse_errors, 2)
        broken = core.analyze_impact(self.root, "target.py")
        self.assertTrue(broken.target_parse_error)
        self.assertEqual([item.path for item in broken.results], ["direct.py"])
        with self.assertRaises(ValueError):
            core.analyze_impact(self.root, "target.py", symbol="syntax_invalid")

    def test_deleted_importer_disappears_from_impact_after_refresh(self):
        self.write("target.py", "def changed(): pass\n")
        caller = self.write("caller.py", "import target\n")
        self.write("consumer.py", "import caller\n")
        core.index(self.root)
        self.assertEqual(core.analyze_impact(self.root, "target.py").reachable_files, 2)
        caller.unlink()
        core.index(self.root)
        self.assertEqual(core.analyze_impact(self.root, "target.py").reachable_files, 0)

    def test_task_context_includes_bounded_impact_preview_and_can_disable_it(self):
        self.write("target.py", "def test_change_marker(): pass\n")
        self.write("caller.py", "from target import test_change_marker\n")
        self.write("outer.py", "import caller\n")
        pack = core.task_context(self.root, "test_change_marker", scope="target.py", budget=2400)
        self.assertLessEqual(len(pack), 2400)
        self.assertIn("Static impact", pack)
        self.assertIn("caller.py:1", pack.split("Static impact", 1)[1])
        self.assertIn("target.py:1-1", pack)
        no_impact = core.task_context(self.root, "test_change_marker", scope="target.py", budget=2400,
                                      include_impact=False)
        self.assertNotIn("Static impact", no_impact)
        small = core.task_context(self.root, "test_change_marker", scope="target.py", budget=500)
        self.assertLessEqual(len(small), 500)
        self.assertNotIn("Static impact", small)
        new_file = core.task_context(self.root, "test_change_marker", scope="new_file.py", budget=2400)
        self.assertNotIn("Static impact", new_file)
        glob_scope = core.task_context(self.root, "test_change_marker", scope="*.py", budget=2400)
        self.assertNotIn("Static impact", glob_scope)

    def test_preview_does_not_cut_long_source_citations(self):
        module = "long_module_" + "x" * 65
        target = module + ".py"
        self.write(target, "def changed(): pass\n")
        self.write("caller.py", f"import {module}\n")
        core.index(self.root)
        self.assertEqual(impact_context(self.root, target, 100), "")
        preview = impact_context(self.root, target, 400)
        self.assertIn(f"caller.py:1 -> {target}", preview)
        self.assertLessEqual(len(preview), 400)

    def test_cli_impact_json_and_input_validation(self):
        self.write("target.py", "def changed(): pass\n")
        self.write("caller.py", "from target import changed\n")
        core.index(self.root)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--root", str(self.root), "impact", "target.py", "--symbol", "changed",
                                   "--depth", "2", "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["results"][0]["chain"][0]["line"], 1)
        self.assertEqual(report["results"][0]["root_reference"], "named_import")
        for depth in (0, 9, True):
            with self.subTest(depth=depth):
                with self.assertRaises(ValueError):
                    core.analyze_impact(self.root, "target.py", max_depth=depth)
        for path in ("../target.py", "missing.py", "*.py"):
            with self.assertRaises(ValueError):
                core.analyze_impact(self.root, path)
        with self.assertRaises(ValueError):
            core.analyze_impact(self.root, "target.py", limit=201)
        with self.assertRaises(ValueError):
            core.analyze_impact(self.root, "target.py", include_candidates="yes")

import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.cli import main
from ckb.storage import IndexStore
from ckb.structure import analyze_python


class PythonGraphTests(unittest.TestCase):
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

    def test_symbol_hierarchy_precise_lines_and_filters(self):
        source = ("class Controller:\n"
                  "    async def run(self):\n"
                  "        def nested():\n"
                  "            return 1\n"
                  "        return nested()\n"
                  "\n"
                  "def run():\n"
                  "    return 2\n"
                  "\n"
                  "def 中文方法():\n"
                  "    pass\n")
        self.write("pkg/controller.py", source)
        self.write("other.py", "def run(): pass\n")
        report = core.index(self.root)
        self.assertEqual(report["python_modules"], 2)
        self.assertEqual(report["python_symbols"], 6)
        all_symbols = core.find_symbols(self.root, path="pkg/controller.py", limit=20)
        indexed = {symbol.qualified_name: symbol for symbol in all_symbols}
        self.assertEqual((indexed["Controller"].kind, indexed["Controller"].start_line,
                          indexed["Controller"].end_line), ("class", 1, 5))
        self.assertEqual((indexed["Controller.run"].kind, indexed["Controller.run"].start_line,
                          indexed["Controller.run"].end_line), ("async_method", 2, 5))
        self.assertEqual((indexed["Controller.run.nested"].kind,
                          indexed["Controller.run.nested"].start_line), ("function", 3))
        matching = core.find_symbols(self.root, "run", path=r"pkg\controller.py", kind="async_method")
        self.assertEqual([symbol.qualified_name for symbol in matching], ["Controller.run"])
        self.assertEqual(core.find_symbols(self.root, "中文")[0].start_line, 10)
        self.assertEqual(core.find_symbols(self.root, "Controller.run", limit=1)[0].qualified_name,
                         "Controller.run")

    def test_static_imports_and_relative_import_candidates(self):
        self.write("pkg/__init__.py", "# package\n")
        self.write("pkg/util.py", "def helper(): pass\n")
        self.write("pkg/sub/__init__.py", "")
        self.write("pkg/sub/main.py", "from ..util import helper as h\n"
                   "from .. import util\n"
                   "import pkg.util as u\n"
                   "import os\n"
                   "from ....bad import x\n"
                   "if True:\n"
                   "    from pkg import util\n")
        core.index(self.root)
        outgoing = core.find_dependencies(self.root, "pkg/sub/main.py")
        self.assertTrue(any(edge.line == 1 and edge.target_path == "pkg/util.py"
                            and edge.alias == "h" and edge.resolution == "indexed_module" for edge in outgoing))
        self.assertTrue(any(edge.line == 2 and edge.target_path == "pkg/util.py"
                            and edge.resolution == "possible_submodule" for edge in outgoing))
        self.assertTrue(any(edge.line == 3 and edge.target_path == "pkg/util.py"
                            and edge.alias == "u" for edge in outgoing))
        self.assertTrue(any(edge.line == 4 and edge.resolution == "external_or_unindexed"
                            and edge.target_path is None for edge in outgoing))
        self.assertTrue(any(edge.line == 5 and edge.resolution == "invalid_relative" for edge in outgoing))
        self.assertTrue(any(edge.line == 7 and edge.resolution == "possible_submodule" for edge in outgoing))
        incoming = core.find_dependencies(self.root, "pkg/util.py", direction="incoming")
        self.assertEqual({edge.line for edge in incoming}, {1, 2, 3, 7})
        self.assertTrue(all(edge.source_path == "pkg/sub/main.py" for edge in incoming))
        self.assertTrue(all(edge.target_path for edge in core.find_dependencies(
            self.root, "pkg/sub/main.py", include_unresolved=False)))

    def test_src_layout_namespace_and_ambiguous_modules(self):
        self.write("src/my_pkg/util.py", "def run(): pass\n")
        self.write("src/my_pkg/main.py", "from .util import run\n")
        self.write("dup.py", "marker = 1\n")
        self.write("src/dup.py", "marker = 2\n")
        self.write("consumer.py", "import dup\n")
        core.index(self.root)
        result = core.find_dependencies(self.root, "src/my_pkg/main.py")
        self.assertEqual([(edge.resolution, edge.target_path) for edge in result],
                         [("indexed_module", "src/my_pkg/util.py")])
        result = core.find_dependencies(self.root, "consumer.py")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].resolution, "ambiguous_module")
        self.assertIsNone(result[0].target_path)
        self.assertEqual(result[0].candidates, ("dup.py", "src/dup.py"))
        self.assertFalse(core.find_dependencies(self.root, "consumer.py", include_unresolved=False))
        self.assertFalse(core.find_dependencies(self.root, "dup.py", direction="incoming"))

    def test_adding_and_removing_src_package_marker_rebuilds_module_identity(self):
        self.write("src/util.py", "def helper(): pass\n")
        self.write("caller.py", "import util\nimport src.util\n")
        core.index(self.root)
        before = core.find_dependencies(self.root, "caller.py")
        self.assertEqual([(edge.line, edge.target_path) for edge in before], [(1, "src/util.py"), (2, None)])
        marker = self.write("src/__init__.py", "from . import util\n")
        after = core.index(self.root)
        self.assertEqual(after["changed"], 4)
        self.assertEqual([(edge.line, edge.target_path) for edge in core.find_dependencies(self.root, "caller.py")],
                         [(1, None), (2, "src/util.py")])
        self.assertTrue(any(edge.resolution == "possible_submodule" and edge.target_path == "src/util.py"
                            for edge in core.find_dependencies(self.root, "src/__init__.py")))
        marker.unlink()
        self.assertEqual(core.index(self.root)["changed"], 3)
        self.assertEqual([(edge.line, edge.target_path) for edge in core.find_dependencies(self.root, "caller.py")],
                         [(1, "src/util.py"), (2, None)])

    def test_conflicting_parent_packages_are_not_resolved_as_local_edges(self):
        parent = self.write("pkg.py", "# non-package module\n")
        self.write("src/pkg/sub.py", "def helper(): pass\n")
        self.write("caller.py", "import pkg.sub\nfrom pkg import sub\n")
        core.index(self.root)
        outgoing = core.find_dependencies(self.root, "caller.py")
        direct = [edge for edge in outgoing if edge.line == 1][0]
        self.assertEqual(direct.resolution, "incompatible_parent")
        self.assertIsNone(direct.target_path)
        self.assertFalse(core.find_dependencies(self.root, "src/pkg/sub.py", direction="incoming"))
        parent.unlink()
        self.write("pkg/__init__.py", "# different package root\n")
        core.index(self.root)
        outgoing = core.find_dependencies(self.root, "caller.py")
        self.assertTrue(any(edge.line == 2 and edge.resolution == "incompatible_parent"
                            for edge in outgoing))
        self.assertFalse(core.find_dependencies(self.root, "src/pkg/sub.py", direction="incoming"))
        self.write("src/pkg/__init__.py", "# second package candidate\n")
        core.index(self.root)
        direct = [edge for edge in core.find_dependencies(self.root, "caller.py") if edge.line == 1][0]
        self.assertEqual(direct.resolution, "ambiguous_parent")
        self.assertIsNone(direct.target_path)

    def test_python_encoding_and_bom_preserve_symbol_names_and_line_numbers(self):
        (self.root / "encoded.py").write_bytes("# coding: latin-1\ndef café(): pass\n".encode("latin-1"))
        (self.root / "bom.py").write_bytes("def résumé(): pass\n".encode("utf-8-sig"))
        report = core.index(self.root)
        self.assertEqual(report["python_parse_errors"], 0)
        self.assertEqual(core.find_symbols(self.root, "café")[0].start_line, 2)
        self.assertEqual(core.find_symbols(self.root, "résumé")[0].start_line, 1)
        self.assertIn("café", core.search(self.root, "café")[0].content)

    def test_no_execution_or_invented_call_edges(self):
        self.write("unsafe_to_import.py", "raise RuntimeError('not executed by indexer')\n"
                   "def call_it():\n    return unknown_callable()\n")
        core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "call_it"))
        self.assertEqual(core.find_dependencies(self.root, "unsafe_to_import.py"), [])
        self.assertIsNone(analyze_python("def test() {}", "frontend.js"))

    def test_syntax_failure_removes_stale_graph_but_retains_text_and_warning(self):
        path = self.write("source.py", "def previous_marker(): pass\nimport os\n")
        core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "previous_marker"))
        path.write_text("def broken_marker(\n", encoding="utf-8")
        first = core.index(self.root)
        self.assertEqual(first["python_parse_errors"], 1)
        self.assertIn("source.py: Python AST unavailable", first["warnings"][0])
        self.assertFalse(core.find_symbols(self.root, "previous_marker"))
        self.assertTrue(core.search(self.root, "broken_marker", kind="code"))
        with self.assertRaisesRegex(ValueError, "AST unavailable"):
            core.find_dependencies(self.root, "source.py")
        second = core.index(self.root)
        self.assertEqual(second["changed"], 0)
        self.assertEqual(second["warnings"], first["warnings"])
        path.write_text("def repaired_marker(): pass\n", encoding="utf-8")
        third = core.index(self.root)
        self.assertEqual(third["python_parse_errors"], 0)
        self.assertEqual(third["warnings"], [])
        self.assertTrue(core.find_symbols(self.root, "repaired_marker"))

    def test_delete_target_and_source_updates_edges_without_reindexing_unchanged_caller(self):
        target = self.write("target.py", "def useful(): pass\n")
        caller = self.write("caller.py", "from target import useful\n")
        core.index(self.root)
        self.assertEqual(core.find_dependencies(self.root, "target.py", direction="incoming")[0].source_path,
                         "caller.py")
        target.unlink()
        report = core.index(self.root)
        self.assertEqual(report["changed"], 0)
        self.assertEqual(report["removed"], 1)
        self.assertFalse(core.find_symbols(self.root, "useful"))
        self.assertEqual(core.find_dependencies(self.root, "caller.py")[0].resolution,
                         "external_or_unindexed")
        self.write("target.py", "def useful(): pass\n")
        core.index(self.root)
        self.assertEqual(core.find_dependencies(self.root, "caller.py")[0].target_path, "target.py")
        caller.unlink()
        core.index(self.root)
        self.assertFalse(core.find_dependencies(self.root, "target.py", direction="incoming"))

    def test_graph_table_recovery_preserves_existing_text_index(self):
        self.write("source.py", "import os\ndef recovery_symbol(): pass\n")
        core.index(self.root)
        for table in ("python_symbols", "python_imports", "python_modules"):
            with self.subTest(table=table):
                db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
                try:
                    with db:
                        db.execute(f"DROP TABLE {table}")
                finally:
                    db.close()
                # Opening the migrated store must not discard usable text data.
                self.assertTrue(core.search(self.root, "recovery_symbol"))
                report = core.index(self.root)
                self.assertEqual(report["changed"], 2)
                self.assertEqual(report["python_symbols"], 1)
                self.assertEqual(report["python_imports"], 1)
                self.assertEqual(core.index(self.root)["changed"], 0)

    def test_failed_ast_storage_update_rolls_back_text_and_structure(self):
        source = self.write("source.py", "def old_symbol(): pass\n")
        core.index(self.root)
        source.write_text("def new_symbol(): pass\n", encoding="utf-8")
        with patch.object(IndexStore, "replace_structure", side_effect=sqlite3.OperationalError("synthetic failure")):
            with self.assertRaises(sqlite3.OperationalError):
                core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "old_symbol"))
        self.assertTrue(core.search(self.root, "old_symbol"))
        self.assertFalse(core.find_symbols(self.root, "new_symbol"))
        core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "new_symbol"))
        self.assertFalse(core.find_symbols(self.root, "old_symbol"))

    def test_cli_graph_json_and_validation(self):
        self.write("service.py", "def service_symbol(): pass\n")
        self.write("caller.py", "from service import service_symbol\n")
        core.index(self.root)
        args = ["--root", str(self.root)]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["symbols", "service_symbol", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())[0]["path"], "service.py")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["dependencies", "caller.py", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())[0]["target_path"], "service.py")
        for bad in ("../outside.py", "C:/outside.py", "*.py"):
            with self.assertRaises(ValueError):
                core.find_symbols(self.root, "service_symbol", path=bad)
        with self.assertRaises(ValueError):
            core.find_symbols(self.root, "service_symbol", limit=201)
        with self.assertRaises(ValueError):
            core.find_dependencies(self.root, "missing.py")

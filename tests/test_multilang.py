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
from ckb.language_structure import analyze_foreign, parser_signature
from ckb.storage import IndexStore


def parsers_available():
    status = parser_signature()
    return all(status[variant].endswith(":available") for variant in ("javascript", "typescript", "tsx", "java"))


class LanguageFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        core.init(self.root)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class OptionalParserTests(LanguageFixture):
    def test_missing_parsers_preserve_text_and_report_coverage(self):
        self.write("src/service.ts", "export const missing_parser_marker = 1;\n")
        self.write("src/view.tsx", "export const View = () => <div/>;\n")
        with patch("ckb.language_structure._grammar", return_value=(None, None, "optional parser unavailable")):
            report = core.index(self.root)
            self.assertEqual(report["foreign_unavailable_files"], 2)
            self.assertEqual(report["foreign_parse_errors"], 0)
            self.assertEqual(report["language_counts"]["typescript"]["unavailable_files"], 2)
            self.assertEqual(len(report["warnings"]), 1)
            self.assertIn("typescript parser unavailable", report["warnings"][0])
            self.assertTrue(core.search(self.root, "missing_parser_marker"))
            self.assertFalse(core.find_symbols(self.root, "missing_parser_marker", language="typescript"))
            with self.assertRaisesRegex(ValueError, "structure unavailable"):
                core.find_dependencies(self.root, "src/service.ts")
            impact = core.analyze_impact(self.root, "src/service.ts")
            self.assertEqual(impact.unavailable_parser_files, 2)
            self.assertTrue(impact.target_parse_error)
            self.assertEqual(core.index(self.root)["changed"], 0)


@unittest.skipUnless(parsers_available(), "Install the optional languages extra")
class MultilingualTests(LanguageFixture):
    def test_deeply_nested_java_is_reported_as_parse_error(self):
        depth = 1200
        source = "class Outer {" + "static class N {" * depth + "}" * depth + "}\n"
        path = self.write("Deep.java", source)
        result = analyze_foreign(path.read_bytes(), "Deep.java")
        self.assertIn("extractor recursion limit", result.module.parse_error)
        self.assertFalse(result.symbols)
        report = core.index(self.root)
        self.assertGreaterEqual(report["foreign_parse_errors"], 1)

    def test_extractor_recursion_error_is_labelled_distinctly(self):
        import ckb.lang_java as lang_java
        with patch.object(lang_java, "extract_java",
                          side_effect=RecursionError("synthetic extractor bug")):
            result = analyze_foreign(b"class X {}", "X.java")
        self.assertIn("extractor recursion limit", result.module.parse_error)
        self.assertIn("synthetic extractor bug", result.module.parse_error)
        self.assertFalse(result.symbols)

    def test_typescript_and_jsx_symbols_with_lexical_ownership(self):
        self.write("src/service.ts", "export interface User { id: number; fn(): void; }\n"
                   "export type UserId = string;\n"
                   "export enum Status { Ready, Done }\n"
                   "export class Service {\n"
                   "  constructor() {}\n"
                   "  async run(): Promise<void> {}\n"
                   "  field = { hidden() {} };\n"
                   "}\n"
                   "export const make = async () => {\n"
                   "  const inner = () => 1;\n"
                   "  return inner();\n"
                   "};\n"
                   "namespace NS { export class Child {} }\n")
        self.write("src/view.tsx", "export const View = () => <div>Hello</div>;\n")
        self.write("src/widget.jsx", "export const Widget = () => <span/>;\n")
        self.write("src/util.mjs", "export function hello() {}\n")
        self.write("src/logic.mts", "export const f = () => 1;\n")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 0)
        self.assertEqual(report["language_counts"]["typescript"]["files"], 3)
        self.assertEqual(report["language_counts"]["javascript"]["files"], 2)
        symbols = {item.qualified_name: item for item in core.find_symbols(self.root, path="src/service.ts", limit=100)}
        self.assertEqual(symbols["User"].kind, "interface")
        self.assertEqual(symbols["User.fn"].kind, "method")
        self.assertEqual(symbols["UserId"].kind, "type_alias")
        self.assertEqual(symbols["Status"].kind, "enum")
        self.assertEqual((symbols["Service"].start_line, symbols["Service"].end_line), (4, 8))
        self.assertEqual(symbols["Service.constructor"].kind, "constructor")
        self.assertEqual((symbols["Service.run"].kind, symbols["Service.run"].start_line), ("async_method", 6))
        self.assertNotIn("Service.hidden", symbols)
        self.assertEqual(symbols["make"].kind, "async_function")
        self.assertEqual(symbols["make.inner"].start_line, 10)
        self.assertEqual(symbols["NS.Child"].kind, "class")
        self.assertEqual(core.find_symbols(self.root, "View", language="typescript")[0].path, "src/view.tsx")
        self.assertEqual(core.find_symbols(self.root, "Widget", language="javascript")[0].path, "src/widget.jsx")
        self.assertEqual(core.find_symbols(self.root, "hello", language="javascript")[0].path, "src/util.mjs")
        self.assertTrue(core.find_symbols(self.root, "f", path="src/logic.mts", language="typescript"))

    def test_es_import_reexport_candidates_and_ambiguous_paths(self):
        self.write("src/service.ts", "export const run = () => 1;\n")
        self.write("src/nested/index.js", "export const value = 1;\n")
        self.write("src/ambig.js", "export const a=1;\n")
        self.write("src/ambig.ts", "export const a=2;\n")
        self.write("src/app.js", "import {run as execute} from './service.ts';\n"
                   "import def, {run} from './service';\n"
                   "export {run as helper} from './service.ts';\n"
                   "export * as nested from './nested';\n"
                   "import './ambig';\n"
                   "import '../../outside';\n"
                   "import './service.ts?raw';\n"
                   "import 'package-name';\n"
                   "import {} from './service.ts';\n"
                   "const x = require('./service.ts');\n"
                   "const y = import('./service.ts');\n")
        core.index(self.root)
        edges = core.find_dependencies(self.root, "src/app.js", limit=100)
        self.assertTrue(any(edge.line == 1 and edge.name == "run" and edge.alias == "execute"
                            and edge.resolution == "indexed_module" and edge.target_path == "src/service.ts" for edge in edges))
        self.assertTrue(any(edge.line == 2 and edge.kind == "import_default" and edge.name == "default"
                            and edge.resolution == "possible_module" for edge in edges))
        self.assertTrue(any(edge.line == 3 and edge.kind == "export_named" and edge.alias == "helper" for edge in edges))
        self.assertTrue(any(edge.line == 4 and edge.target_path == "src/nested/index.js"
                            and edge.resolution == "possible_module" for edge in edges))
        ambiguous = [edge for edge in edges if edge.line == 5][0]
        self.assertEqual(ambiguous.resolution, "ambiguous_module")
        self.assertEqual(ambiguous.candidates, ("src/ambig.js", "src/ambig.ts"))
        self.assertIsNone(ambiguous.target_path)
        self.assertTrue(any(edge.line == 6 and edge.resolution == "invalid_relative" for edge in edges))
        self.assertTrue(any(edge.line == 7 and edge.resolution == "unsupported_specifier" for edge in edges))
        self.assertTrue(any(edge.line == 8 and edge.resolution == "external_or_unindexed" for edge in edges))
        self.assertTrue(any(edge.line == 9 and edge.target_path == "src/service.ts" for edge in edges))
        self.assertFalse(any(edge.line in {10, 11} for edge in edges))
        self.assertTrue(all(edge.language == "javascript" for edge in edges))
        incoming = core.find_dependencies(self.root, "src/service.ts", direction="incoming")
        self.assertEqual({edge.line for edge in incoming}, {1, 2, 3, 9})

    def test_explicit_directory_import_does_not_select_same_named_file(self):
        self.write("src/feature.ts", "export const file = 1;\n")
        self.write("src/feature/index.ts", "export const directory = 1;\n")
        self.write("src/app.ts", "import './feature/';\nimport './feature';\n")
        core.index(self.root)
        edges = core.find_dependencies(self.root, "src/app.ts")
        self.assertEqual((edges[0].line, edges[0].target_path, edges[0].resolution),
                         (1, "src/feature/index.ts", "possible_module"))
        self.assertEqual(edges[1].resolution, "ambiguous_module")
        self.assertIsNone(edges[1].target_path)

    def test_explicit_type_modifiers_preserve_static_references(self):
        raw = ("import type Default from './model.ts';\n"
               "import {type Foo, Bar, type as baz} from './model.ts';\n"
               "export type {Foo} from './model.ts';\n"
               "export {type Foo as Renamed, Bar} from './model.ts';\n"
               "import type * as Model from './model.ts';\n").encode("utf-8")
        result = analyze_foreign(raw, "src/use.ts")
        self.assertFalse(result.module.parse_error)
        self.assertEqual({(ref.line, ref.kind, ref.name, ref.alias) for ref in result.imports}, {
            (1, "import_type_default", "default", "Default"),
            (2, "import_type_named", "Foo", ""),
            (2, "import_named", "Bar", ""),
            (2, "import_named", "type", "baz"),
            (3, "export_type_named", "Foo", ""),
            (4, "export_type_named", "Foo", "Renamed"),
            (4, "export_named", "Bar", ""),
            (5, "import_type_namespace", "*", "Model"),
        })

    def test_java_declared_type_resolution_wildcards_and_duplicate_types(self):
        self.write("core/Service.java", "package example.core;\n"
                   "public class Service {\n"
                   "  public Service() {}\n"
                   "  public static void run() {}\n"
                   "  public static class Nested {}\n"
                   "}\n")
        self.write("core/Types.java", "package example.core; interface Task {} enum Status { OK } record Result(int value) {} @interface Tag {}\n")
        self.write("client/Client.java", "package example.client;\n"
                   "import example.core.Service;\n"
                   "import example.core.Service.Nested;\n"
                   "import static example.core.Service.run;\n"
                   "import static example.core.Service.*;\n"
                   "import example.core.*;\n"
                   "import example.core.Task;\n"
                   "class Client {}\n")
        core.index(self.root)
        symbols = {item.qualified_name: item for item in core.find_symbols(self.root, path="core/Service.java")}
        self.assertEqual(symbols["Service"].kind, "class")
        self.assertEqual(symbols["Service.Service"].kind, "constructor")
        self.assertEqual(symbols["Service.run"].start_line, 4)
        self.assertEqual(symbols["Service.Nested"].kind, "class")
        types = {item.name: item.kind for item in core.find_symbols(self.root, path="core/Types.java")}
        self.assertEqual({name: types[name] for name in ("Task", "Status", "Result", "Tag")},
                         {"Task": "interface", "Status": "enum", "Result": "record", "Tag": "annotation"})
        edges = core.find_dependencies(self.root, "client/Client.java")
        self.assertEqual({edge.line for edge in edges if edge.target_path == "core/Service.java"}, {2, 3, 4, 5})
        self.assertTrue(any(edge.line == 6 and edge.resolution == "wildcard_import" and edge.target_path is None for edge in edges))
        self.assertTrue(any(edge.line == 7 and edge.target_path == "core/Types.java" for edge in edges))
        self.write("duplicate/Service.java", "package example.core; class Service {}\n")
        core.index(self.root)
        duplicate = [edge for edge in core.find_dependencies(self.root, "client/Client.java") if edge.line == 2][0]
        self.assertEqual(duplicate.resolution, "ambiguous_module")
        self.assertIsNone(duplicate.target_path)
        nested = [edge for edge in core.find_dependencies(self.root, "client/Client.java") if edge.line == 3][0]
        self.assertEqual(nested.resolution, "ambiguous_parent")
        self.assertIsNone(nested.target_path)

    def test_cross_js_ts_impact_preserves_candidate_uncertainty_and_context(self):
        self.write("src/service.ts", "export class Service {}\n")
        self.write("src/app.js", "import {Service} from './service.ts';\n")
        self.write("src/page.ts", "import './app.js';\n")
        self.write("src/maybe.ts", "import './service';\n")
        core.index(self.root)
        report = core.analyze_impact(self.root, "src/service.ts", symbol="Service")
        self.assertEqual(report.target_language, "typescript")
        self.assertEqual(report.indexed_source_files, 4)
        items = {item.path: item for item in report.results}
        self.assertEqual(items["src/app.js"].root_reference, "named_import")
        self.assertEqual(items["src/page.ts"].depth, 2)
        self.assertEqual(items["src/page.ts"].confidence, "indexed_chain")
        self.assertEqual(items["src/maybe.ts"].confidence, "possible_chain")
        self.assertEqual(items["src/maybe.ts"].root_reference, "possible_module")
        strict = core.analyze_impact(self.root, "src/service.ts", include_candidates=False)
        self.assertEqual({item.path for item in strict.results}, {"src/app.js", "src/page.ts"})
        pack = core.task_context(self.root, "Service", scope="src/service.ts", budget=2600)
        self.assertIn("Static impact", pack)
        self.assertLessEqual(len(pack), 2600)

    def test_java_reverse_impact_and_no_cross_language_fabrication(self):
        self.write("Service.java", "package example; class Service {}\n")
        self.write("Client.java", "package example; import example.Service; class Client {}\n")
        self.write("Page.java", "package example; import example.Client; class Page {}\n")
        self.write("Service.ts", "export class Service {}\n")
        self.write("app.js", "import './Service.ts';\n")
        core.index(self.root)
        report = core.analyze_impact(self.root, "Service.java", symbol="Service")
        self.assertEqual(report.target_language, "java")
        self.assertEqual({item.path for item in report.results}, {"Client.java", "Page.java"})
        self.assertEqual({item.path: item.depth for item in report.results}["Page.java"], 2)

    def test_parser_availability_fingerprint_and_syntax_failure_update(self):
        path = self.write("service.ts", "export const old_symbol = () => 1;\n")
        with patch("ckb.language_structure._grammar", return_value=(None, None, "optional parser unavailable")):
            core.index(self.root)
        report = core.index(self.root)
        self.assertGreater(report["changed"], 0)
        self.assertTrue(core.find_symbols(self.root, "old_symbol", language="typescript"))
        path.write_text("export const broken_symbol = ;\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 1)
        self.assertFalse(core.find_symbols(self.root, "old_symbol", language="typescript"))
        self.assertTrue(core.search(self.root, "broken_symbol"))
        self.assertEqual(core.index(self.root)["warnings"], report["warnings"])
        path.write_text("export const fixed_symbol = () => 2;\n", encoding="utf-8")
        self.assertEqual(core.index(self.root)["foreign_parse_errors"], 0)
        self.assertTrue(core.find_symbols(self.root, "fixed_symbol", language="typescript"))

    def test_foreign_table_repair_preserves_python_and_text_then_rebuilds(self):
        self.write("source.py", "def python_marker(): pass\n")
        self.write("source.ts", "export const ts_marker = () => 1;\n")
        core.index(self.root)
        for table in ("foreign_symbols", "foreign_imports", "foreign_modules"):
            db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
            try:
                with db:
                    db.execute(f"DROP TABLE {table}")
            finally:
                db.close()
            self.assertTrue(core.search(self.root, "ts_marker"))
            self.assertTrue(core.find_symbols(self.root, "python_marker", language="python"))
            self.assertEqual(core.index(self.root)["foreign_symbols"], 1)
            self.assertEqual(core.index(self.root)["changed"], 0)

    def test_failed_foreign_write_rolls_back_and_file_deletion_removes_structure(self):
        path = self.write("source.ts", "export function old_marker() {}\n")
        core.index(self.root)
        path.write_text("export function new_marker() {}\n", encoding="utf-8")
        with patch.object(IndexStore, "replace_foreign_structure", side_effect=sqlite3.OperationalError("synthetic failure")):
            with self.assertRaises(sqlite3.OperationalError):
                core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "old_marker"))
        self.assertFalse(core.find_symbols(self.root, "new_marker"))
        self.assertTrue(core.search(self.root, "old_marker"))
        core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "new_marker"))
        path.unlink()
        self.assertEqual(core.index(self.root)["foreign_modules"], 0)
        self.assertFalse(core.find_symbols(self.root, "new_marker"))

    def test_cli_language_filter_and_json(self):
        self.write("source.ts", "export function shared() {}\n")
        self.write("source.py", "def shared(): pass\n")
        core.index(self.root)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--root", str(self.root), "symbols", "shared", "--language", "typescript", "--json"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual([(item["language"], item["path"]) for item in result], [("typescript", "source.ts")])
        self.assertIsNone(analyze_foreign(b"text", "notes.md"))

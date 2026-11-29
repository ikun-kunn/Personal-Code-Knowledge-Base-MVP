import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.language_structure import analyze_foreign, parser_signature
from ckb.lang_vue import _mask_interpolations, mask_interpolations


def vue_available():
    signature = parser_signature()
    return all(signature[name].endswith(":available") for name in ("html", "javascript", "typescript", "tsx"))


class VueFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        core.init(self.root)
        self.addCleanup(self.tmp.cleanup)

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return file


class OptionalVueTests(VueFixture):
    def test_missing_html_parser_preserves_vue_text(self):
        self.write("App.vue", "<template><p>vue_fallback_marker</p></template>\n")
        with patch("ckb.language_structure._grammar", return_value=(None, None, "optional parser unavailable")):
            report = core.index(self.root)
            self.assertEqual(report["language_counts"]["vue"]["unavailable_files"], 1)
            self.assertEqual(report["foreign_parse_errors"], 0)
            self.assertIn("vue parser unavailable", report["warnings"][0])
            self.assertTrue(core.search(self.root, "vue_fallback_marker"))
            self.assertFalse(core.find_symbols(self.root, "App", language="vue"))


@unittest.skipUnless(vue_available(), "Install the optional Vue grammar and JS/TS parsers")
class VueTests(VueFixture):
    def test_script_setup_ts_and_js_blocks_keep_original_line_numbers(self):
        source = ("<!-- source comment -->\r\n"
                  "<script lang=\"ts\">export const regular = 1;\r\n"
                  "</script>\r\n"
                  "<template>\r\n  <div>{{ count < 3 ? '少' : '多' }}</div>\r\n"
                  "</template>\r\n"
                  "<script setup lang=\"ts\">\r\n"
                  "import ChildCard from './Child.vue';\r\n"
                  "interface User { id: number }\r\n"
                  "const count = 1;\r\n"
                  "async function update() { return count; }\r\n"
                  "</script>\r\n"
                  "<style scoped>.x { color: red }</style>\r\n")
        self.write("App.vue", source)
        self.write("Child.vue", "<template><div>child</div></template>\n")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 0)
        self.assertEqual(report["language_counts"]["vue"]["files"], 2)
        result = {symbol.qualified_name: symbol for symbol in core.find_symbols(self.root, path="App.vue", language="vue")}
        self.assertEqual((result["App"].kind, result["App"].start_line, result["App"].end_line),
                         ("component", 2, 12))
        self.assertEqual(result["regular"].start_line, 2)
        self.assertEqual(result["User"].kind, "interface")
        self.assertEqual(result["User"].start_line, 9)
        self.assertEqual(result["update"].start_line, 11)
        deps = core.find_dependencies(self.root, "App.vue")
        self.assertEqual([(edge.line, edge.target_path, edge.resolution) for edge in deps],
                         [(8, "Child.vue", "indexed_module")])

    def test_setup_template_tags_only_for_known_imports_and_skip_v_pre(self):
        source = ("<template>\n"
                  "  <ChildCard/>\n"
                  "  <child-card v-if=\"count < 3\"/>\n"
                  "  <UnknownCard/>\n"
                  "  <component :is=\"ChildCard\"/>\n"
                  "  <div v-pre><ChildCard/></div>\n"
                  "  <template v-for=\"x in list\"><ChildCard/></template>\n"
                  "  {{ count < 3 ? '<ChildCard/>' : 'none' }}\n"
                  "</template>\n"
                  "<script setup>\n"
                  "import ChildCard from './ChildCard.vue';\n"
                  "const count=1, list=[];\n"
                  "</script>\n")
        self.write("App.vue", source)
        self.write("ChildCard.vue", "<template><p>card</p></template>\n")
        core.index(self.root)
        rows = core.find_dependencies(self.root, "App.vue")
        template = [edge for edge in rows if edge.kind == "vue_template_component"]
        self.assertEqual([edge.line for edge in template], [2, 3, 7])
        self.assertTrue(all(edge.resolution == "possible_component_use" and edge.target_path == "ChildCard.vue"
                            for edge in template))
        direct = [edge for edge in rows if edge.kind == "import_default"]
        self.assertEqual([(edge.line, edge.target_path) for edge in direct], [(11, "ChildCard.vue")])
        impact = core.analyze_impact(self.root, "ChildCard.vue", symbol="ChildCard")
        self.assertEqual(impact.results[0].path, "App.vue")
        self.assertEqual(impact.results[0].confidence, "indexed_chain")
        self.assertEqual(impact.results[0].chain[0].line, 11)
        strict = core.analyze_impact(self.root, "ChildCard.vue", include_candidates=False)
        self.assertEqual(strict.results[0].chain[0].line, 11)

    def test_nested_script_and_comment_are_not_top_level_source(self):
        source = ("<!-- <script>const comment_marker = 1;</script> -->\n"
                  "<template><div><script>const nested_marker = 2;</script></div></template>\n"
                  "<script setup>const actual_marker = 3; const braces = '{{ untouched }}';</script>\n")
        result = analyze_foreign(source.encode("utf-8"), "App.vue")
        self.assertFalse(result.module.parse_error)
        names = {symbol.name for symbol in result.symbols}
        self.assertIn("actual_marker", names)
        self.assertNotIn("comment_marker", names)
        self.assertNotIn("nested_marker", names)
        self.assertIn(b"'{{ untouched }}'", mask_interpolations(source.encode("utf-8")))

    def test_type_only_bindings_are_not_template_component_candidates(self):
        source = ("<script setup lang='ts'>\n"
                  "import type Child from './Child.vue';\n"
                  "import {type Other, Runtime as Card} from './Child.vue';\n"
                  "</script>\n"
                  "<template><Child/><Other/><Card/></template>\n")
        result = analyze_foreign(source.encode("utf-8"), "App.vue")
        self.assertFalse(result.module.parse_error)
        self.assertEqual({(ref.kind, ref.name, ref.alias) for ref in result.imports}, {
            ("import_type_default", "default", "Child"),
            ("import_type_named", "Other", ""),
            ("import_named", "Runtime", "Card"),
            ("vue_template_component", "Runtime", "Card"),
        })

    def test_ambiguous_interpolations_do_not_invent_template_tags(self):
        for expression in ('{{ "}}" + "<ChildCard />" }}', '{{ unclosed <ChildCard/>',
                           '{{ `}}<ChildCard/>` }}', '{{ /}}<ChildCard/>/.source }}',
                           '<span v-pre>{{</span><ChildCard/>'):
            with self.subTest(expression=expression):
                source = (f"<template>{expression}</template>\n"
                          "<script setup>import ChildCard from './ChildCard.vue';\n"
                          "const text = '}}';</script>\n")
                result = analyze_foreign(source.encode("utf-8"), "App.vue")
                self.assertFalse(result.module.parse_error)
                self.assertEqual([ref.kind for ref in result.imports], ["import_default"])

    def test_external_script_src_and_vue_cross_language_impact(self):
        self.write("src/shared.ts", "export const provided = 1;\n")
        self.write("src/Widget.vue", "<template><div/></template>\n<script src='./shared.ts' lang='ts'></script>\n")
        self.write("src/page.ts", "import Widget from './Widget.vue';\n")
        self.write("src/app.js", "import './page.ts';\n")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 0)
        edges = core.find_dependencies(self.root, "src/Widget.vue")
        self.assertEqual([(edge.line, edge.kind, edge.target_path) for edge in edges],
                         [(2, "vue_script_src", "src/shared.ts")])
        impact = core.analyze_impact(self.root, "src/shared.ts", max_depth=4)
        self.assertEqual({item.path: item.depth for item in impact.results},
                         {"src/Widget.vue": 1, "src/page.ts": 2, "src/app.js": 3})
        pack = core.task_context(self.root, "Widget", scope="src/Widget.vue", budget=3000)
        self.assertIn("Static impact", pack)
        self.assertIn("src/page.ts:1", pack)

    def test_vue_extensionless_candidates_are_labelled_and_ambiguous(self):
        self.write("src/Card.vue", "<template><div/></template>\n")
        self.write("src/app.ts", "import Card from './Card';\n")
        core.index(self.root)
        edge = core.find_dependencies(self.root, "src/app.ts")[0]
        self.assertEqual((edge.target_path, edge.resolution), ("src/Card.vue", "possible_module"))
        self.write("src/Card.ts", "export const Card = 1;\n")
        core.index(self.root)
        edge = core.find_dependencies(self.root, "src/app.ts")[0]
        self.assertEqual(edge.resolution, "ambiguous_module")
        self.assertIsNone(edge.target_path)
        self.assertEqual(edge.candidates, ("src/Card.ts", "src/Card.vue"))

    def test_invalid_script_and_missing_block_end_remove_stale_structure(self):
        file = self.write("App.vue", "<script setup>const original_marker = 1;</script><template><div/></template>\n")
        core.index(self.root)
        self.assertTrue(core.find_symbols(self.root, "original_marker", language="vue"))
        file.write_text("<script setup>const broken_marker = ;</script><template><div/></template>\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 1)
        self.assertIn("script syntax error at line 1", report["warnings"][0])
        self.assertFalse(core.find_symbols(self.root, "original_marker", language="vue"))
        self.assertTrue(core.search(self.root, "broken_marker"))
        self.assertEqual(report["warnings"], core.index(self.root)["warnings"])
        file.write_text("<template><div><script setup>const unclosed_marker = 1;</script>", encoding="utf-8")
        report = core.index(self.root)
        self.assertEqual(report["foreign_parse_errors"], 1)
        self.assertFalse(core.find_symbols(self.root, "unclosed_marker", language="vue"))
        file.write_text("<template/><script setup>const fixed_marker = 1;</script>\n", encoding="utf-8")
        self.assertEqual(core.index(self.root)["foreign_parse_errors"], 0)
        self.assertTrue(core.find_symbols(self.root, "fixed_marker", language="vue"))

    def test_duplicate_or_unsupported_blocks_fail_without_guessing(self):
        for raw in (b"<script setup>const a=1</script><script setup>const b=2</script>",
                    b"<script lang='coffee'>unknown</script>",
                    b"<script setup src='./outside.ts'></script>",
                    b"<script src='./outside.js'></script><script setup>const a=1;</script>",
                    b"<script setup>const a=1;</script><script src='./outside.js'></script>",
                    b"<script src='./outside.ts'>const a=1;</script>"):
            with self.subTest(raw=raw):
                result = analyze_foreign(raw, "App.vue")
                self.assertTrue(result.module.parse_error)
                self.assertFalse(result.symbols)
                self.assertFalse(result.imports)

    def test_mask_retains_original_lengths_and_raw_script(self):
        raw = ("<template>{{ 数值 < 3\r\n ? '<x/>' : '大' }}</template>\n"
               "<script>const template = '{{ still here }}';</script>\n").encode("utf-8")
        masked = mask_interpolations(raw)
        self.assertEqual(len(masked), len(raw))
        self.assertEqual([i for i, c in enumerate(raw) if c in (10, 13)],
                         [i for i, c in enumerate(masked) if c in (10, 13)])
        self.assertIn(b"'{{ still here }}'", masked)
        self.assertFalse(analyze_foreign(raw, "App.vue").module.parse_error)

    def test_legacy_foreign_schema_migrates_without_losing_text_or_python(self):
        self.write("legacy.py", "def preserved_python(): pass\n")
        self.write("legacy.ts", "export const preserved_typescript = 1;\n")
        core.index(self.root)
        db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
        try:
            with db:
                for table in ("foreign_imports", "foreign_symbols", "foreign_modules"):
                    db.execute(f"DROP TABLE {table}")
                # Reproduce the previous foreign-module schema restriction.
                db.execute("CREATE TABLE foreign_modules (path TEXT PRIMARY KEY, language TEXT NOT NULL "
                           "CHECK(language IN ('javascript','typescript','java')), module TEXT NOT NULL, "
                           "parse_error TEXT NOT NULL, parser_available INTEGER NOT NULL)")
                db.execute("DELETE FROM index_metadata WHERE key='foreign_schema_version'")
        finally:
            db.close()
        self.assertTrue(core.search(self.root, "preserved_typescript"))
        self.assertTrue(core.find_symbols(self.root, "preserved_python", language="python"))
        self.write("App.vue", "<template><div/></template>\n")
        report = core.index(self.root)
        self.assertEqual(report["language_counts"]["vue"]["files"], 1)
        self.assertTrue(core.find_symbols(self.root, "preserved_typescript", language="typescript"))
        self.assertTrue(core.find_symbols(self.root, "App", kind="component", language="vue"))
        self.assertEqual(core.index(self.root)["changed"], 0)

    def test_tsx_script_and_missing_script_parser(self):
        raw = b"<script setup lang='tsx'>\nconst render = () => <div/>;\n</script>\n"
        result = analyze_foreign(raw, "Render.vue")
        self.assertFalse(result.module.parse_error)
        self.assertEqual(next(item.start_line for item in result.symbols if item.name == "render"), 2)
        from ckb import language_structure
        original = language_structure._grammar

        def missing_tsx(variant):
            if variant == "tsx":
                return None, None, "optional parser unavailable"
            return original(variant)

        with patch("ckb.language_structure._grammar", side_effect=missing_tsx):
            result = analyze_foreign(raw, "Render.vue")
        self.assertFalse(result.module.parser_available)
        self.assertIn("Vue tsx script", result.module.parse_error)
        self.assertFalse(result.symbols)


class MaskingRegressionTests(unittest.TestCase):
    def test_unterminated_tag_marks_mask_unreliable(self):
        raw = b"<template><div attr='unclosed {{ count }} text</div></template>"
        masked, reliable = _mask_interpolations(raw)
        self.assertEqual(masked, raw)
        self.assertFalse(reliable)

    def test_unterminated_delimiters_scan_linearly(self):
        import time
        small = b"<template>" + b"{{" * 10000 + b"</template>\n"
        large = b"<template>" + b"{{" * 100000 + b"</template>\n"
        start = time.perf_counter()
        masked = mask_interpolations(small)
        small_elapsed = time.perf_counter() - start
        start = time.perf_counter()
        mask_interpolations(large)
        large_elapsed = time.perf_counter() - start
        self.assertEqual(len(masked), len(small))
        # Ten times the input must not show quadratic growth (was ~3 s).
        self.assertLess(large_elapsed, max(0.5, small_elapsed * 6))
        unterminated_tag = b"<div attr='unclosed" + b"x" * 100000
        self.assertEqual(len(mask_interpolations(unterminated_tag)), len(unterminated_tag))

    def test_blocked_closings_scan_linearly(self):
        import time
        small = b"<template>" + b"{{" * 10000 + b"</template>}}"
        large = b"<template>" + b"{{" * 100000 + b"</template>}}"
        start = time.perf_counter()
        masked, reliable = _mask_interpolations(small)
        small_elapsed = time.perf_counter() - start
        start = time.perf_counter()
        _mask_interpolations(large)
        large_elapsed = time.perf_counter() - start
        self.assertEqual(masked, small)
        self.assertFalse(reliable)
        # Ten times the input must not show quadratic growth (was ~5 s).
        self.assertLess(large_elapsed, max(0.5, small_elapsed * 6))

    def test_blocking_is_per_opener_not_global(self):
        raw = b"<template>{{</template><p>{{ ok }}</p>"
        masked, reliable = _mask_interpolations(raw)
        self.assertEqual(len(masked), len(raw))
        self.assertFalse(reliable)
        self.assertIn(b"{{</template>", masked)
        self.assertNotIn(b"{{ ok }}", masked)

    def test_overlapping_closers_keep_first_match_semantics(self):
        self.assertEqual(mask_interpolations(b"<p>{{a}}}</p>"), b"<p>     }</p>")

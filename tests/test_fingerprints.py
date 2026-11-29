"""Versioned symbol fingerprints and conservative reviewed-baseline migration."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from ckb import core
from ckb.language_structure import parser_signature
from ckb.storage import IndexStore
from ckb.structure import DECLARATION_FINGERPRINT, FILE_FINGERPRINT, PYTHON_FINGERPRINT, VUE_SCRIPT_FINGERPRINT


def parser_ready(name):
    return parser_signature()[name].endswith(":available")


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        core.init(self.root)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def card(self, name, anchor, *, depends_on=""):
        extra = f"depends_on: {depends_on}\n" if depends_on else ""
        return self.write(f".ckb/knowledge/{name}.md", "---\nkind: decision\nstatus: active\n"
                          f"title: {name}\nsummary: fingerprint fixture\nscope: **\nanchors: {anchor}\n{extra}---\n\nEvidence.\n")

    def rows(self):
        with IndexStore(self.root) as store, store.snapshot():
            return {Path(row["card_path"]).stem: row for row in store.anchor_rows()}

    def test_python_unrelated_edit_line_move_and_comment_do_not_stale_symbol(self):
        self.write("src.py", "def watched(x=1):\n    return x\n\ndef other():\n    return 2\n")
        self.card("symbol", "src.py:watched")
        self.card("file", "src.py")
        core.index(self.root)
        original = self.rows()["symbol"]
        self.assertEqual(original["basis"], PYTHON_FINGERPRINT)
        self.write("src.py", "# new header\n\ndef watched( x = 1 ):\n    # comment\n    return x\n\ndef other():\n    return 3\n")
        report = core.knowledge_evidence(self.root, "src.py", symbol="watched", include_static=False)
        rows = self.rows()
        self.assertEqual(rows["symbol"]["state"], "ok")
        self.assertEqual(rows["symbol"]["sha256"], original["sha256"])
        self.assertEqual(rows["file"]["state"], "changed")
        self.assertEqual(rows["file"]["basis"], FILE_FINGERPRINT)
        self.assertEqual(report["target"]["definitions"][0]["start_line"], 3)
        self.assertEqual(report["target"]["definitions"][0]["fingerprint"], original["sha256"])
        edges = [edge for edge in report["edges"] if edge["relation"] == "anchor"]
        self.assertIn(PYTHON_FINGERPRINT, {edge["current_basis"] for edge in edges})
        self.assertEqual(core.knowledge_health(self.root)["fingerprints"]["current_bases"],
                         {FILE_FINGERPRINT: 1, PYTHON_FINGERPRINT: 1})

    def test_python_class_and_method_boundaries(self):
        self.write("src.py", "class Example:\n    def watched(self):\n        return 1\n    def other(self):\n        return 2\n")
        self.card("class", "src.py:Example")
        self.card("method", "src.py:Example.watched")
        core.index(self.root)
        self.write("src.py", "class Example:\n    def watched(self):\n        return 1\n    def other(self):\n        return 3\n")
        core.index(self.root)
        self.assertEqual(self.rows()["class"]["state"], "changed")
        self.assertEqual(self.rows()["method"]["state"], "ok")

    def test_python_signature_decorator_and_body_are_fingerprinted(self):
        original = "@tag(1)\ndef watched(x: int = 1) -> str:\n    return 'one'\n"
        self.write("src.py", original)
        self.card("symbol", "src.py:watched")
        core.index(self.root)
        for modified in (original.replace("tag(1)", "tag(2)"), original.replace("int = 1", "int = 2"),
                         original.replace("'one'", "'two'")):
            with self.subTest(modified=modified):
                baseline = self.rows()["symbol"]["sha256"]
                self.write("src.py", modified)
                core.index(self.root)
                self.assertEqual(self.rows()["symbol"]["state"], "changed")
                self.assertNotEqual(self.rows()["symbol"]["current_sha256"], baseline)
                self.write("src.py", original)
                core.acknowledge_card(self.root, ".ckb/knowledge/symbol.md")
                core.index(self.root)

    def test_direct_drift_is_sticky_across_revert_delete_and_unavailable(self):
        original = "def watched():\n    return 1\n"
        source = self.write("src.py", original)
        self.card("symbol", "src.py:watched")
        core.index(self.root)
        baseline = self.rows()["symbol"]["sha256"]
        self.write("src.py", original.replace("return 1", "return 2"))
        core.index(self.root)
        self.assertTrue(self.rows()["symbol"]["review_pending"])
        self.write("src.py", original)
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "changed")
        self.assertEqual(self.rows()["symbol"]["current_sha256"], baseline)
        self.write("src.py", "def watched(\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "unavailable_symbol")
        self.assertTrue(self.rows()["symbol"]["review_pending"])
        self.assertEqual(self.rows()["symbol"]["sha256"], baseline)
        source.unlink()
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "missing_file")
        self.assertTrue(self.rows()["symbol"]["review_pending"])
        self.write("src.py", original)
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "changed")
        self.assertTrue(core.acknowledge_card(self.root, ".ckb/knowledge/symbol.md"))
        self.assertEqual(self.rows()["symbol"]["state"], "pending_refresh")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "ok")
        self.assertFalse(self.rows()["symbol"]["review_pending"])

    def test_unresolved_symbol_never_replaces_a_reviewed_baseline(self):
        original = "def watched(): return 1\n"
        self.write("src.py", original)
        self.card("symbol", "src.py:watched")
        core.index(self.root)
        baseline = self.rows()["symbol"]["sha256"]
        self.write("src.py", original + "def watched(): return 2\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "ambiguous_symbol")
        self.assertEqual(self.rows()["symbol"]["sha256"], baseline)
        self.assertEqual(self.rows()["symbol"]["current_basis"], "")
        self.write("src.py", original.replace("return 1", "return 3"))
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "changed")

    def test_upstream_symbol_freshness_only_propagates_actual_changed_declaration(self):
        self.write("src.py", "def watched(): return 1\ndef other(): return 2\n")
        self.write("helper.py", "def helper(): return 1\n")
        self.card("base", "src.py:watched")
        self.card("dependent", "helper.py:helper", depends_on=".ckb/knowledge/base.md")
        core.index(self.root)
        self.write("src.py", "def watched(): return 1\ndef other(): return 3\n")
        core.index(self.root)
        self.assertEqual(self.rows()["base"]["state"], "ok")
        self.assertEqual(core.knowledge_health(self.root)["stale"], [])
        self.write("src.py", "def watched(): return 4\ndef other(): return 3\n")
        core.index(self.root)
        health = {item["card"]: item["anchors"] for item in core.knowledge_health(self.root)["stale"]}
        self.assertIn("dependency_stale", {item["state"] for item in health[".ckb/knowledge/dependent.md"]})

    def test_legacy_migration_only_adopts_unchanged_reviewed_files(self):
        for name in ("clean", "drift", "sticky"):
            self.write(f"{name}.py", "def watched(): return 1\ndef other(): return 2\n")
            self.card(name, f"{name}.py:watched")
        core.index(self.root)
        with IndexStore(self.root) as store, store.transaction():
            for name in ("clean", "drift", "sticky"):
                digest = store.file_digest(f"{name}.py")
                store.connection.execute("UPDATE card_anchors SET sha256=?,state=? WHERE card_path=?",
                                         (digest, "changed" if name == "sticky" else "ok", f".ckb/knowledge/{name}.md"))
        legacy = sqlite3.connect(self.root / ".ckb/index.sqlite3")
        try:
            with legacy:
                for table in ("python_symbols", "foreign_symbols"):
                    for column in ("fingerprint", "fingerprint_kind"):
                        legacy.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                for column in ("basis", "current_basis", "current_sha256", "review_pending"):
                    legacy.execute(f"ALTER TABLE card_anchors DROP COLUMN {column}")
                legacy.execute("UPDATE index_metadata SET value='2' WHERE key='schema_version'")
        finally:
            legacy.close()
        self.write("drift.py", "def watched(): return 1\ndef other(): return 3\n")
        core.index(self.root)
        rows = self.rows()
        self.assertEqual(rows["clean"]["state"], "ok")
        self.assertEqual(rows["clean"]["basis"], PYTHON_FINGERPRINT)
        for name in ("drift", "sticky"):
            self.assertEqual(rows[name]["state"], "changed")
            self.assertEqual(rows[name]["basis"], FILE_FINGERPRINT)
            self.assertEqual(rows[name]["current_basis"], PYTHON_FINGERPRINT)
            self.assertTrue(rows[name]["review_pending"])

    def test_missing_fingerprint_column_is_rebuilt_without_losing_baseline(self):
        self.write("src.py", "def watched(): return 1\n")
        self.card("symbol", "src.py:watched")
        core.index(self.root)
        baseline = self.rows()["symbol"]["sha256"]
        with IndexStore(self.root) as store, store.transaction():
            store.connection.execute("ALTER TABLE python_symbols DROP COLUMN fingerprint_kind")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["sha256"], baseline)
        self.assertEqual(self.rows()["symbol"]["state"], "ok")
        self.assertEqual(core.find_symbols(self.root, "watched")[0].fingerprint_kind, PYTHON_FINGERPRINT)

    @unittest.skipUnless(parser_ready("javascript"), "JavaScript parser unavailable")
    def test_javascript_declaration_wrapper_and_unrelated_change(self):
        self.write("src.js", "export const watched = () => 1;\nconst other = 2;\n")
        self.card("symbol", "src.js:watched")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["basis"], DECLARATION_FINGERPRINT)
        self.write("src.js", "// header\nexport const watched = () => 1;\nconst other = 3;\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "ok")
        self.write("src.js", "export let watched = () => 1;\nconst other = 3;\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "changed")

    @unittest.skipUnless(parser_ready("typescript"), "TypeScript parser unavailable")
    def test_typescript_annotation_change_is_detected(self):
        self.write("src.ts", "export function watched(x: number) { return x; }\nconst other = 1;\n")
        self.card("symbol", "src.ts:watched")
        core.index(self.root)
        self.write("src.ts", "export function watched(x: number) { return x; }\nconst other = 2;\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "ok")
        self.write("src.ts", "export function watched(x: string) { return x; }\nconst other = 2;\n")
        core.index(self.root)
        self.assertEqual(self.rows()["symbol"]["state"], "changed")

    @unittest.skipUnless(parser_ready("java"), "Java parser unavailable")
    def test_java_field_type_and_method_boundaries(self):
        self.write("Demo.java", "class Demo { int count = 1; int watched(){return count;} int other(){return 2;} }\n")
        self.card("method", "Demo.java:Demo.watched")
        self.card("field", "Demo.java:Demo.count")
        core.index(self.root)
        self.write("Demo.java", "class Demo { int count = 1; int watched(){return count;} int other(){return 3;} }\n")
        core.index(self.root)
        self.assertEqual(self.rows()["method"]["state"], "ok")
        self.assertEqual(self.rows()["field"]["state"], "ok")
        self.write("Demo.java", "class Demo { long count = 1; int watched(){return 1;} int other(){return 3;} }\n")
        core.index(self.root)
        self.assertEqual(self.rows()["field"]["state"], "changed")

    @unittest.skipUnless(parser_ready("html") and parser_ready("typescript"), "Vue parser unavailable")
    def test_vue_script_fingerprint_and_component_file_fallback(self):
        initial = '<template><div>One</div></template>\n<script setup lang="ts">\nfunction watched(){return 1;}\n</script>\n'
        self.write("Widget.vue", initial)
        self.card("script", "Widget.vue:watched")
        self.card("component", "Widget.vue:Widget")
        core.index(self.root)
        self.assertEqual(self.rows()["script"]["basis"], VUE_SCRIPT_FINGERPRINT)
        self.assertEqual(self.rows()["component"]["basis"], FILE_FINGERPRINT)
        self.write("Widget.vue", initial.replace("One", "Two"))
        core.index(self.root)
        self.assertEqual(self.rows()["script"]["state"], "ok")
        self.assertEqual(self.rows()["component"]["state"], "changed")
        self.write("Widget.vue", initial.replace(" setup", ""))
        core.index(self.root)
        self.assertEqual(self.rows()["script"]["state"], "changed")


if __name__ == "__main__":
    unittest.main()

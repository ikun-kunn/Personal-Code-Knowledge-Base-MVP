import json
import re
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.cli import main
from ckb.storage import IndexStore


class KnowledgeBaseTests(unittest.TestCase):
    def setUp(self):
        # Avoid inheriting the enclosing Git project's ignore rules.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        core.init(self.root)
        (self.root / ".ckb" / "knowledge" / "style.md").write_text(
            "---\nkind: rule\nstatus: active\ntitle: Error rules\n"
            "summary: Wrap service errors\nscope: src/service/**\n---\n\n"
            "Always wrap database exceptions in a service error.\n", encoding="utf-8"
        )
        (self.root / "src" / "service").mkdir(parents=True)
        (self.root / "src" / "ui").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_search_and_scope(self):
        (self.root / "src" / "service" / "auth.py").write_text(
            "def authenticate():\n    # 处理登录异常\n    raise LoginError()\n", encoding="utf-8"
        )
        core.index(self.root)
        self.assertTrue(any(x.kind == "code" for x in core.search(self.root, "登录异常")))
        self.assertTrue(any(x.kind == "code" for x in core.search(self.root, "登录")))
        self.assertTrue(any(x.kind == "rule" for x in core.search(
            self.root, "service errors", scope="src/service/auth.py")))
        self.assertFalse(any(x.kind == "rule" for x in core.search(
            self.root, "service errors", scope="src/ui/home.py")))

    def test_incremental_update_and_deletion(self):
        file = self.root / "src" / "service" / "auth.py"
        file.write_text("unique_old_token\n", encoding="utf-8")
        self.assertEqual(core.index(self.root)["changed"], 2)
        self.assertEqual(core.index(self.root)["changed"], 0)
        file.write_text("unique_new_token\n", encoding="utf-8")
        core.index(self.root)
        self.assertFalse(core.search(self.root, "unique_old_token"))
        self.assertTrue(core.search(self.root, "unique_new_token"))
        file.unlink()
        self.assertEqual(core.index(self.root)["removed"], 1)
        self.assertFalse(core.search(self.root, "unique_new_token"))

    def test_context_budget_and_rule_priority(self):
        (self.root / "src" / "service" / "auth.py").write_text(
            "def authenticate():\n    # database exception\n" * 20, encoding="utf-8"
        )
        core.index(self.root)
        pack = core.context(self.root, "database exception", scope="src/service/auth.py", budget=500)
        self.assertLessEqual(len(pack), 500)
        self.assertIn("Error rules", pack)
        self.assertIn(".ckb/knowledge/style.md:", pack)

    def test_many_rules_do_not_hide_matching_code(self):
        for n in range(5):
            (self.root / ".ckb" / "knowledge" / f"rule-{n}.md").write_text(
                f"---\nkind: rule\nstatus: active\ntitle: Rule {n}\n"
                "summary: General guidance\nscope: **\n---\n\nGeneral guidance.\n", encoding="utf-8"
            )
        (self.root / "src" / "service" / "auth.py").write_text(
            "def authenticate():\n    return unique_auth_result\n", encoding="utf-8"
        )
        core.index(self.root)
        pack = core.context(self.root, "unique_auth_result", scope="src/service/auth.py", budget=3000)
        self.assertIn("src/service/auth.py:", pack)
        small_pack = core.context(self.root, "unique_auth_result", scope="src/service/auth.py", budget=700)
        self.assertIn("src/service/auth.py:", small_pack)

    def test_invalid_card_is_removed_without_blocking_valid_sources(self):
        core.index(self.root)
        self.assertTrue(core.search(self.root, "service errors", kind="rule"))
        (self.root / ".ckb" / "knowledge" / "style.md").write_text("broken", encoding="utf-8")
        (self.root / "src" / "service" / "auth.py").write_text("def current_login(): pass\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertEqual(report["removed"], 1)
        self.assertIn("style.md", report["warnings"][0])
        self.assertFalse(core.search(self.root, "service errors", kind="rule"))
        self.assertTrue(core.search(self.root, "current_login"))
        self.assertTrue(core.validate(self.root))
        pack = core.task_context(self.root, "current_login", scope="src/service/auth.py", budget=1000)
        self.assertIn("Index warnings", pack)
        self.assertIn("style.md", pack)
        self.assertIn("current_login", pack)
        self.assertLessEqual(len(pack), 1000)

    def test_config_change_rebuilds_unchanged_source_and_preserves_cards(self):
        path = self.root / "src" / "service" / "auth.py"
        path.write_text("\n".join(f"marker_value_{i}" for i in range(20)), encoding="utf-8")
        card = self.root / ".ckb" / "knowledge" / "style.md"
        original = card.read_bytes()
        self.assertEqual(core.index(self.root)["changed"], 2)
        before = core.search(self.root, "marker_value_8", kind="code")
        self.assertTrue(before and before[0].end_line == 20)
        config = core.config_for(self.root)
        config.update(chunk_lines=5, overlap_lines=1)
        (self.root / ".ckb" / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(core.index(self.root)["changed"], 2)
        after = core.search(self.root, "marker_value_8", kind="code")
        self.assertTrue(after and all(x.end_line - x.start_line + 1 <= 5 for x in after))
        self.assertTrue(any(x.start_line <= 9 <= x.end_line and "marker_value_8" in x.content for x in after))
        self.assertEqual(core.index(self.root)["changed"], 0)
        self.assertEqual(card.read_bytes(), original)

    def test_legacy_store_upgrades_additively_then_refreshes(self):
        path = self.root / "legacy.py"
        path.write_text("legacy_index_content\n", encoding="utf-8")
        core.index(self.root)
        # Model the prior schema, which has no build fingerprint or state index.
        db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
        try:
            with db:
                db.execute("DROP TABLE index_metadata")
                db.execute("DROP INDEX entries_kind_status")
        finally:
            db.close()
        self.assertTrue(core.search(self.root, "legacy_index_content"))
        self.assertEqual(core.index(self.root)["changed"], 2)
        self.assertEqual(core.index(self.root)["changed"], 0)
        self.assertEqual(path.read_text(encoding="utf-8"), "legacy_index_content\n")

    def test_missing_derived_data_table_invalidates_fingerprint_and_rebuilds(self):
        source = self.root / "recover.py"
        source.write_text("recovery_marker\n", encoding="utf-8")
        core.index(self.root)
        for table in ("entries_fts", "files", "entries"):
            with self.subTest(table=table):
                db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
                try:
                    with db:
                        db.execute(f"DROP TABLE {table}")
                finally:
                    db.close()
                self.assertEqual(core.index(self.root)["changed"], 2)
                self.assertTrue(core.search(self.root, "recovery_marker"))
                self.assertEqual(core.index(self.root)["changed"], 0)
                self.assertEqual(source.read_text(encoding="utf-8"), "recovery_marker\n")

    def test_store_read_snapshot_cannot_mutate_index(self):
        core.index(self.root)
        with IndexStore(self.root) as store:
            with store.snapshot():
                self.assertGreater(store.count_entries(), 0)
                with self.assertRaises(RuntimeError):
                    store.delete_file(".ckb/knowledge/style.md")
            with store.transaction():
                self.assertTrue(store.file_digest(".ckb/knowledge/style.md"))

    def test_concurrent_init_is_idempotent(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with ThreadPoolExecutor(max_workers=2) as executor:
                list(executor.map(lambda _: core.init(root), range(2)))
            self.assertTrue((root / ".ckb" / "config.json").is_file())
            self.assertTrue((root / ".ckb" / "index.sqlite3").is_file())

    def test_concurrent_initial_refreshes_share_one_consistent_index(self):
        (self.root / "concurrent.py").write_text("def concurrent_marker(): pass\n", encoding="utf-8")
        with ThreadPoolExecutor(max_workers=2) as executor:
            reports = list(executor.map(lambda _: core.index(self.root), range(2)))
        self.assertEqual(sorted(report["changed"] for report in reports), [0, 2])
        self.assertEqual([report["entries"] for report in reports], [2, 2])
        self.assertEqual(len(core.search(self.root, "concurrent_marker", kind="code")), 1)

    def test_parse_card_accepts_indented_front_matter_delimiter(self):
        text = ("---\nkind: rule\nstatus: active\ntitle: Indented\n"
                "summary: x\nscope: **\n   ---   \n\nbody\n")
        meta = core.parse_card(text, "card.md")
        self.assertEqual(meta["title"], "Indented")
        self.assertEqual(meta["body"], "body")

    def test_non_utf8_filename_does_not_abort_index(self):
        # Filesystem surrogate escapes cannot be bound as SQLite TEXT; one
        # such name must not roll back the whole refresh.
        (self.root / "weird_\udcff.py").write_bytes(b"unusual_name_marker = 1\n")
        (self.root / "normal.py").write_text("normal_name_marker = 1\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertEqual(report["warnings"], [])
        self.assertTrue(core.search(self.root, "normal_name_marker"))
        self.assertFalse(any("weird_" in entry.path for entry in core.search(self.root, "unusual_name_marker")))

    def test_non_utf8_knowledge_card_name_is_reported(self):
        card = ("---\nkind: rule\nstatus: active\ntitle: Bad name\n"
                "summary: bad\nscope: **\n---\n\nbody\n")
        (self.root / ".ckb" / "knowledge" / "bad_\udcff.md").write_text(card, encoding="utf-8")
        (self.root / "normal.py").write_text("card_name_marker = 1\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertTrue(any("non-UTF-8" in warning for warning in report["warnings"]))
        self.assertTrue(core.search(self.root, "card_name_marker"))
        errors = core.validate(self.root)
        self.assertTrue(any("not UTF-8 encodable" in error for error in errors))

    def test_graph_counts_tolerates_unknown_language_rows(self):
        core.index(self.root)
        with IndexStore(self.root) as store, store.transaction():
            store.connection.execute(
                "INSERT INTO files(path,sha256) VALUES ('unknown.legacy','x')"
            )
            store.connection.execute(
                "INSERT INTO foreign_modules(path,language,module,parse_error,parser_available) "
                "VALUES ('unknown.legacy','cobol','','',1)"
            )
            report = store.graph_counts()
        self.assertEqual(report["language_counts"]["cobol"]["files"], 1)
        self.assertEqual(report["foreign_modules"], 1)

    def test_storage_failure_rolls_back_refresh_and_fingerprint(self):
        first = self.root / "a.py"
        last = self.root / "z.py"
        first.write_text("previous_first_marker\n", encoding="utf-8")
        last.write_text("previous_last_marker\n", encoding="utf-8")
        core.index(self.root)
        with IndexStore(self.root) as store:
            original_fingerprint = store.fingerprint()
        first.write_text("replacement_first_marker\n", encoding="utf-8")
        last.write_text("replacement_last_marker\n", encoding="utf-8")
        config = core.config_for(self.root)
        config["chunk_lines"] = 75
        (self.root / ".ckb" / "config.json").write_text(json.dumps(config), encoding="utf-8")
        replace = IndexStore.replace_file

        def fail_on_last(store, rel, digest, entries):
            if rel == "z.py":
                raise sqlite3.OperationalError("synthetic storage failure")
            return replace(store, rel, digest, entries)

        with patch.object(IndexStore, "replace_file", fail_on_last):
            with self.assertRaises(sqlite3.OperationalError):
                core.index(self.root)
        with IndexStore(self.root) as store:
            self.assertEqual(store.fingerprint(), original_fingerprint)
        self.assertTrue(core.search(self.root, "previous_first_marker"))
        self.assertFalse(any("replacement_first_marker" in x.content for x in core.search(self.root, "replacement_first_marker")))
        core.index(self.root)
        self.assertTrue(core.search(self.root, "replacement_first_marker"))

    def test_scope_filtering_happens_before_result_limit(self):
        with IndexStore(self.root) as store, store.transaction():
            for n in range(510):
                path = f".ckb/knowledge/noise-{n}.md"
                store.replace_file(path, str(n), [core.Entry(
                    path, "pattern", "active", "needle_probe", "needle_probe", "src/ui/**",
                    "needle_probe", 1, 1)])
            path = ".ckb/knowledge/correct.md"
            store.replace_file(path, "correct", [core.Entry(
                path, "pattern", "active", "Correct rule", "", "src/service/**",
                "A needle_probe is needed for service work.", 1, 1)])
        result = core.search(self.root, "needle_probe", scope="src/service/auth.py", kind="pattern", limit=1)
        self.assertEqual([entry.path for entry in result], [".ckb/knowledge/correct.md"])

    def test_no_target_uses_global_cards_and_scoped_docs_remain_searchable(self):
        core.add_card(self.root, "rule", "Global rule", "global marker", "Global marker guidance", status="active")
        path = self.root / "docs.md"
        path.write_text("Global marker documents the existing flow.\n", encoding="utf-8")
        core.index(self.root)
        pack = core.context(self.root, "global marker", budget=1600)
        self.assertIn("Global rule", pack)
        self.assertNotIn("Error rules", pack)
        pack = core.context(self.root, "global marker", scope="src/service/auth.py", budget=2000)
        self.assertIn("Error rules", pack)
        self.assertIn("docs.md:1-1", pack)
        self.assertTrue(core.search(self.root, "service errors", kind="rule"))

    def test_drafts_and_deprecated_assets_do_not_enter_active_context(self):
        for status in ("active", "draft", "deprecated"):
            core.add_card(self.root, "pattern", f"marker {status}", "Shared lifecycle marker",
                          f"lifecycle_marker {status}", status=status)
        core.index(self.root)
        active = core.search(self.root, "lifecycle_marker", kind="pattern")
        self.assertEqual([entry.status for entry in active], ["active"])
        all_cards = core.search(self.root, "lifecycle_marker", kind="pattern", include_drafts=True)
        self.assertEqual({entry.status for entry in all_cards}, {"active", "draft", "deprecated"})
        context = core.context(self.root, "lifecycle_marker")
        self.assertIn("marker active", context)
        self.assertNotIn("marker draft", context)
        self.assertNotIn("marker deprecated", context)

    def test_budgeted_excerpt_retains_late_query_hit_and_exact_line_range(self):
        path = self.root / "source.py"
        lines = [f"# ordinary source line {i:02d} with padding" for i in range(79)]
        lines[66] = "def precise_query_marker(): pass"
        path.write_text("\n".join(lines), encoding="utf-8")
        core.index(self.root)
        pack = core.context(self.root, "precise_query_marker", budget=420)
        self.assertLessEqual(len(pack), 420)
        self.assertIn(lines[66], pack)
        cited = re.search(r"Source: source\.py:(\d+)-(\d+)\n", pack)
        self.assertIsNotNone(cited)
        first, end = int(cited.group(1)), int(cited.group(2))
        self.assertTrue(first <= 67 <= end)
        self.assertLess(end - first + 1, len(lines))
        self.assertIn("\n".join(lines[first - 1:end]), pack)

    def test_long_source_line_clips_around_matching_text(self):
        path = self.root / "long.py"
        path.write_text("a" * 3000 + "meaningful_token_here" + "b" * 1000, encoding="utf-8")
        core.index(self.root)
        pack = core.context(self.root, "meaningful_token_here", budget=320)
        self.assertIn("meaningful_token_here", pack.split("Source:", 1)[-1])
        self.assertIn("Source: long.py:1-1", pack)
        self.assertLessEqual(len(pack), 320)
        self.assertIn("[excerpt]", pack)

    def test_card_body_start_is_actual_source_line(self):
        path = self.root / ".ckb" / "knowledge" / "blank-lines.md"
        text = ("---\nkind: pattern\nstatus: active\ntitle: Body test\n"
                "summary: Citation\nscope: **\n---\n\n\nactual_body_line\n\n")
        path.write_text(text, encoding="utf-8")
        core.index(self.root)
        result = core.search(self.root, "actual_body_line", kind="pattern")[0]
        self.assertEqual((result.start_line, result.end_line, result.content), (10, 10, "actual_body_line"))
        self.assertIn(".ckb/knowledge/blank-lines.md:10-10", core.context(self.root, "actual_body_line"))

    def test_source_scan_skips_excluded_subtrees_and_scope_paths_are_normalized(self):
        ignored = self.root / "node_modules" / "nested"
        ignored.mkdir(parents=True)
        (ignored / "skip.py").write_text("never_index_this_marker", encoding="utf-8")
        hidden = self.root / ".private"
        hidden.mkdir()
        (hidden / "hidden.py").write_text("never_index_this_marker", encoding="utf-8")
        core.index(self.root)
        self.assertFalse(core.search(self.root, "never_index_this_marker"))
        self.assertTrue(core.search(self.root, "service errors", scope=r"src\service\auth.py"))
        with self.assertRaises(ValueError):
            core.context(self.root, "service errors", scope="../outside.py")

    def test_cli_refresh_uses_same_service_and_json_contract(self):
        (self.root / "fresh.py").write_text("def newly_indexed_marker(): pass\n", encoding="utf-8")
        args = ["--root", str(self.root)]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["context", "newly_indexed_marker", "--refresh"]), 0)
        self.assertIn("fresh.py:1-1", output.getvalue())
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["search", "newly_indexed_marker", "--json"]), 0)
        results = json.loads(output.getvalue())
        self.assertEqual(set(results[0]), set(vars(core.Entry("", "", "", "", "", "", "", 1, 1))))

    def test_invalid_configuration_has_actionable_validation_error(self):
        config = core.config_for(self.root)
        config["chunk_lines"] = True
        path = self.root / ".ckb" / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        self.assertIn("chunk_lines", core.validate(self.root)[0])
        with self.assertRaisesRegex(ValueError, "chunk_lines"):
            core.index(self.root)


if __name__ == "__main__":
    unittest.main()

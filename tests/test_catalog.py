"""Asset-catalog governance (anchors/pinned/usage/doctor) and audit-fix regressions."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from ckb import core
from ckb.cli import main
from ckb.storage import IndexStore


def write_card(root: Path, name: str, *, kind: str = "decision", status: str = "active",
               scope: str = "**", anchors: str | None = None, pinned: str | None = None,
               title: str | None = None, body: str = "Catalog body marker.") -> Path:
    lines = ["---", f"kind: {kind}", f"status: {status}", f"title: {title or name}",
             "summary: catalog test card", f"scope: {scope}"]
    if anchors is not None:
        lines.append(f"anchors: {anchors}")
    if pinned is not None:
        lines.append(f"pinned: {pinned}")
    lines += ["---", "", body, ""]
    path = root / ".ckb" / "knowledge" / f"{name}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


class AssetCatalogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        core.init(self.root)
        (self.root / "src").mkdir()
        (self.root / "src" / "auth.py").write_text(
            "def authenticate(user):\n    return user\n", encoding="utf-8")

    def test_anchor_tracks_target_change_and_acknowledgement(self):
        write_card(self.root, "auth-lesson", anchors="src/auth.py:authenticate")
        report = core.index(self.root)
        self.assertFalse(any("knowledge anchor" in w for w in report["warnings"]))
        health = core.knowledge_health(self.root)
        self.assertEqual(health["stale"], [])
        self.assertEqual(health["cards"]["anchored"], 1)

        (self.root / "src" / "auth.py").write_text(
            "def authenticate(user):\n    return user.strip()\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertTrue(any("is changed" in w for w in report["warnings"]))
        health = core.knowledge_health(self.root)
        self.assertEqual(health["stale"][0]["card"], ".ckb/knowledge/auth-lesson.md")
        self.assertEqual(health["stale"][0]["anchors"][0]["state"], "changed")

        # The changed flag is sticky until a human reviews the card.
        core.index(self.root)
        self.assertEqual(core.knowledge_health(self.root)["stale"][0]["anchors"][0]["state"], "changed")
        pack = core.task_context(self.root, "authenticate", scope="src/auth.py")
        self.assertIn("knowledge anchor", pack)

        self.assertTrue(core.acknowledge_card(self.root, ".ckb/knowledge/auth-lesson.md"))
        core.index(self.root)
        self.assertEqual(core.knowledge_health(self.root)["stale"], [])

    def test_anchor_missing_file_and_missing_symbol(self):
        write_card(self.root, "gone", anchors="src/auth.py:authenticate, src/missing.py")
        core.index(self.root)
        states = {a["anchor"]: a["state"] for a in core.knowledge_health(self.root)["stale"][0]["anchors"]}
        self.assertEqual(states["src/missing.py"], "missing_file")

        (self.root / "src" / "auth.py").write_text("def login(user):\n    return user\n", encoding="utf-8")
        core.index(self.root)
        states = {a["anchor"]: a["state"] for a in core.knowledge_health(self.root)["stale"][0]["anchors"]}
        self.assertEqual(states["src/auth.py:authenticate"], "missing_symbol")

        (self.root / "src" / "auth.py").unlink()
        core.index(self.root)
        states = {a["anchor"]: a["state"] for a in core.knowledge_health(self.root)["stale"][0]["anchors"]}
        self.assertEqual(states["src/auth.py:authenticate"], "missing_file")

    def test_anchor_rows_removed_when_card_deleted(self):
        write_card(self.root, "temp", anchors="src/auth.py")
        core.index(self.root)
        self.assertEqual(core.knowledge_health(self.root)["cards"]["anchored"], 1)
        (self.root / ".ckb" / "knowledge" / "temp.md").unlink()
        core.index(self.root)
        self.assertEqual(core.knowledge_health(self.root)["cards"]["anchored"], 0)

    def test_anchor_and_pinned_validation(self):
        for bad in ("src/*.py", "/abs/path.py", "src/auth.py:not an identifier",
                    "src/auth.py:", ",src/auth.py"):
            with self.subTest(bad=bad):
                text = (f"---\nkind: decision\nstatus: active\ntitle: T\nsummary: s\n"
                        f"scope: **\nanchors: {bad}\n---\n\nbody\n")
                with self.assertRaises(ValueError):
                    core.parse_card(text, "card.md")
        for kind, value in (("note", "true"), ("rule", "yes")):
            with self.subTest(kind=kind, value=value):
                text = (f"---\nkind: {kind}\nstatus: active\ntitle: T\nsummary: s\n"
                        f"scope: **\npinned: {value}\n---\n\nbody\n")
                with self.assertRaises(ValueError):
                    core.parse_card(text, "card.md")

    def test_pinned_rule_leads_pack_and_bypasses_rule_cap(self):
        for i in range(4):
            write_card(self.root, f"rule-{i}", kind="rule", title=f"Relevant rule {i}",
                       body=f"catalog_probe guidance number {i} for the task.")
        write_card(self.root, "pinned-rule", kind="rule", title="Pinned baseline",
                   pinned="true", body="Always apply the pinned baseline checklist.")
        core.index(self.root)
        pack = core.context(self.root, "catalog_probe", budget=8000, limit=8)
        self.assertIn("Pinned baseline", pack)
        self.assertLess(pack.index("Pinned baseline"), pack.index("Relevant rule"))
        # The ordinary cap (3) still applies to non-pinned rules.
        self.assertIn("Relevant rule 0", pack)
        self.assertNotIn("Relevant rule 3", pack)

    def test_usage_counters_accumulate_from_task_context(self):
        write_card(self.root, "used-card", kind="pattern", title="Usage probe",
                   body="usage_probe marker for tasks.")
        core.index(self.root)
        core.task_context(self.root, "usage_probe")
        core.task_context(self.root, "usage_probe")
        usage = {row["path"]: row for row in core.knowledge_health(self.root)["usage"]}
        self.assertEqual(usage[".ckb/knowledge/used-card.md"]["hits"], 2)
        self.assertTrue(usage[".ckb/knowledge/used-card.md"]["last_used"])

    def test_doctor_groups_same_scope_active_rules(self):
        write_card(self.root, "overlap-a", kind="rule", scope="src/**", title="A")
        write_card(self.root, "overlap-b", kind="rule", scope="src/**", title="B")
        write_card(self.root, "solo", kind="rule", scope="tests/**", title="C")
        core.index(self.root)
        groups = core.knowledge_health(self.root)["rule_overlap_groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["scope"], "src/**")
        self.assertEqual(len(groups[0]["cards"]), 2)

    def test_schema_v1_index_migrates_additively(self):
        (self.root / "legacy.py").write_text("legacy_catalog_marker\n", encoding="utf-8")
        core.index(self.root)
        db = sqlite3.connect(self.root / ".ckb" / "index.sqlite3")
        try:
            with db:
                db.execute("ALTER TABLE entries DROP COLUMN pinned")
                db.execute("DROP TABLE card_anchors")
                db.execute("DROP TABLE card_usage")
                db.execute("UPDATE index_metadata SET value='1' WHERE key='schema_version'")
        finally:
            db.close()
        self.assertTrue(core.search(self.root, "legacy_catalog_marker"))
        self.assertEqual(core.index(self.root)["changed"], 3)
        with IndexStore(self.root) as store:
            columns = {row[1] for row in store.connection.execute("PRAGMA table_info(entries)")}
        self.assertIn("pinned", columns)


class AuditFixTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        core.init(self.root)

    def test_short_query_term_boosts_ranking(self):
        (self.root / "with_short.py").write_text("AI 代码审查流程说明\n", encoding="utf-8")
        (self.root / "without_short.py").write_text("代码审查流程说明\n", encoding="utf-8")
        core.index(self.root)
        paths = [entry.path for entry in core.search(self.root, "AI 代码审查", limit=5)]
        self.assertIn("with_short.py", paths)
        self.assertIn("without_short.py", paths)
        self.assertLess(paths.index("with_short.py"), paths.index("without_short.py"))

    def test_candidate_window_caps_fts_rows(self):
        with IndexStore(self.root) as store, store.transaction():
            for n in range(20):
                path = f"window-{n}.py"
                store.replace_file(path, str(n), [core.Entry(
                    path, "code", "active", f"{path}:1", "", path, "window_probe marker", 1, 1)])
        with IndexStore(self.root) as store, store.snapshot():
            capped = list(store.candidates(["window_probe"], "window_probe", window=5))
            full = list(store.candidates(["window_probe"], "window_probe", window=0))
        self.assertEqual(len(capped), 5)
        self.assertEqual(len(full), 20)

    def test_cross_process_initial_refreshes_share_one_index(self):
        (self.root / "proc.py").write_text("def cross_process_marker(): pass\n", encoding="utf-8")
        cwd = str(Path(__file__).resolve().parents[1])
        command = [sys.executable, "-m", "ckb", "--root", str(self.root), "index"]
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
                     for _ in range(2)]
        outputs = [process.communicate(timeout=90) for process in processes]
        for process, (_out, err) in zip(processes, outputs):
            self.assertEqual(process.returncode, 0, err.decode("utf-8", "replace"))
        reports = [json.loads(out.decode("utf-8")) for out, _err in outputs]
        self.assertEqual(sorted(report["changed"] for report in reports), [0, 2])
        self.assertEqual({report["entries"] for report in reports}, {2})

    def test_oversize_source_is_reported_not_silent(self):
        config = core.config_for(self.root)
        config["max_file_bytes"] = 16
        (self.root / ".ckb" / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "big.py").write_text("x" * 100 + "\n", encoding="utf-8")
        report = core.index(self.root)
        self.assertTrue(any("big.py" in w and "max_file_bytes" in w for w in report["warnings"]))
        self.assertFalse(core.search(self.root, "xxxxxxxx"))

    def test_index_uses_wal_journal_mode(self):
        with IndexStore(self.root) as store:
            mode = store.connection.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(str(mode).lower(), "wal")

    def test_include_inactive_alias_returns_deprecated_cards(self):
        write_card(self.root, "old-card", kind="note", status="deprecated",
                   title="Deprecated probe", body="inactive_probe marker")
        core.index(self.root)
        output = StringIO()
        with redirect_stdout(output):
            code = main(["--root", str(self.root), "search", "inactive_probe", "--include-inactive", "--json"])
        self.assertEqual(code, 0)
        results = json.loads(output.getvalue())
        self.assertTrue(any(result["status"] == "deprecated" for result in results))

    def test_vacuum_reclaims_free_pages(self):
        (self.root / "filler.py").write_text("vacuum_probe_marker = 1\n", encoding="utf-8")
        core.index(self.root)
        (self.root / "filler.py").unlink()
        core.index(self.root)
        core.vacuum(self.root)
        with IndexStore(self.root) as store:
            free = store.connection.execute("PRAGMA freelist_count").fetchone()[0]
        self.assertEqual(free, 0)
        self.assertTrue(core.search(self.root, "Project coding conventions", include_drafts=True))


if __name__ == "__main__":
    unittest.main()
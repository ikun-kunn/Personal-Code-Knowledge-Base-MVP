"""Declared evidence graph semantics and freshness propagation."""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from ckb import core
from ckb.cli import main
from ckb.storage import IndexStore


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        core.init(self.root)
        self.write("src/__init__.py", "")
        self.write("src/service.py", "def prepare():\n    return 1\n\ndef other():\n    return 2\n")
        self.write("tests/test_service.py", "from src.service import prepare\n"
                   "class ServiceTest:\n    def test_prepare(self):\n        assert prepare() == 1\n")
        self.write("tests/test_candidate.py", "from src.service import prepare\n")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def card(self, name, *, kind="decision", status="active", scope="src/**", anchors="",
             depends_on="", tests="", pattern=""):
        lines = ["---", f"kind: {kind}", f"status: {status}", f"title: {name}", "summary: test evidence",
                 f"scope: {scope}"]
        for key, value in (("anchors", anchors), ("depends_on", depends_on), ("tests", tests)):
            if value:
                lines.append(f"{key}: {value}")
        if pattern:
            lines += ["language: python", "severity: error", f"pattern: {pattern}"]
        return self.write(f".ckb/knowledge/{name}.md", "\n".join(lines + ["---", "", "Evidence.", ""]))

    def path(self, name):
        return f".ckb/knowledge/{name}.md"

    def chain(self):
        self.card("design", anchors="src/service.py:prepare", tests="tests/test_service.py:ServiceTest.test_prepare")
        self.card("rule", kind="rule", scope="other/**", depends_on=self.path("design"),
                  tests="tests/test_service.py", pattern="print($$$ARGS)")
        self.card("incident", kind="incident", scope="elsewhere/**", depends_on=self.path("rule"))

    def test_symbol_to_knowledge_to_rule_and_tests(self):
        self.chain()
        report = core.knowledge_evidence(self.root, "src/service.py", symbol="prepare")
        self.assertEqual(report["target"]["state"], "resolved")
        self.assertEqual(report["target"]["definitions"][0]["start_line"], 1)
        self.assertEqual([(item["path"], item["depth"]) for item in report["affected_cards"]],
                         [(self.path("design"), 1), (self.path("rule"), 2), (self.path("incident"), 3)])
        self.assertEqual([link["relation"] for link in report["affected_cards"][-1]["chain"]],
                         ["anchor", "depends_on", "depends_on"])
        edges = report["edges"]
        anchor = next(edge for edge in edges if edge["relation"] == "anchor")
        self.assertEqual(anchor["source_path"], self.path("design"))
        self.assertEqual(anchor["source_line"], 7)
        rule = next(node for node in report["nodes"] if node["kind"] == "rule_check")
        self.assertEqual(rule["pattern"], "print($$$ARGS)")
        self.assertEqual(rule["verification"], "declared_not_executed")
        tests = report["declared_tests"]
        self.assertEqual(len(tests), 2)
        self.assertTrue(all(test["verification"] == "declared_not_executed" for test in tests))
        self.assertEqual(tests[0]["source_line"], 8)
        candidates = report["candidate_tests"]["items"]
        self.assertIn("tests/test_candidate.py", {item["path"] for item in candidates})
        self.assertTrue(all(item["verification"] == "candidate_not_executed" for item in candidates))
        self.assertEqual(report["issues"], [])
        self.assertFalse(report["coverage"]["test_execution_verified"])

    def test_symbol_specific_queries_keep_file_anchors_but_not_unrelated_symbols(self):
        self.chain()
        self.card("file-knowledge", anchors="src/service.py")
        report = core.knowledge_evidence(self.root, "src/service.py", symbol="other", include_static=False)
        self.assertEqual([item["path"] for item in report["affected_cards"]], [self.path("file-knowledge")])
        self.assertIn(self.path("design"), {item["path"] for item in report["scope_matches"]})
        self.assertTrue(report["candidate_tests"]["disabled"])
        file = core.knowledge_evidence(self.root, "src/service.py", include_static=False)
        self.assertEqual(file["affected_total"], 4)
        self.assertTrue(any(edge["relation"] == "symbol_location" for edge in file["edges"]))

    def test_transitive_review_hints_clear_only_when_upstream_reviewed(self):
        self.chain()
        core.index(self.root)
        self.write("src/service.py", "def prepare():\n    return 3\n\ndef other():\n    return 2\n")
        core.index(self.root)
        stale = {item["card"]: item["anchors"] for item in core.knowledge_health(self.root)["stale"]}
        self.assertEqual(stale[self.path("design")][0]["state"], "changed")
        self.assertIn("dependency_stale", {item["state"] for item in stale[self.path("rule")]})
        self.assertIn("dependency_stale", {item["state"] for item in stale[self.path("incident")]})
        core.acknowledge_card(self.root, self.path("rule"))
        core.index(self.root)
        self.assertTrue(any(item["card"] == self.path("rule") for item in core.knowledge_health(self.root)["stale"]))
        core.acknowledge_card(self.root, self.path("design"))
        core.index(self.root)
        self.assertEqual(core.knowledge_health(self.root)["stale"], [])

    def test_declared_test_changes_are_freshness_evidence(self):
        self.chain()
        core.index(self.root)
        self.write("tests/test_service.py", "from src.service import prepare\n"
                   "class ServiceTest:\n    def test_prepare(self):\n        assert prepare() > 0\n")
        report = core.knowledge_evidence(self.root, "tests/test_service.py", symbol="ServiceTest.test_prepare")
        self.assertEqual(report["affected_total"], 3)
        self.assertIn("changed", {item["freshness"] for item in report["declared_tests"]})

    def test_inactive_missing_and_ambiguous_targets_do_not_appear_resolved(self):
        self.card("draft", status="draft", anchors="src/service.py:prepare")
        self.card("active", depends_on=self.path("draft") + ", " + self.path("missing"),
                  anchors="src/service.py:prepare", tests="tests/unknown.py")
        self.write("src/service.py", "def prepare(): pass\ndef prepare(): pass\n")
        report = core.knowledge_evidence(self.root, "src/service.py", symbol="prepare", include_static=False)
        self.assertEqual(report["target"]["state"], "ambiguous")
        self.assertEqual(len(report["target"]["definitions"]), 2)
        self.assertEqual([item["path"] for item in report["affected_cards"]], [self.path("active")])
        self.assertTrue({"ambiguous_symbol", "inactive_card", "missing_file"} <=
                        {item["freshness"] for item in report["issues"]})
        inactive = core.knowledge_evidence(self.root, "src/service.py", symbol="prepare", include_inactive=True)
        self.assertIn(self.path("draft"), {item["path"] for item in inactive["affected_cards"]})
        dangling = core.knowledge_evidence(self.root, self.path("missing"), include_static=False)
        self.assertEqual(dangling["target"]["state"], "unindexed")
        self.assertEqual(dangling["affected_cards"][0]["path"], self.path("active"))

    def test_parse_failure_is_unavailable_not_missing_symbol(self):
        self.card("design", anchors="src/service.py:prepare")
        self.write("src/service.py", "def prepare(\n")
        report = core.knowledge_evidence(self.root, "src/service.py", symbol="prepare", include_static=False)
        self.assertEqual(report["target"]["state"], "unavailable")
        self.assertEqual(report["issues"][0]["freshness"], "unavailable_symbol")

    def test_cycles_and_output_limits(self):
        self.card("a", anchors="src/service.py:prepare", depends_on=self.path("b"))
        self.card("b", depends_on=self.path("a"))
        self.card("c", depends_on=self.path("b"))
        report = core.knowledge_evidence(self.root, "src/service.py", symbol="prepare", include_static=False)
        self.assertEqual(report["affected_total"], 3)
        self.assertEqual(report["dependency_cycles"], [[self.path("a"), self.path("b")]])
        shallow = core.knowledge_evidence(self.root, "src/service.py", depth=1, include_static=False)
        self.assertTrue(shallow["depth_limited"])
        self.assertEqual(shallow["affected_total"], 1)
        bounded = core.knowledge_evidence(self.root, "src/service.py", limit=1, include_static=False)
        self.assertTrue(bounded["result_limited"])
        self.assertEqual(len(bounded["affected_cards"]), 1)

    def test_card_changes_deletion_and_derived_table_recovery(self):
        self.chain()
        core.index(self.root)
        with IndexStore(self.root) as store, store.transaction():
            store.connection.execute("DROP TABLE card_evidence")
        report = core.knowledge_evidence(self.root, "src/service.py", include_static=False)
        self.assertEqual(report["affected_total"], 3)
        (self.root / self.path("rule")).unlink()
        report = core.knowledge_evidence(self.root, "src/service.py", include_static=False)
        self.assertEqual(report["affected_total"], 1)
        self.assertFalse(any(node.get("path") == self.path("rule") for node in report["nodes"]))
        missing = core.knowledge_evidence(self.root, self.path("rule"), include_static=False)
        self.assertEqual(missing["affected_cards"][0]["path"], self.path("incident"))
        self.assertEqual(missing["issues"][0]["freshness"], "missing_file")

    def test_metadata_validation_and_cli_json(self):
        base = "---\nkind: decision\nstatus: active\ntitle: T\nsummary: S\nscope: **\n"
        for field in ("depends_on: src/service.py", "depends_on: .ckb/knowledge/*.md",
                      "depends_on: .ckb/knowledge/self.md", "tests: tests/*.py", "tests: .ckb/knowledge/other.md"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                core.parse_card(base + field + "\n---\n", self.path("self"))
        self.chain()
        output = StringIO()
        with redirect_stdout(output):
            code = main(["--root", str(self.root), "evidence", "src/service.py", "--symbol", "prepare", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["affected_total"], 3)


if __name__ == "__main__":
    unittest.main()

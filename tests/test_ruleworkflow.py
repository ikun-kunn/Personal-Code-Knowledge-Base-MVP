"""Rule fixture verification and explicit incident promotion tests."""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.cli import main
from ckb.language_structure import parser_signature
from ckb.rulecases import load_cases
from ckb.storage import IndexStore


class RuleWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        core.init(self.root)
        self.write("src.py", "def value():\n    return 1\n")
        self.write("tests/test_value.py", "import unittest\nclass ValueTest(unittest.TestCase):\n    def test_value(self):\n        self.assertTrue(True)\n")
        self.suite = ".ckb/rule-cases/no-print.json"
        self.rule = ".ckb/knowledge/no-print.md"
        self.incident = ".ckb/knowledge/old-incident.md"

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def cases(self, *, positive=1, negative_source="value = 1\n"):
        items = [{"name": "violating", "source": "print('fixture_marker_abc')\n", "expect": positive},
                 {"name": "compliant", "source": negative_source, "expect": 0}]
        self.write(self.suite, json.dumps({"version": 1, "cases": items}))

    def card(self, *, status="active", cases=True):
        field = f"cases: {self.suite}\n" if cases else ""
        self.write(self.rule, f"---\nkind: rule\nstatus: {status}\ntitle: No print\nsummary: Use logging\n"
                   f"scope: src.py\nlanguage: python\nseverity: error\npattern: print($$$ARGS)\n{field}---\n\nRule.\n")

    def incident_card(self, *, evidence=True):
        extra = "anchors: src.py:value\ntests: tests/test_value.py:ValueTest.test_value\n" if evidence else ""
        self.write(self.incident, f"---\nkind: incident\nstatus: active\ntitle: Logging lesson\nsummary: Avoid print\n"
                   f"scope: src.py\n{extra}---\n\nReviewed incident.\n")

    def proposal(self):
        return core.propose_rule(self.root, self.incident, title="No print", summary="Use logging", language="python",
                                 pattern="print($$$ARGS)", cases=self.suite, rationale="Keep output in the adapter.")

    def test_schema_rejects_missing_polarity_wrong_variant_traversal_and_duplicate_names(self):
        self.cases()
        valid = json.loads((self.root / self.suite).read_text(encoding="utf-8"))
        for value in [
            {"version": 1, "cases": [dict(valid["cases"][0]), {**valid["cases"][1], "expect": 1}]},
            {"version": 1, "cases": [valid["cases"][0], {**valid["cases"][1], "name": "violating"}]},
            {"version": 1, "cases": [valid["cases"][0], {**valid["cases"][1], "variant": "vue"}]},
            {"version": 1, "cases": [valid["cases"][0], {**valid["cases"][1], "expect": False}]},
        ]:
            self.write(self.suite, json.dumps(value))
            with self.assertRaises(ValueError):
                load_cases(self.root, self.suite, "python")
        with self.assertRaises(ValueError):
            load_cases(self.root, "../bad.json", "python")
        self.write(self.suite, '{"version":1,"version":1,"cases":[]}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            load_cases(self.root, self.suite, "python")

    def test_case_metadata_is_validated_and_indexed_without_source_retrieval(self):
        self.cases()
        self.card()
        self.assertEqual(core.validate(self.root), [])
        core.index(self.root)
        with IndexStore(self.root) as store, store.snapshot():
            self.assertIsNotNone(store.file_digest(self.suite))
        self.assertFalse(any(item.path == self.suite for item in core.search(self.root, "fixture_marker_abc")))
        graph = core.knowledge_evidence(self.root, self.suite, include_static=False)
        self.assertEqual(graph["affected_cards"][0]["path"], self.rule)
        self.assertEqual(graph["declared_tests"][0]["test_kind"], "rule_cases")
        self.assertEqual(graph["declared_tests"][0]["verification"], "declared_not_executed")
        (self.root / self.suite).unlink()
        self.assertTrue(any("case suite is missing" in error for error in core.validate(self.root)))

    def test_missing_optional_matcher_reports_incomplete_and_strict_missing_fixture_fails(self):
        self.card(cases=False)
        strict = core.test_rule_cases(self.root, require_cases=True)
        self.assertEqual(strict["status"], "incomplete")
        self.assertFalse(strict["passed"])
        self.cases()
        self.card()
        with patch("ckb.lint.lint_available", return_value=False):
            report = core.test_rule_cases(self.root)
        self.assertEqual(report["status"], "incomplete")
        self.assertIn("[lint]", report["rules"][0]["reason"])

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_match_counts_and_gate_and_cli(self):
        self.cases()
        self.card()
        report = core.test_rule_cases(self.root, require_cases=True)
        self.assertTrue(report["passed"])
        self.assertEqual([item["actual"] for item in report["rules"][0]["cases"]], [1, 0])
        lint = core.lint_rules(self.root)
        self.assertTrue(lint["passed"])
        self.assertTrue(lint["rule_case_reports"][0]["passed"])
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--root", str(self.root), "rule", "test", "--require-cases", "--json"]), 0)
        self.assertTrue(json.loads(output.getvalue())["passed"])

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_failing_cases_prevent_active_rule_from_clean_gate(self):
        self.cases(positive=2)
        self.card()
        report = core.test_rule_cases(self.root)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["rules"][0]["cases"][0]["actual"], 1)
        lint = core.lint_rules(self.root)
        self.assertFalse(lint["passed"])
        self.assertFalse(lint["complete"])
        self.assertEqual(lint["errors"][0]["stage"], "rule_cases")

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_malformed_negative_fixture_is_not_a_pass(self):
        self.cases(negative_source="def bad(\n")
        self.card()
        report = core.test_rule_cases(self.root)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["rules"][0]["cases"][1]["status"], "incomplete")
        self.assertIsNone(report["rules"][0]["cases"][1]["actual"])

    @unittest.skipUnless(core.lint_available() and parser_signature()["tsx"].endswith(":available"), "TSX extras unavailable")
    def test_tsx_cases_use_own_grammar(self):
        self.write(self.suite, json.dumps({"version": 1, "cases": [
            {"name": "span", "source": "const el = <span>Hello</span>;", "expect": 1, "variant": "tsx"},
            {"name": "div", "source": "const el = <div/>;", "expect": 0, "variant": "tsx"}]}))
        self.write(self.rule, f"---\nkind: rule\nstatus: draft\ntitle: No span\nsummary: UI rule\n"
                   f"scope: **/*.tsx\nlanguage: typescript\npattern: <span>Hello</span>\ncases: {self.suite}\n---\n")
        report = core.test_rule_cases(self.root, card=self.rule)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["rules"][0]["variants"], ["tsx"])

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_promotion_workflow_is_explicit_and_draft_inert(self):
        self.incident_card()
        self.cases()
        proposed = self.proposal()
        self.assertEqual(proposed["card_path"], self.rule)
        self.assertEqual(proposed["status"], "draft")
        self.assertEqual(core.lint_rules(self.root)["rules"], 0)
        self.assertEqual(core.test_rule_cases(self.root)["status"], "not_applicable")
        self.assertTrue(core.test_rule_cases(self.root, card=self.rule)["passed"])
        review = core.rule_readiness(self.root, self.rule)
        self.assertTrue(review["ready"], review["issues"])
        self.assertEqual(review["declared_regression_tests"][0]["verification"], "declared_not_executed")
        self.assertIn(self.incident, review["evidence_sha256"])
        with self.assertRaisesRegex(ValueError, "approval"):
            core.promote_rule(self.root, self.rule)
        self.assertIn("status: draft", (self.root / self.rule).read_text(encoding="utf-8"))
        result = core.promote_rule(self.root, self.rule, approve=True)
        self.assertTrue(result["promoted"], result["issues"])
        card = core.parse_card((self.root / self.rule).read_text(encoding="utf-8"), self.rule)
        self.assertEqual(card["status"], "active")
        self.assertEqual(card["depends_on"], [self.incident])
        self.assertTrue(core.lint_rules(self.root)["passed"])

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_promotion_checks_live_code_before_enabling(self):
        self.write("src.py", "def value():\n    print('hello')\n    return 1\n")
        self.incident_card()
        self.cases()
        self.proposal()
        report = core.promote_rule(self.root, self.rule, approve=True)
        self.assertFalse(report["promoted"])
        self.assertIn("preview", {item["stage"] for item in report["issues"]})
        self.assertEqual(report["preview"]["total_findings"], 1)
        self.assertIn("status: draft", (self.root / self.rule).read_text(encoding="utf-8"))

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_promotion_rejects_missing_incident_evidence_and_failing_cases(self):
        self.incident_card(evidence=False)
        self.cases(positive=2)
        self.proposal()
        report = core.rule_readiness(self.root, self.rule)
        self.assertFalse(report["ready"])
        self.assertTrue({"provenance", "cases"} <= {item["stage"] for item in report["issues"]})

    @unittest.skipUnless(core.lint_available(), "lint extra not installed")
    def test_changed_incident_and_case_suite_require_review(self):
        self.incident_card()
        self.cases()
        self.proposal()
        self.assertTrue(core.rule_readiness(self.root, self.rule)["ready"])
        self.write("src.py", "def value():\n    return 2\n")
        self.cases(negative_source="value = 3\n")
        report = core.rule_readiness(self.root, self.rule)
        self.assertFalse(report["ready"])
        self.assertEqual({row["card"] for row in report["stale"]}, {self.rule, self.incident})
        self.assertTrue(report["case_report"]["passed"])


if __name__ == "__main__":
    unittest.main()

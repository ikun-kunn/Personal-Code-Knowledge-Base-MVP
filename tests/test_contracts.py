"""Change contract tests use independent temporary Git worktrees."""

import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ckb import core
from ckb.cli import main


@unittest.skipUnless(shutil.which("git"), "Change contracts require Git")
class ChangeContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        core.init(self.root)
        self.write(".gitignore", ".ckb/index.sqlite3*\n.ckb/contracts/\n__pycache__/\nignored/\n")
        self.write("src/__init__.py", "")
        self.write("src/a.py", "def value():\n    return 1\n")
        self.write("src/other.py", "x = 1\n")
        self.write("tests/test_a.py", "import unittest\nfrom src.a import value\n"
                   "class ValueTest(unittest.TestCase):\n    def test_value(self):\n        self.assertGreater(value(), 0)\n")
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True, capture_output=True)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def card(self, name, *, kind="decision", anchors="", pattern=""):
        extra = f"anchors: {anchors}\n" if anchors else ""
        if pattern:
            extra += f"language: python\nseverity: error\npattern: {pattern}\n"
        return self.write(f".ckb/knowledge/{name}.md", f"---\nkind: {kind}\nstatus: active\n"
                          f"title: {name}\nsummary: test knowledge\nscope: src/**\n{extra}---\n\n"
                          "Evidence and convention.\n")

    def begin(self, *scopes, profile="none"):
        return core.begin_contract(self.root, "Update value function", scopes=list(scopes or ("src/a.py",)),
                                   test_profile=profile)

    def change_value(self):
        self.write("src/a.py", "def value():\n    return 2\n")

    def test_dirty_baseline_and_persisted_immutable_receipts(self):
        # This pre-existing change must never be attributed to the new task.
        self.write("src/other.py", "x = 3\n")
        self.card("design")
        contract = self.begin()
        baseline_path = self.root / contract["receipt_path"]
        baseline = baseline_path.read_bytes()
        self.assertNotIn("baseline_files", contract)
        self.assertIn(".ckb/knowledge/design.md", {item["path"] for item in contract["applicable_knowledge"]})
        self.assertIn("tests/test_a.py", contract["impact"]["test_candidates"])
        self.assertLessEqual(len(contract["context"]), contract["budget"])
        self.assertEqual(core.show_contract(self.root, contract["id"]), contract)
        self.change_value()
        result = core.verify_contract(self.root, contract["id"])
        self.assertTrue(result["passed"], result["checks"])
        self.assertEqual(result["changed_count"], 1)
        self.assertEqual(result["changes"][0]["path"], "src/a.py")
        self.assertEqual(result["checks"]["tests"]["status"], "not_required")
        self.assertEqual(result["checks"]["structure"]["status"], "passed")
        self.assertTrue((self.root / result["receipt_path"]).is_file())
        again = core.verify_contract(self.root, contract["id"])
        self.assertTrue(again["passed"])
        self.assertNotEqual(again["receipt_path"], result["receipt_path"])
        self.assertEqual(baseline_path.read_bytes(), baseline)

    def test_added_and_deleted_paths_and_directory_scope(self):
        contract = self.begin("src")
        (self.root / "src/other.py").unlink()
        self.write("src/new.py", "y = 1\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertTrue(result["passed"], result["checks"])
        self.assertEqual({item["path"]: item["kind"] for item in result["changes"]},
                         {"src/new.py": "added", "src/other.py": "deleted"})
        self.assertIn("src/other.py", result["impact"]["deleted_targets"])

    def test_out_of_scope_untracked_non_source_change_fails(self):
        contract = self.begin()
        self.change_value()
        self.write("notes.txt", "unplanned notes\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"]["scope"]["unexpected_paths"], ["notes.txt"])

    def test_no_changes_is_incomplete_and_ignored_files_are_excluded(self):
        contract = self.begin()
        self.write("ignored/generated.txt", "generated\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["changed_count"], 0)

    def test_governing_rule_drift_requires_review_even_in_scope(self):
        path = self.card("convention", kind="rule")
        contract = self.begin("src/a.py", ".ckb/knowledge/**")
        self.change_value()
        path.write_text(path.read_text(encoding="utf-8") + "New convention.\n", encoding="utf-8")
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "review_required")
        self.assertEqual(result["checks"]["governance"]["changed_policy_paths"], [".ckb/knowledge/convention.md"])

    @unittest.skipUnless(core.lint_available(), "lint extra is not installed")
    def test_active_rule_suite_drift_is_governance_change_even_if_ignored(self):
        suite = ".ckb/rule-cases/policy.json"
        ignore = self.root / ".gitignore"
        ignore.write_text(ignore.read_text(encoding="utf-8") + ".ckb/rule-cases/\n", encoding="utf-8")
        def write_suite(clean):
            self.write(suite, json.dumps({"version": 1, "cases": [
                {"name": "violation", "source": "print('hi')", "expect": 1},
                {"name": "clean", "source": clean, "expect": 0}]}))
        write_suite("x = 1")
        self.write(".ckb/knowledge/policy.md", "---\nkind: rule\nstatus: active\ntitle: No print\n"
                   "summary: Use logging\nscope: src/**\nlanguage: python\npattern: print($$$ARGS)\n"
                   f"cases: {suite}\n---\n\nRule.\n")
        contract = self.begin(suite)
        write_suite("x = 2")
        report = core.verify_contract(self.root, contract["id"])
        self.assertEqual(report["status"], "review_required", report["checks"])
        self.assertEqual(report["checks"]["governance"]["changed_policy_paths"], [suite])
        self.assertEqual(report["checks"]["rules"]["status"], "passed")

    def test_stale_knowledge_requires_review(self):
        self.card("design", anchors="src/a.py:value")
        contract = self.begin()
        self.change_value()
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "review_required")
        self.assertEqual(result["checks"]["knowledge"]["stale"][0]["card"], ".ckb/knowledge/design.md")
        self.assertTrue(core.acknowledge_card(self.root, ".ckb/knowledge/design.md"))
        self.assertTrue(core.verify_contract(self.root, contract["id"])["passed"])

    def test_contract_carries_transitive_knowledge_and_declared_tests(self):
        self.card("design", anchors="src/a.py:value")
        self.write(".ckb/knowledge/dependent.md", "---\nkind: rule\nstatus: active\ntitle: Dependent\n"
                   "summary: A rule based on the design\nscope: unrelated/**\n"
                   "depends_on: .ckb/knowledge/design.md\ntests: tests/test_a.py:ValueTest.test_value\n---\n\nRule.\n")
        contract = self.begin()
        self.assertIn(".ckb/knowledge/dependent.md", contract["knowledge_evidence"]["affected_cards"])
        self.assertEqual(contract["knowledge_evidence"]["declared_tests"][0]["verification"], "declared_not_executed")
        self.change_value()
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "review_required")
        knowledge = result["checks"]["knowledge"]
        self.assertIn(".ckb/knowledge/dependent.md", knowledge["relevant_cards"])
        self.assertIn(".ckb/knowledge/dependent.md", {row["card"] for row in knowledge["stale"]})
        self.assertEqual(knowledge["declared_tests"][0]["target_path"], "tests/test_a.py")
        self.assertEqual(result["checks"]["tests"]["status"], "not_required")

    def test_contract_ignores_unrelated_symbol_edits_for_freshness(self):
        self.write("src/a.py", "def value():\n    return 1\n\ndef other():\n    return 2\n")
        self.card("design", anchors="src/a.py:value")
        contract = self.begin()
        self.write("src/a.py", "def value():\n    return 1\n\ndef other():\n    return 3\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertTrue(result["passed"], result["checks"])
        self.assertEqual(result["checks"]["knowledge"]["stale"], [])

    @unittest.skipUnless(core.lint_available(), "lint extra is not installed")
    def test_structure_rule_violation_is_a_failed_check(self):
        self.card("no-print", kind="rule", pattern="print($$$ARGS)")
        contract = self.begin()
        self.write("src/a.py", "def value():\n    print('hello')\n    return 2\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"]["rules"]["status"], "failed")
        finding = result["checks"]["rules"]["report"]["findings"][0]
        self.assertEqual(finding["path"], "src/a.py")
        self.assertEqual(finding["rule_path"], ".ckb/knowledge/no-print.md")

    def test_missing_lint_extra_does_not_pass_executable_contract(self):
        self.card("no-print", kind="rule", pattern="print($$$ARGS)")
        contract = self.begin()
        self.change_value()
        with patch("ckb.contracts.lint_available", return_value=False):
            result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("[lint]", result["checks"]["rules"]["reason"])

    def test_missing_structure_is_not_certified(self):
        contract = self.begin()
        self.write("src/a.py", "def value(\n")
        result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["checks"]["structure"]["issues"][0]["path"], "src/a.py")

    def test_required_test_profile_and_explicit_successful_run(self):
        contract = self.begin(profile="python-unittest")
        self.change_value()
        report = core.verify_contract(self.root, contract["id"])
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["checks"]["tests"]["status"], "incomplete")
        result = core.verify_contract(self.root, contract["id"], run_tests=True)
        self.assertTrue(result["passed"], result["checks"])
        self.assertEqual(result["checks"]["tests"]["tests_run"], 1)
        self.assertEqual(len(result["checks"]["tests"]["output_sha256"]), 64)

    def test_failed_test_profile_fails(self):
        self.write("tests/test_a.py", "import unittest\nfrom src.a import value\n"
                   "class ValueTest(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(value(), 1)\n")
        contract = self.begin(profile="python-unittest")
        self.change_value()
        result = core.verify_contract(self.root, contract["id"], run_tests=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"]["tests"]["status"], "failed")

    def test_zero_tests_are_not_a_pass(self):
        self.write("tests/test_a.py", "# no tests\n")
        contract = self.begin(profile="python-unittest")
        self.change_value()
        result = core.verify_contract(self.root, contract["id"], run_tests=True)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["checks"]["tests"]["tests_run"], 0)

    def test_only_skipped_tests_are_not_a_pass(self):
        self.write("tests/test_a.py", "import unittest\n"
                   "class ValueTest(unittest.TestCase):\n    @unittest.skip('fixture')\n"
                   "    def test_value(self):\n        pass\n")
        contract = self.begin(profile="python-unittest")
        self.change_value()
        result = core.verify_contract(self.root, contract["id"], run_tests=True)
        self.assertEqual(result["status"], "incomplete", result["checks"])
        self.assertEqual(result["checks"]["tests"]["tests_skipped"], 1)

    def test_project_changed_during_verification_is_incomplete(self):
        contract = self.begin()
        self.change_value()

        def observed_change(*args):
            self.write("src/other.py", "x = 4\n")
            return {"status": "not_required"}

        with patch("ckb.contracts._test_evidence", side_effect=observed_change):
            result = core.verify_contract(self.root, contract["id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["complete"])
        self.assertEqual(result["checks"]["snapshot"]["status"], "incomplete")

    def test_invalid_or_modified_contract_is_rejected(self):
        contract = self.begin()
        with self.assertRaisesRegex(ValueError, "valid contract ID"):
            core.show_contract(self.root, "../other")
        path = self.root / contract["receipt_path"]
        value = json.loads(path.read_text(encoding="utf-8"))
        value["task"] = "edited unexpectedly"
        path.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "modified change contract"):
            core.verify_contract(self.root, contract["id"])

    def test_cli_json_workflow_and_exit_code(self):
        args = ["--root", str(self.root), "contract"]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["begin", "Update value", "--scope", "src/a.py", "--json"]), 0)
        contract = json.loads(output.getvalue())
        self.change_value()
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["verify", contract["id"], "--json"]), 0)
        self.assertTrue(json.loads(output.getvalue())["passed"])
        self.write("extra.txt", "unplanned\n")
        with redirect_stdout(StringIO()):
            self.assertEqual(main(args + ["verify", contract["id"], "--json"]), 1)


if __name__ == "__main__":
    unittest.main()

"""Executable rule cards (O8): structural validation, ast-grep execution, governance, degradation."""

import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from ckb import core
from ckb.cli import main
from ckb.lint import validate_pattern

LINT_READY = importlib.util.find_spec("ast_grep_py") is not None


def write_rule(root: Path, name: str, *, status: str = "active", scope: str = "src/**",
               language: str = "python", pattern: str = "print($$$ARGS)", severity: str = "error") -> Path:
    text = (f"---\nkind: rule\nstatus: {status}\ntitle: {name}\nsummary: executable rule\n"
            f"scope: {scope}\nlanguage: {language}\nseverity: {severity}\npattern: {pattern}\n---\n\n"
            "Do not use this construct.\n")
    path = root / ".ckb" / "knowledge" / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return path


class PatternValidationTests(unittest.TestCase):
    """Structural front-matter checks run with or without the lint extra."""

    def card(self, extra: str) -> str:
        return f"---\nkind: rule\nstatus: active\ntitle: T\nsummary: s\nscope: **\n{extra}\n---\n\nbody\n"

    def test_pattern_requires_rule_kind(self):
        text = ("---\nkind: note\nstatus: active\ntitle: T\nsummary: s\nscope: **\n"
                "language: python\npattern: print($$$A)\n---\n\nbody\n")
        with self.assertRaisesRegex(ValueError, "pattern"):
            core.parse_card(text, "card.md")

    def test_pattern_requires_supported_language(self):
        with self.assertRaisesRegex(ValueError, "language"):
            core.parse_card(self.card("pattern: print($$$A)"), "card.md")
        with self.assertRaisesRegex(ValueError, "language"):
            core.parse_card(self.card("language: vue\npattern: print($$$A)"), "card.md")

    def test_unbalanced_pattern_rejected(self):
        with self.assertRaisesRegex(ValueError, "unbalanced"):
            core.parse_card(self.card("language: python\npattern: print($$$"), "card.md")

    def test_bracket_inside_string_literal_allowed(self):
        meta = core.parse_card(self.card('language: python\npattern: print(")")'), "card.md")
        self.assertEqual(meta["pattern"], 'print(")")')

    def test_literal_escapes_and_language_specific_syntax(self):
        for language, pattern in [
            ("python", r'''print("escaped \" quote )")'''),
            ("python", '''print("""a ] bracket""")'''),
            ("javascript", "console.log(`a ) bracket`)"),
            ("javascript", r"/\(/.test($A)"),
            ("typescript", "<span>)</span>"),
            ("java", 'System.out.println(")") /* ] */'),
        ]:
            with self.subTest(language=language, pattern=pattern):
                meta = core.parse_card(self.card(f"language: {language}\npattern: {pattern}"), "card.md")
                self.assertEqual(meta["pattern"], pattern)

    def test_pattern_line_uses_actual_front_matter_key(self):
        meta = core.parse_card(self.card("language: python\n  pattern : print($$$A)"), "card.md")
        self.assertEqual(meta["pattern_line"], 8)

    def test_bad_severity_rejected(self):
        with self.assertRaisesRegex(ValueError, "severity"):
            core.parse_card(self.card("language: python\npattern: print($$$A)\nseverity: fatal"), "card.md")

    def test_valid_pattern_card_parses(self):
        meta = core.parse_card(self.card("language: python\npattern: print($$$A)\nseverity: warning"), "card.md")
        self.assertEqual(meta["pattern"], "print($$$A)")
        self.assertEqual(meta["language"], "python")


class DegradationTests(unittest.TestCase):
    def test_unavailable_lint_gives_install_guidance(self):
        with patch("ckb.lint.lint_available", return_value=False):
            with self.assertRaisesRegex(ValueError, "lint"):
                core.lint_rules(Path("."))

    def test_validate_pattern_skips_when_unavailable(self):
        with patch("ckb.lint.lint_available", return_value=False):
            self.assertIsNone(validate_pattern("$$$", "python"))


@unittest.skipUnless(LINT_READY, "lint extra (ast-grep-py) is not installed")
class LintExecutionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        core.init(self.root)
        (self.root / "src").mkdir()

    def test_violation_carries_dual_evidence(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "bad.py").write_text("print('x')\n", encoding="utf-8")
        report = core.lint_rules(self.root)
        self.assertEqual(report["finding_count"], 1)
        finding = report["findings"][0]
        self.assertEqual(finding["path"], "src/bad.py")
        self.assertEqual(finding["rule_path"], ".ckb/knowledge/no-print.md")
        self.assertGreater(finding["rule_line"], 0)
        self.assertEqual(finding["pattern"], "print($$$ARGS)")
        self.assertEqual(finding["severity"], "error")
        self.assertEqual(finding["start_line"], 1)
        self.assertIn("print", finding["text"])
        self.assertTrue(report["complete"])
        self.assertFalse(report["passed"])

    def test_compliant_code_zero_false_positive(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "good.py").write_text("import os\nx = 1\n", encoding="utf-8")
        report = core.lint_rules(self.root)
        self.assertEqual(report["finding_count"], 0)
        self.assertEqual(report["files_scanned"], 1)
        self.assertTrue(report["complete"])
        self.assertTrue(report["passed"])
        self.assertEqual(report["errors"], [])

    def test_invalid_source_is_incomplete_not_a_clean_scan(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "broken.py").write_text("def example(\n", encoding="utf-8")
        (self.root / "src" / "good.py").write_text("x = 1\n", encoding="utf-8")
        report = core.lint_rules(self.root)
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["files_scanned"], 1)
        self.assertEqual(report["skipped_files"], 1)
        self.assertEqual(report["errors"][0]["stage"], "parse")
        self.assertEqual(report["errors"][0]["path"], "src/broken.py")

    def test_foreign_recovered_errors_and_missing_tokens_are_incomplete(self):
        fixtures = [
            ("js", "javascript", "console.log($$$ARGS)", "function broken(", "const x = 1;"),
            ("tsx", "typescript", "console.log($$$ARGS)", "function broken() { return 1;", "const el = <div/>;"),
            ("java", "java", "System.out.println($$$ARGS)", "class Broken { void f() {}", "class Good {}"),
        ]
        for extension, lang, pattern, invalid, valid in fixtures:
            with self.subTest(extension=extension):
                folder = self.root / "src" / extension
                folder.mkdir()
                write_rule(self.root, f"rule-{extension}", scope=f"src/{extension}/**", language=lang, pattern=pattern)
                (folder / f"broken.{extension}").write_text(invalid, encoding="utf-8")
                (folder / f"good.{extension}").write_text(valid, encoding="utf-8")
                (folder / f"empty.{extension}").write_text("", encoding="utf-8")
                report = core.lint_rules(self.root, scope=f"src/{extension}/**")
                self.assertFalse(report["complete"], report)
                self.assertFalse(report["passed"])
                self.assertEqual(report["files_scanned"], 2)
                self.assertEqual(report["skipped_files"], 1)
                self.assertEqual(report["errors"][0]["stage"], "parse")

    def test_draft_and_deprecated_rules_not_executed(self):
        (self.root / "src" / "bad.py").write_text("print('x')\n", encoding="utf-8")
        for status in ("draft", "deprecated"):
            with self.subTest(status=status):
                write_rule(self.root, "no-print", status=status)
                report = core.lint_rules(self.root)
                self.assertEqual(report["rules"], 0)
                self.assertEqual(report["finding_count"], 0)

    def test_rule_scope_limits_files(self):
        write_rule(self.root, "no-print", scope="src/**")
        (self.root / "other").mkdir()
        (self.root / "other" / "bad.py").write_text("print('x')\n", encoding="utf-8")
        self.assertEqual(core.lint_rules(self.root)["finding_count"], 0)
        (self.root / "src" / "bad.py").write_text("print('x')\n", encoding="utf-8")
        self.assertEqual(core.lint_rules(self.root)["finding_count"], 1)

    def test_check_validates_pattern_syntax(self):
        write_rule(self.root, "bad-pattern", pattern="$$$")
        errors = core.validate(self.root)
        self.assertTrue(any("invalid python pattern" in error for error in errors))
        report = core.lint_rules(self.root)
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["errors"][0]["stage"], "pattern")

    def test_limit_truncates_findings(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "many.py").write_text("print(1)\nprint(2)\nprint(3)\n", encoding="utf-8")
        report = core.lint_rules(self.root, limit=2)
        self.assertEqual(report["finding_count"], 2)
        self.assertTrue(report["truncated"])
        self.assertEqual(report["total_findings"], 3)
        self.assertTrue(report["complete"])

    def test_supported_language_matchers_and_tsx_grammar(self):
        fixtures = [
            ("js", "javascript", "console.log($$$ARGS)", 'console.log("hello");', "const x = 1;"),
            ("jsx", "javascript", "<span>Hello</span>", "const el = <span>Hello</span>;", "const el = <div/>;"),
            ("ts", "typescript", "console.log($$$ARGS)", 'console.log("hello");', "const x: number = 1;"),
            ("tsx", "typescript", "<span>Hello</span>", "const el = <span>Hello</span>;", "const el = <div/>;"),
            ("java", "java", "System.out.println($$$ARGS)",
             'class Bad { void f() { System.out.println("hello"); } }', "class Good {}"),
        ]
        for extension, language, pattern, violation, compliant in fixtures:
            with self.subTest(extension=extension):
                folder = self.root / "src" / extension
                folder.mkdir()
                write_rule(self.root, f"rule-{extension}", language=language, pattern=pattern,
                           scope=f"src/{extension}/**")
                (folder / f"bad.{extension}").write_text(violation, encoding="utf-8")
                (folder / f"good.{extension}").write_text(compliant, encoding="utf-8")
                report = core.lint_rules(self.root, scope=f"src/{extension}/**")
                self.assertTrue(report["complete"], report["errors"])
                self.assertEqual(report["files_scanned"], 2)
                self.assertEqual(report["total_findings"], 1)
                self.assertEqual(report["findings"][0]["path"], f"src/{extension}/bad.{extension}")
        self.assertEqual(core.validate(self.root), [])

    def test_valid_escaped_literal_matches(self):
        pattern = r'''print("escaped \" quote )")'''
        write_rule(self.root, "escaped", pattern=pattern)
        (self.root / "src" / "literal.py").write_text(pattern + "\n", encoding="utf-8")
        self.assertEqual(core.validate(self.root), [])
        report = core.lint_rules(self.root)
        self.assertTrue(report["complete"])
        self.assertEqual(report["total_findings"], 1)

    def test_invalid_card_reports_incomplete_cli_check(self):
        (self.root / ".ckb" / "knowledge" / "invalid.md").write_text("incomplete card", encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--root", str(self.root), "lint", "--json"]), 1)
        report = json.loads(output.getvalue())
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["error_count"], 1)
        self.assertEqual(report["errors"][0]["path"], ".ckb/knowledge/invalid.md")

    def test_matcher_failure_is_reported_with_rule_and_source(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "bad.py").write_text("print('hello')\n", encoding="utf-8")
        valid_pattern_node = Mock()
        valid_pattern_node.find_all.return_value = []
        failed_source_node = Mock()
        failed_source_node.find_all.side_effect = RuntimeError("matcher unavailable")
        failed_source_node.kind.return_value = "module"
        failed_source_node.children.return_value = []
        factory = Mock(side_effect=[Mock(root=Mock(return_value=valid_pattern_node)),
                                    Mock(root=Mock(return_value=failed_source_node))])
        with patch("ckb.lint._require_sg_root", return_value=factory):
            report = core.lint_rules(self.root)
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["skipped_files"], 1)
        self.assertEqual(report["errors"][0]["stage"], "match")
        self.assertEqual(report["errors"][0]["rule_path"], ".ckb/knowledge/no-print.md")
        self.assertEqual(report["errors"][0]["path"], "src/bad.py")

    def test_limit_does_not_stop_other_checks_or_hide_read_errors(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "many.py").write_text("print(1)\nprint(2)\n", encoding="utf-8")
        unreadable = self.root / "src" / "z.py"
        unreadable.write_text("x = 1\n", encoding="utf-8")
        read_bytes = Path.read_bytes

        def read(path):
            if path == unreadable:
                raise OSError("test read failure")
            return read_bytes(path)

        with patch.object(Path, "read_bytes", read):
            report = core.lint_rules(self.root, limit=1)
        self.assertTrue(report["truncated"])
        self.assertEqual(report["finding_count"], 1)
        self.assertEqual(report["total_findings"], 2)
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["errors"][0]["stage"], "read")
        self.assertEqual(report["errors"][0]["path"], "src/z.py")

    def test_oversize_scope_is_reported_without_unrelated_files(self):
        write_rule(self.root, "no-print")
        config = core.config_for(self.root)
        config["max_file_bytes"] = 32
        (self.root / ".ckb" / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "src" / "large.py").write_text("# " + "x" * 64, encoding="utf-8")
        (self.root / "src" / "good.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "src" / "large.md").write_text("x" * 64, encoding="utf-8")
        report = core.lint_rules(self.root)
        self.assertFalse(report["complete"])
        self.assertEqual(report["skipped_files"], 1)
        self.assertEqual(report["errors"][0]["path"], "src/large.py")
        self.assertEqual(report["errors"][0]["stage"], "discovery")
        scoped = core.lint_rules(self.root, scope="src/good.py")
        self.assertTrue(scoped["passed"], scoped["errors"])

    def test_cli_scope_filter_and_exit_codes(self):
        write_rule(self.root, "no-print")
        (self.root / "src" / "bad.py").write_text("print('x')\n", encoding="utf-8")
        (self.root / "src" / "good.py").write_text("x = 1\n", encoding="utf-8")
        args = ["--root", str(self.root)]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["lint", "--scope", "src/good.py", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["finding_count"], 0)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(args + ["lint", "--scope", "src/bad.py", "--json"]), 1)
        self.assertEqual(json.loads(output.getvalue())["finding_count"], 1)


if __name__ == "__main__":
    unittest.main()

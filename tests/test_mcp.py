import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from ckb import core
from ckb.language_structure import parser_signature


@unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP extra is not installed")
class McpTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which("git"), "Change contracts require Git")
    async def test_change_contract_workflow(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
            core.init(root)
            (root / "value.py").write_text("value = 1\n", encoding="utf-8")
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "ckb", "--root", str(root), "mcp", "--allow-contracts", "--allow-replay"],
                cwd=str(Path(__file__).resolve().parents[1]),
                env={"PYTHONPATH": os.environ.get("PYTHONPATH", "")},
            )
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    self.assertTrue({"begin_contract", "show_contract", "verify_contract"} <= names)
                    self.assertTrue({"capture_context", "show_context", "verify_context", "benchmark_context"} <= names)
                    self.assertNotIn("capture_draft", names)
                    result = await session.call_tool("begin_contract", {"task": "Update value", "scopes": ["value.py"]})
                    self.assertFalse(result.isError, str(result.content))
                    contract = json.loads(result.content[0].text)
                    self.assertTrue((root / contract["receipt_path"]).is_file())
                    self.assertTrue(contract["context_evidence"]["sections"])
                    captured = await session.call_tool("capture_context", {"task": "value", "path": "value.py"})
                    self.assertFalse(captured.isError, str(captured.content))
                    receipt = json.loads(captured.content[0].text)
                    replayed = await session.call_tool("show_context", {"receipt_id": receipt["id"]})
                    self.assertFalse(replayed.isError, str(replayed.content))
                    self.assertEqual(json.loads(replayed.content[0].text), receipt)
                    shown = await session.call_tool("show_contract", {"contract_id": contract["id"]})
                    self.assertFalse(shown.isError, str(shown.content))
                    self.assertEqual(json.loads(shown.content[0].text), contract)
                    (root / "value.py").write_text("value = 2\n", encoding="utf-8")
                    drift = await session.call_tool("verify_context", {"receipt_id": receipt["id"]})
                    self.assertFalse(drift.isError, str(drift.content))
                    self.assertEqual(json.loads(drift.content[0].text)["status"], "changed")
                    verified = await session.call_tool("verify_contract", {"contract_id": contract["id"]})
                    self.assertFalse(verified.isError, str(verified.content))
                    report = json.loads(verified.content[0].text)
                    self.assertTrue(report["passed"], report["checks"])
                    self.assertEqual(report["changes"][0]["path"], "value.py")
                    self.assertTrue((root / report["receipt_path"]).is_file())

    async def test_stdio_workflow(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            core.init(root)
            (root / "login.py").write_text("def retry_login(): pass\n", encoding="utf-8")
            (root / "helper.py").write_text("from login import retry_login\n", encoding="utf-8")
            (root / ".ckb" / "knowledge" / "login-design.md").write_text(
                "---\nkind: decision\nstatus: active\ntitle: Login design\nsummary: login retry design\n"
                "scope: login.py\nanchors: login.py:retry_login\ntests: helper.py\n---\n\nEvidence.\n", encoding="utf-8")
            (root / "lint_bad.py").write_text("print('hello')\n", encoding="utf-8")
            (root / "lint_good.py").write_text("x = 1\n", encoding="utf-8")
            case_dir = root / ".ckb" / "rule-cases"
            case_dir.mkdir()
            (case_dir / "no-print.json").write_text(json.dumps({"version": 1, "cases": [
                {"name": "violating", "source": "print('hello')", "expect": 1},
                {"name": "compliant", "source": "x = 1", "expect": 0}]}), encoding="utf-8")
            (root / ".ckb" / "knowledge" / "no-print.md").write_text(
                "---\nkind: rule\nstatus: active\ntitle: No print\nsummary: Use logging\n"
                "scope: lint_*.py\nlanguage: python\nseverity: error\npattern: print($$$ARGS)\n"
                "cases: .ckb/rule-cases/no-print.json\n---\n\n"
                "Use logging rather than printing.\n", encoding="utf-8")
            has_lint = core.lint_available()
            has_typescript = parser_signature()["typescript"].endswith(":available")
            has_vue = all(parser_signature()[name].endswith(":available") for name in ("html", "javascript"))
            if has_typescript:
                (root / "frontend").mkdir()
                (root / "frontend" / "service.ts").write_text("export class UiService {}\n", encoding="utf-8")
                (root / "frontend" / "page.ts").write_text("import {UiService} from './service.ts';\n", encoding="utf-8")
            if has_vue:
                (root / "components").mkdir()
                (root / "components" / "Card.vue").write_text("<template><div/></template>\n", encoding="utf-8")
                (root / "components" / "App.vue").write_text(
                    "<template><Card/></template>\n<script setup>import Card from './Card.vue';</script>\n", encoding="utf-8")
            home = root / ".codex"
            home.mkdir()
            upstream_args = ["-m", "ckb", "--root", str(root), "mcp"]
            (home / "config.toml").write_text(
                "[mcp_servers.fixture]\n"
                f"command = {json.dumps(sys.executable, ensure_ascii=False)}\n"
                f"args = {json.dumps(upstream_args, ensure_ascii=False)}\n"
                f"cwd = {json.dumps(str(Path(__file__).resolve().parents[1]), ensure_ascii=False)}\n"
                'env_vars = ["PYTHONPATH"]\n'
                'enabled_tools = ["find_examples"]\n',
                encoding="utf-8",
            )
            skill = root / ".agents" / "skills" / "review"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Review", encoding="utf-8")
            bridge_args = ["--codex-home", str(home), "--upstream", "fixture"] if sys.version_info >= (3, 11) else []
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "ckb", "--root", str(root), "mcp", "--allow-drafts", *bridge_args],
                cwd=str(Path(__file__).resolve().parents[1]),
                env={"PYTHONPATH": os.environ.get("PYTHONPATH", "")},
            )
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=15)) as session:
                    await session.initialize()
                    expected = {"task_context", "find_examples", "find_symbols", "find_dependencies",
                                "analyze_impact", "knowledge_health", "knowledge_evidence", "check_rules", "capture_draft",
                                "test_rule_cases", "rule_readiness", "propose_rule", "benchmark_context"}
                    if bridge_args:
                        expected.update({"list_local_capabilities", "read_local_definition",
                                         "list_upstream_tools", "call_upstream_tool"})
                    self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, expected)
                    if bridge_args:
                        capabilities = await session.call_tool("list_local_capabilities")
                        self.assertIn("skill:review", str(capabilities.content))
                        definition = await session.call_tool("read_local_definition", {"capability": "skill:review"})
                        self.assertFalse(definition.isError, str(definition.content))
                        self.assertIn("# Review", str(definition.content))
                    result = await session.call_tool("task_context", {"task": "retry_login", "path": "login.py"})
                    self.assertFalse(result.isError)
                    self.assertIn("login.py:1-1", result.content[0].text)
                    self.assertIn("Static impact", result.content[0].text)
                    symbols = await session.call_tool("find_symbols", {"query": "retry_login", "path": "login.py"})
                    self.assertFalse(symbols.isError, str(symbols.content))
                    self.assertIn("retry_login", str(symbols.content))
                    self.assertIn("login.py", str(symbols.content))
                    edges = await session.call_tool("find_dependencies", {"path": "helper.py"})
                    self.assertFalse(edges.isError, str(edges.content))
                    self.assertIn("login.py", str(edges.content))
                    self.assertIn("indexed_module", str(edges.content))
                    impact = await session.call_tool("analyze_impact", {"path": "login.py", "symbol": "retry_login"})
                    self.assertFalse(impact.isError, str(impact.content))
                    self.assertIn("helper.py", str(impact.content))
                    self.assertIn("named_import", str(impact.content))
                    evidence = await session.call_tool("knowledge_evidence", {"path": "login.py", "symbol": "retry_login"})
                    self.assertFalse(evidence.isError, str(evidence.content))
                    graph = json.loads(evidence.content[0].text)
                    self.assertEqual(graph["target"]["state"], "resolved")
                    self.assertEqual(graph["target"]["definitions"][0]["fingerprint_kind"], "python_ast_v1")
                    self.assertEqual(graph["affected_cards"][0]["path"], ".ckb/knowledge/login-design.md")
                    self.assertEqual(graph["declared_tests"][0]["verification"], "declared_not_executed")
                    if has_typescript:
                        ts_symbols = await session.call_tool("find_symbols", {"query": "UiService", "language": "typescript"})
                        self.assertFalse(ts_symbols.isError, str(ts_symbols.content))
                        self.assertIn("frontend/service.ts", str(ts_symbols.content))
                        ts_edges = await session.call_tool("find_dependencies", {"path": "frontend/page.ts"})
                        self.assertFalse(ts_edges.isError, str(ts_edges.content))
                        self.assertIn("frontend/service.ts", str(ts_edges.content))
                        ts_impact = await session.call_tool("analyze_impact", {"path": "frontend/service.ts", "symbol": "UiService"})
                        self.assertFalse(ts_impact.isError, str(ts_impact.content))
                        self.assertIn("frontend/page.ts", str(ts_impact.content))
                        self.assertIn("named_import", str(ts_impact.content))
                        ts_context = await session.call_tool("task_context", {"task": "change UiService", "path": "frontend/service.ts"})
                        self.assertFalse(ts_context.isError, str(ts_context.content))
                        self.assertIn("Static impact", ts_context.content[0].text)
                    if has_vue:
                        vue_symbols = await session.call_tool("find_symbols", {"query": "Card", "kind": "component", "language": "vue"})
                        self.assertFalse(vue_symbols.isError, str(vue_symbols.content))
                        self.assertIn("components/Card.vue", str(vue_symbols.content))
                        vue_edges = await session.call_tool("find_dependencies", {"path": "components/App.vue"})
                        self.assertFalse(vue_edges.isError, str(vue_edges.content))
                        self.assertIn("possible_component_use", str(vue_edges.content))
                        vue_impact = await session.call_tool("analyze_impact", {"path": "components/Card.vue"})
                        self.assertFalse(vue_impact.isError, str(vue_impact.content))
                        self.assertIn("components/App.vue", str(vue_impact.content))
                    rules = await session.call_tool("check_rules", {"scope": "lint_bad.py"})
                    case_result = await session.call_tool("test_rule_cases", {"card": ".ckb/knowledge/no-print.md"})
                    self.assertFalse(case_result.isError, str(case_result.content))
                    case_report = json.loads(case_result.content[0].text)
                    if has_lint:
                        self.assertTrue(case_report["passed"])
                        self.assertEqual(case_report["cases_run"], 2)
                        self.assertFalse(rules.isError, str(rules.content))
                        report = json.loads(rules.content[0].text)
                        self.assertTrue(report["complete"])
                        self.assertFalse(report["passed"])
                        self.assertEqual(report["finding_count"], 1)
                        finding = report["findings"][0]
                        self.assertEqual(finding["path"], "lint_bad.py")
                        self.assertEqual(finding["start_line"], 1)
                        self.assertEqual(finding["rule_path"], ".ckb/knowledge/no-print.md")
                        self.assertEqual(finding["rule_line"], 9)
                        self.assertEqual(finding["pattern"], "print($$$ARGS)")
                        compliant = await session.call_tool("check_rules", {"scope": "lint_good.py"})
                        self.assertFalse(compliant.isError, str(compliant.content))
                        clean = json.loads(compliant.content[0].text)
                        self.assertTrue(clean["passed"])
                        self.assertEqual(clean["finding_count"], 0)
                    else:
                        self.assertEqual(case_report["status"], "incomplete")
                        self.assertTrue(rules.isError)
                        self.assertIn("[lint]", str(rules.content))
                    (root / ".ckb" / "knowledge" / "broken.md").write_text("invalid card", encoding="utf-8")
                    refreshed = await session.call_tool("task_context", {"task": "retry_login", "path": "login.py"})
                    self.assertFalse(refreshed.isError, str(refreshed.content))
                    self.assertIn("broken.md", refreshed.content[0].text)
                    self.assertIn("login.py:1-1", refreshed.content[0].text)
                    if bridge_args:
                        tools = await session.call_tool("list_upstream_tools", {"upstream": "fixture"})
                        self.assertFalse(tools.isError)
                        self.assertIn("find_examples", str(tools.content))
                        self.assertNotIn("task_context", str(tools.content))
                        forwarded = await session.call_tool("call_upstream_tool", {
                            "upstream": "fixture", "tool": "find_examples", "arguments": {"query": "retry_login"},
                        })
                        self.assertFalse(forwarded.isError)
                        self.assertIn("login.py", str(forwarded.content))
                    examples = await session.call_tool("find_examples", {"query": "retry_login", "kind": "code"})
                    self.assertFalse(examples.isError)
                    self.assertIn("login.py", str(examples.content))
                    health = await session.call_tool("knowledge_health", {})
                    self.assertFalse(health.isError, str(health.content))
                    self.assertIn("cards", str(health.content))
                    if has_lint:
                        rules = await session.call_tool("check_rules", {"scope": "lint_good.py"})
                        self.assertFalse(rules.isError, str(rules.content))
                        incomplete = json.loads(rules.content[0].text)
                        self.assertFalse(incomplete["complete"])
                        self.assertFalse(incomplete["passed"])
                        self.assertEqual(incomplete["finding_count"], 0)
                        self.assertEqual(incomplete["errors"][0]["path"], ".ckb/knowledge/broken.md")
                    self.assertIn("development_workflow", {p.name for p in (await session.list_prompts()).prompts})
                    draft = await session.call_tool("capture_draft", {
                        "kind": "incident", "title": "登录重试", "summary": "Retry transient failures",
                        "lesson": "Retry only transient failures.", "source": "login.py:1",
                    })
                    self.assertFalse(draft.isError)
            cards = list((root / ".ckb" / "knowledge").glob("card-*.md"))
            self.assertEqual(len(cards), 1)
            self.assertIn("status: draft", cards[0].read_text(encoding="utf-8"))

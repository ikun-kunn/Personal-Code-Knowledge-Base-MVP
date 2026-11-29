import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ckb import core


class HarnessFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        core.init(self.root)
        self.write("a.py", "value = 1\n")
        self.write("b.py", "other = 1\n")

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def start(self, **options):
        return core.start_task(self.root, "Update a value", scopes=["a.py"], **options)


class HarnessTests(HarnessFixture):
    def test_lifecycle_verifies_actual_working_tree_and_preserves_baseline(self):
        run = self.start()["run"]
        rid, cid = run["id"], run["contract_id"]
        self.assertEqual(run["state"], "active")
        self.assertEqual(core.pre_write(self.root, rid, ["a.py"], operation_id="one")["decision"], "allow")
        self.assertTrue(core.pre_write(self.root, rid, ["a.py"], operation_id="one")["reused"])
        self.write("a.py", "value = 2\n")
        self.assertTrue(core.post_write(self.root, rid, ["a.py"], operation_id="one")["paired"])
        self.assertTrue(core.post_write(self.root, rid, ["a.py"], operation_id="one")["reused"])
        self.assertEqual(core.pause_task(self.root, rid)["state"], "paused")
        self.assertEqual(core.pre_write(self.root, rid, ["a.py"])["decision"], "deny")
        resumed = core.resume_task(self.root, rid)
        self.assertEqual(resumed["run"]["contract_id"], cid)
        self.assertIn("value = 2", resumed["context"]["text"])
        final = core.finish_task(self.root, rid)
        self.assertEqual(final["run"]["state"], "completed")
        self.assertTrue(final["verification"]["passed"])
        self.assertIsNone(core.current_task(self.root))
        report = core.show_task(self.root, rid)
        self.assertIn("verification_finished", [event["kind"] for event in report["events"]])
        self.assertTrue((self.root / final["verification"]["receipt_path"]).is_file())

    def test_path_gate_and_bypass_detection_by_final_contract(self):
        self.write(".gitignore", "hidden.py\n")
        run = core.start_task(self.root, "Update scoped files", scopes=["**"])["run"]
        for paths in (["../external.py"], [".ckb/harness/state.sqlite3"], ["hidden.py"]):
            self.assertEqual(core.pre_write(self.root, run["id"], paths)["decision"], "deny")
        core.cancel_task(self.root, run["id"])
        run = self.start()["run"]
        self.assertEqual(core.pre_write(self.root, run["id"], ["b.py"])["decision"], "deny")
        self.write("a.py", "value = 2\n")
        self.write("b.py", "other = 2\n")
        result = core.finish_task(self.root, run["id"])
        self.assertEqual(result["run"]["state"], "review_required")
        self.assertEqual(result["verification"]["checks"]["scope"]["status"], "failed")

    def test_unpaired_write_prevents_completion_until_explicit_recovery(self):
        run = self.start()["run"]
        rid = run["id"]
        core.pre_write(self.root, rid, ["a.py"], operation_id="pending")
        self.write("a.py", "value = 3\n")
        result = core.finish_task(self.root, rid)
        self.assertEqual(result["run"]["state"], "review_required")
        self.assertEqual(result["verification"]["status"], "incomplete")
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            core.resume_task(self.root, rid)
        recovered = core.resume_task(self.root, rid, recover_pending=True)
        self.assertEqual(recovered["run"]["pending_writes"], 0)
        self.assertEqual(core.finish_task(self.root, rid)["run"]["state"], "completed")

    def test_single_live_task_and_superseded_verification(self):
        def start():
            try:
                return self.start()["run"]
            except (ValueError, OSError):
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = list(pool.map(lambda _: start(), range(2)))
        self.assertEqual(sum(run is not None for run in runs), 1)
        run = next(run for run in runs if run)
        rid = run["id"]
        self.write("a.py", "value = 4\n")
        def interrupted(*args, **kwargs):
            core.pause_task(self.root, rid)
            return {"status": "passed", "passed": True}
        with patch("ckb.harness.verify_contract", side_effect=interrupted):
            with self.assertRaisesRegex(ValueError, "superseded"):
                core.finish_task(self.root, rid)
        self.assertEqual(core.show_task(self.root, rid)["state"], "paused")
        core.cancel_task(self.root, rid)
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "value = 4\n")

    def test_explicit_test_profile_and_unbound_session(self):
        with self.assertRaisesRegex(ValueError, "explicitly selected"):
            self.start(auto_tests=True)
        run = self.start(host="codex", session_id="session-a", start_event="turn-a")["run"]
        duplicate = self.start(host="codex", session_id="session-a", start_event="turn-a")
        self.assertTrue(duplicate["reused"])
        self.assertEqual(duplicate["run"]["id"], run["id"])
        self.assertIsNone(core.current_task(self.root, host="claude", session_id="session-a"))
        with self.assertRaisesRegex(ValueError, "another session"):
            core.pre_write(self.root, run["id"], ["a.py"], host="claude", session_id="session-a")
        core.pause_task(self.root, run["id"])
        transferred = core.resume_task(self.root, run["id"], host="claude", session_id="session-a")
        self.assertEqual(transferred["run"]["contract_id"], run["contract_id"])

    def test_cli_json_hook_transport(self):
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "one", "turn_id": "t1", "cwd": str(self.root),
                   "prompt": '@ckb {"task":"Update value","scopes":["a.py"]}'}
        result = subprocess.run([sys.executable, "-m", "ckb", "--root", str(self.root), "harness", "hook", "--host", "codex"],
                                input=json.dumps(payload), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("additionalContext", json.loads(result.stdout)["hookSpecificOutput"])


class NativeAdapterTests(HarnessFixture):
    def event(self, host, event, **fields):
        base = {"hook_event_name": event, "cwd": str(self.root), "session_id": "test-session", "turn_id": "t1"}
        if host == "cursor":
            base.update(conversation_id="test-session", generation_id="t1", workspace_roots=[str(self.root)])
        return core.handle_hook(self.root, host, {**base, **fields})

    def test_all_four_native_hosts(self):
        names = {"codex": ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "apply_patch"),
                 "claude": ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "Edit"),
                 "cursor": ("beforeSubmitPrompt", "preToolUse", "postToolUse", "stop", "Write"),
                 "gemini": ("BeforeAgent", "BeforeTool", "AfterTool", "AfterAgent", "replace")}
        for i, (host, (prompt, pre, post, stop, tool)) in enumerate(names.items()):
            with self.subTest(host=host):
                self.assertEqual(self.event(host, prompt, prompt="ordinary conversation"), {})
                directive = '@ckb ' + json.dumps({"task": f"Update value for {host}", "scopes": ["a.py"]})
                output = self.event(host, prompt, prompt=directive, turn_id=f"t{i}", generation_id=f"g{i}")
                run = core.current_task(self.root, host=host, session_id="test-session")
                self.assertIsNotNone(run)
                def arguments(path):
                    if host == "codex":
                        return {"command": f"*** Begin Patch\n*** Update File: {path}\n@@\n-old\n+new\n*** End Patch"}
                    return {"file_path": str(self.root / path), "content": "secret-tool-content-not-logged"}
                if host == "cursor":
                    self.assertEqual(output, {"continue": True})
                    self.assertFalse(run["context_ready"])
                    denied = self.event(host, pre, tool_name=tool, tool_use_id="unprepared", tool_input=arguments("a.py"))
                    self.assertEqual(denied["permission"], "deny")
                    core.task_context_for_run(self.root, run["id"])
                else:
                    self.assertIn("Update value", output["hookSpecificOutput"]["additionalContext"])
                outside = self.event(host, pre, tool_name=tool, tool_use_id="outside", tool_input=arguments("b.py"))
                self.assertTrue(outside)
                options = {"tool_name": tool, "tool_input": arguments("a.py")}
                if host != "gemini":
                    options["tool_use_id"] = "write-one"
                self.assertEqual(self.event(host, pre, **options), {})
                self.write("a.py", f"value = {10 + i}\n")
                self.event(host, post, **options, tool_response="secret-result-not-logged")
                output = self.event(host, stop, status="completed")
                self.assertNotIn("followup_message", output)
                self.assertNotEqual(output.get("decision"), "block")
                task = core.show_task(self.root, run["id"])
                self.assertEqual(task["state"], "completed", task["last_verification"])
                self.assertNotIn("secret-", json.dumps(task))

    def test_config_shapes_and_no_ordinary_prompt_persistence(self):
        for host, event in (("codex", "UserPromptSubmit"), ("claude", "UserPromptSubmit"),
                            ("cursor", "beforeSubmitPrompt"), ("gemini", "BeforeAgent")):
            self.assertEqual(self.event(host, event, prompt="ordinary prompt"), {})
            cfg = core.hook_config(self.root, host)
            self.assertIn(event, cfg["hooks"])
            self.assertFalse((self.root / ".ckb/harness").exists())
        config = core.mcp_config(self.root)
        self.assertIn("--allow-harness", config["mcpServers"]["code-knowledge"]["args"])
        self.assertIn("servers", core.mcp_config(self.root, format="opencode")["mcp"])

    def test_codex_move_checks_both_paths(self):
        self.event("codex", "UserPromptSubmit", prompt='@ckb {"task":"Edit a","scopes":["a.py"]}')
        result = self.event("codex", "PreToolUse", tool_name="apply_patch", tool_use_id="move", tool_input={
            "command": "*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n@@\n-old\n+new\n*** End Patch"})
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")


@unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP extra not installed")
class HarnessMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_harness_is_opt_in_and_real_mcp_tools_work(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            core.init(root)
            (root / "a.py").write_text("value=1\n", encoding="utf-8")
            for flag in ([], ["--allow-harness"]):
                params = StdioServerParameters(command=sys.executable, args=["-m", "ckb", "--root", str(root), "mcp", *flag])
                async with stdio_client(params) as (reader, writer):
                    async with ClientSession(reader, writer) as session:
                        await session.initialize()
                        names = {tool.name for tool in (await session.list_tools()).tools}
                        self.assertEqual("harness_start" in names, bool(flag))
                        if flag:
                            result = await session.call_tool("harness_start", {"task": "Update a", "scopes": ["a.py"]})
                            self.assertFalse(result.isError)
                            self.assertEqual(core.current_task(root)["state"], "active")

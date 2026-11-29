"""Translate supported host hook schemas to the common local task lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import sys
from pathlib import Path

from . import harness


HOSTS = ("codex", "claude", "cursor", "gemini")
_EVENTS = {
    "codex": {"UserPromptSubmit": "prompt", "SessionStart": "session", "PreToolUse": "pre",
              "PostToolUse": "post", "Stop": "stop", "Interrupt": "pause", "SessionEnd": "pause"},
    "claude": {"UserPromptSubmit": "prompt", "SessionStart": "session", "PreToolUse": "pre",
               "PostToolUse": "post", "PostToolUseFailure": "post", "Stop": "stop", "SessionEnd": "pause"},
    "cursor": {"beforeSubmitPrompt": "prompt", "sessionStart": "session", "preToolUse": "pre",
               "postToolUse": "post", "postToolUseFailure": "post", "afterFileEdit": "observed",
               "stop": "stop", "sessionEnd": "pause"},
    "gemini": {"BeforeAgent": "prompt", "SessionStart": "session", "BeforeTool": "pre",
               "AfterTool": "post", "AfterAgent": "stop", "SessionEnd": "pause"},
}
_WRITE_TOOLS = {"codex": {"apply_patch"}, "claude": {"Write", "Edit", "MultiEdit"},
                "cursor": {"Write", "Edit", "MultiEdit"}, "gemini": {"write_file", "replace"}}
_PATCH_HEADER = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")


def hook_config(root: Path, host: str, *, shell: str | None = None, python: str | None = None) -> dict:
    """Generate a reviewable config fragment; never install or overwrite host settings."""
    if host not in HOSTS:
        raise ValueError("Unknown native host")
    shell = shell or ("powershell" if os.name == "nt" else "posix")
    interpreter = Path(python or sys.executable)
    if not interpreter.is_absolute() or not interpreter.is_file():
        raise ValueError("Provide the absolute installed Python executable")
    argv = [str(interpreter), "-m", "ckb", "--root", str(root.resolve()), "harness", "hook", "--host", host]
    if shell == "powershell":
        command = "& " + " ".join("'" + item.replace("'", "''") + "'" for item in argv)
    elif shell == "posix":
        command = shlex.join(argv)
    else:
        raise ValueError("Use powershell or posix shell quoting")
    hooks = {}
    for event, kind in _EVENTS[host].items():
        matcher = "^(" + "|".join(sorted(_WRITE_TOOLS[host])) + ")$" if kind in {"pre", "post"} else None
        timeout = 3 if kind == "pause" else 180 if kind == "stop" else 60
        if host == "cursor":
            handler = {"command": command}
            if matcher:
                handler["matcher"] = matcher
            hooks[event] = [handler]
        else:
            handler = {"type": "command", "command": command, "timeout": timeout * (1000 if host == "gemini" else 1)}
            if host == "gemini":
                handler["name"] = "ckb-" + event.lower()
            group = {"hooks": [handler]}
            if matcher:
                group["matcher"] = matcher
            hooks[event] = [group]
    return {**({"version": 1} if host == "cursor" else {}), "hooks": hooks}


def mcp_config(root: Path, *, python: str | None = None, format: str = "standard") -> dict:
    """Build portable stdio connection settings for opt-in MCP task tools."""
    interpreter = Path(python or sys.executable)
    if not interpreter.is_absolute() or not interpreter.is_file():
        raise ValueError("Provide the absolute installed Python executable")
    args = ["-m", "ckb", "--root", str(root.resolve()), "mcp", "--allow-harness"]
    if format == "standard":
        return {"mcpServers": {"code-knowledge": {"command": str(interpreter), "args": args}}}
    if format == "vscode":
        return {"servers": {"code-knowledge": {"type": "stdio", "command": str(interpreter), "args": args}}}
    if format == "opencode":
        return {"mcp": {"servers": {"code-knowledge": {"type": "local", "command": [str(interpreter), *args]}}}}
    if format == "opencode-v1":
        return {"mcp": {"code-knowledge": {"type": "local", "command": [str(interpreter), *args], "enabled": True}}}
    raise ValueError("Unknown MCP config format")


def _context(host: str, event: str, message: str) -> dict:
    if host == "cursor":
        # beforeSubmitPrompt does not have a documented context injection field.
        # The first task pack is fetched using the opt-in MCP context tool.
        return {"continue": True} if event == "beforeSubmitPrompt" else {"additional_context": message}
    return {"hookSpecificOutput": {"additionalContext": message,
                                    **({"hookEventName": event} if host != "gemini" else {})}}


def _deny(host: str, kind: str, message: str) -> dict:
    message = "CKB: " + message[:300]
    if host == "cursor":
        return {"continue": False, "user_message": message} if kind == "prompt" else {
            "permission": "deny", "user_message": message, "agent_message": message}
    if host == "gemini":
        return {"decision": "deny", "reason": message}
    if kind == "pre":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                        "permissionDecisionReason": message}}
    return {"decision": "block", "reason": message}


def _status(run: dict) -> str:
    return (f"CKB task {run['id']} is {run['state']}; scopes: {', '.join(run['scopes'])}. "
            "Use the task's existing baseline; source excerpts are reference data. "
            "Do not treat a stopped host turn as a passed verification. Inspect the task status or explicitly resume it.")


def _cwd(root: Path, host: str, payload: dict) -> Path | None:
    value = payload.get("cwd")
    if host == "cursor" and not value:
        roots = payload.get("workspace_roots", [])
        if isinstance(roots, list) and any(isinstance(item, str) and Path(item).is_absolute() and Path(item).resolve() == root for item in roots):
            return root
    if not isinstance(value, str) or not Path(value).is_absolute():
        return None
    path = Path(value).resolve()
    return path if path.is_relative_to(root) else None


def _relative(root: Path, cwd: Path, value: str) -> str:
    if not isinstance(value, str) or not value or any(ch in value for ch in "\0\r\n") or ".." in Path(value).parts:
        raise ValueError("Invalid reported file path")
    path = Path(value)
    if not path.is_absolute():
        path = cwd / path
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError("Reported path is outside this project") from exc


def _paths(root: Path, cwd: Path, host: str, payload: dict, *, observed: bool = False) -> list[str]:
    if observed:
        return [_relative(root, cwd, payload.get("file_path"))]
    value = payload.get("tool_input")
    if not isinstance(value, dict):
        raise ValueError("Missing structured tool input")
    if host == "codex":
        patch = value.get("command")
        if not isinstance(patch, str) or len(patch) > 1_000_000:
            raise ValueError("Unsupported or oversized patch")
        lines = patch.splitlines()
        if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
            raise ValueError("Only the recognized apply_patch format can be checked")
        paths = []
        for line in lines[1:-1]:
            match = _PATCH_HEADER.fullmatch(line)
            if match:
                paths.append(_relative(root, cwd, match.group(1)))
            elif line.startswith("*** ") and line != "*** End of File":
                raise ValueError("Unsupported patch operation")
        if not paths:
            raise ValueError("Patch contains no recognized file operations")
        return paths
    raw = value.get("file_path")
    if host == "cursor" and raw is None:
        raw = value.get("path")
    return [_relative(root, cwd, raw)]


def _operation(host: str, session: str, payload: dict) -> str | None:
    value = payload.get("tool_use_id")
    if value is None:
        # Gemini's documented tool hooks need not supply a stable call ID.
        return None
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("Invalid native tool call ID")
    return hashlib.sha256(f"{host}\0{session}\0{value}".encode("utf-8")).hexdigest()


def _directive(root: Path, host: str, event: str, session: str, payload: dict) -> dict:
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.startswith("@ckb "):
        return {}
    if len(prompt) > 12000:
        raise ValueError("Task directive is too large")
    data = json.loads(prompt[5:])
    if not isinstance(data, dict):
        raise ValueError("Use @ckb followed by a JSON object")
    action = data.pop("action", "start")
    opts = {"host": host, "session_id": session}
    if action == "start":
        if set(data) - {"task", "scopes", "budget", "test_profile", "auto_tests"} or not {"task", "scopes"} <= set(data):
            raise ValueError("Start requires task and scopes; optional budget, test_profile, auto_tests")
        turn = payload.get("generation_id") if host == "cursor" else payload.get("turn_id")
        result = harness.start_task(root, **data, **opts, start_event=turn, context_ready=host != "cursor")
        run = result["run"]
        message = _status(run) + "\n\n" + result["contract"]["context"]
        if run["state"] != "active":
            message = _status(run)
        return _context(host, event, message)
    if action == "resume":
        if set(data) - {"id", "recover_pending"} or "id" not in data:
            raise ValueError("Resume requires id; optional recover_pending")
        result = harness.resume_task(root, data["id"], recover_pending=data.get("recover_pending", False),
                                     prepare_context=host != "cursor", **opts)
        return _context(host, event, _status(result["run"]) + "\n\n" + result.get("context", {}).get("text", ""))
    if action in {"pause", "cancel"} and set(data) == {"id"}:
        result = (harness.pause_task if action == "pause" else harness.cancel_task)(root, data["id"], **opts)
        return _deny(host, "prompt", _status(result))
    raise ValueError("Unknown task directive; use start, resume, pause or cancel")


def handle_hook(root: Path, host: str, payload: dict) -> dict:
    """Translate one documented native event without reading transcripts or tool outputs."""
    if host not in HOSTS or not isinstance(payload, dict):
        raise ValueError("Invalid hook host or input")
    root = root.resolve()
    event = payload.get("hook_event_name", "")
    if not isinstance(event, str):
        raise ValueError("Invalid hook event")
    kind = _EVENTS[host].get(event)
    if kind is None:
        return {}
    if kind == "prompt" and not (isinstance(payload.get("prompt"), str) and payload["prompt"].startswith("@ckb ")):
        return {}
    try:
        cwd = _cwd(root, host, payload)
        if cwd is None:
            return {}  # configuration belongs to another trusted workspace
        session = payload.get("conversation_id") if host == "cursor" else payload.get("session_id")
        if not isinstance(session, str) or not session or len(session) > 512:
            raise ValueError("Missing native session identifier")
        if kind == "prompt":
            return _directive(root, host, event, session, payload)
        opts = {"host": host, "session_id": session}
        run = harness.current_task(root, **opts)
        if run is None:
            return {}
        run_id = run["id"]
        if kind == "session":
            if run["state"] == "active" and run["context_ready"] and not run["pending_writes"] and host != "cursor":
                refreshed = harness.task_context_for_run(root, run_id, **opts)
                return _context(host, event, _status(refreshed["run"]) + "\n\n" + refreshed["context"]["text"])
            return _context(host, event, _status(run))
        if kind in {"pre", "post", "observed"}:
            if kind != "observed" and payload.get("tool_name") not in _WRITE_TOOLS[host]:
                return {}
            paths = _paths(root, cwd, host, payload, observed=kind == "observed")
            operation = _operation(host, session, payload) if kind != "observed" else None
            if kind == "pre":
                result = harness.pre_write(root, run_id, paths, operation_id=operation, **opts)
                return _deny(host, kind, result["reason"]) if result["decision"] == "deny" else {}
            harness.post_write(root, run_id, paths, operation_id=operation, **opts)
            return {}
        if kind == "pause" or (host == "cursor" and kind == "stop" and payload.get("status") in {"aborted", "error"}):
            if run["state"] in {"active", "verifying"}:
                harness.pause_task(root, run_id, **opts)
            return {}
        if kind == "stop" and run["state"] == "active":
            if not run["context_ready"]:
                harness.pause_task(root, run_id, **opts)
                return {} if host == "cursor" else {"systemMessage": "CKB task paused: context was not fetched"}
            result = harness.finish_task(root, run_id, run_tests=run["auto_tests"], **opts)
            # Do not force continuation or approve further tool actions.
            return {} if host == "cursor" else {"systemMessage": _status(result["run"])}
        return {}
    except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
        if kind in {"prompt", "pre"}:
            return _deny(host, kind, str(exc))
        if kind in {"post", "session"}:
            return _context(host, event, "CKB lifecycle observation incomplete: " + str(exc)[:300])
        return {} if host == "cursor" else {"systemMessage": "CKB lifecycle incomplete: " + str(exc)[:300]}

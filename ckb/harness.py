"""Opt-in, durable coding-task lifecycle; not an agent runner or permission sandbox."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .contracts import TEST_PROFILES, _in_scope, _scopes, begin_contract, show_contract, verify_contract
from .contextpack import task_context_details
from .model import normalize_scope
from .project import _local_path


_LIVE = ("starting", "active", "paused", "review_required", "verifying")
_ID = re.compile(r"[0-9a-f]{32}")
_STATE_PATH = ".ckb/harness/state.sqlite3"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, state TEXT NOT NULL, owner TEXT NOT NULL, start_key TEXT UNIQUE,
    request TEXT NOT NULL, contract_id TEXT, context_ready INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    last_report TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_task ON runs((1))
    WHERE state IN ('starting','active','paused','review_required','verifying');
CREATE TABLE IF NOT EXISTS events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL, created_at TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS writes (
    run_id TEXT NOT NULL REFERENCES runs(id), operation TEXT NOT NULL, paths TEXT NOT NULL,
    decision TEXT NOT NULL, reason TEXT NOT NULL, observed INTEGER NOT NULL DEFAULT 0,
    abandoned INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,operation)
);
"""


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _token(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 512 or any(ch in value for ch in "\r\n\0"):
        raise ValueError(f"Invalid {field}")
    return value


def _owner(host: str, session_id: str | None) -> str:
    return "" if session_id is None else _hash(_token(host, "host") + "\0" + _token(session_id, "session ID"))


@contextmanager
def _db(root: Path, *, create: bool = False, write: bool = False):
    root = root.resolve()
    path = _local_path(root, _STATE_PATH)
    if not create and not path.is_file():
        raise ValueError("No harness task store; start a task first")
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
                                 uri=True, timeout=8, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        if create:
            connection.executescript(_SCHEMA)
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
    finally:
        connection.close()


def _row(connection, run_id: str):
    if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
        raise ValueError("Invalid harness task ID")
    row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown harness task")
    return row


def _live(connection):
    return connection.execute("SELECT * FROM runs WHERE state IN (?,?,?,?,?)", _LIVE).fetchone()


def _event(connection, run_id: str, kind: str, detail: dict) -> None:
    connection.execute("INSERT INTO events(run_id,kind,created_at,detail) VALUES (?,?,?,?)",
                       (run_id, kind, _now(), _json(detail)))


def _pending(connection, run_id: str) -> int:
    return connection.execute("SELECT count(*) FROM writes WHERE run_id=? AND decision='allow' "
                              "AND observed=0 AND abandoned=0", (run_id,)).fetchone()[0]


def _public(connection, row) -> dict:
    return {"id": row["id"], "state": row["state"], "contract_id": row["contract_id"],
            "host_bound": bool(row["owner"]), "context_ready": bool(row["context_ready"]),
            "revision": row["revision"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "pending_writes": _pending(connection, row["id"]), **json.loads(row["request"]),
            "last_verification": json.loads(row["last_report"]) if row["last_report"] else None}


def _change(connection, row, state: str, *, owner: str | None = None, ready: bool | None = None,
            contract_id: str | None = None, report: dict | None = None) -> None:
    connection.execute("UPDATE runs SET state=?,owner=?,context_ready=?,contract_id=?,last_report=?,"
                       "revision=revision+1,updated_at=? WHERE id=? AND revision=?",
                       (state, row["owner"] if owner is None else owner,
                        row["context_ready"] if ready is None else int(ready),
                        row["contract_id"] if contract_id is None else contract_id,
                        row["last_report"] if report is None else _json(report), _now(), row["id"], row["revision"]))


def _assert_owner(row, host: str, session_id: str | None) -> None:
    if session_id is not None and row["owner"] != _owner(host, session_id):
        raise ValueError("Task belongs to another session; pause it before transferring")


def list_tasks(root: Path) -> list[dict]:
    if not _local_path(root.resolve(), _STATE_PATH).is_file():
        return []
    with _db(root) as connection:
        return [_public(connection, row) for row in connection.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 200")]


def current_task(root: Path, *, host: str = "manual", session_id: str | None = None) -> dict | None:
    if not _local_path(root.resolve(), _STATE_PATH).is_file():
        return None
    with _db(root) as connection:
        row = _live(connection)
        if row is None or (session_id is not None and row["owner"] != _owner(host, session_id)):
            return None
        return _public(connection, row)


def show_task(root: Path, run_id: str) -> dict:
    with _db(root) as connection:
        row = _row(connection, run_id)
        events = [{"sequence": event["sequence"], "kind": event["kind"], "at": event["created_at"],
                   "detail": json.loads(event["detail"])} for event in connection.execute(
            "SELECT * FROM events WHERE run_id=? ORDER BY sequence DESC LIMIT 200", (run_id,))]
        return {**_public(connection, row), "events": list(reversed(events))}


def start_task(root: Path, task: str, *, scopes: list[str], budget: int = 6000, test_profile: str = "none",
               auto_tests: bool = False, host: str = "manual", session_id: str | None = None,
               start_event: str | None = None, context_ready: bool = True) -> dict:
    """Reserve one live task, then establish the actual immutable contract."""
    if not isinstance(task, str) or not task.strip() or len(task) > 4000:
        raise ValueError("Provide a task of 1–4000 characters")
    scopes = _scopes(scopes)
    if type(budget) is not int or not 500 <= budget <= 16000 or test_profile not in TEST_PROFILES:
        raise ValueError("Invalid context budget or test profile")
    if type(auto_tests) is not bool or type(context_ready) is not bool or (auto_tests and test_profile == "none"):
        raise ValueError("Automatic tests require an explicitly selected test profile")
    owner = _owner(host, session_id)
    key = _hash(owner + "\0" + _token(start_event, "start event")) if start_event is not None and owner else None
    request = _json({"task": task.strip(), "scopes": scopes, "budget": budget,
                     "test_profile": test_profile, "auto_tests": auto_tests})
    run_id = uuid.uuid4().hex
    with _db(root, create=True, write=True) as connection:
        previous = connection.execute("SELECT * FROM runs WHERE start_key=?", (key,)).fetchone() if key else None
        live = _live(connection)
        if previous is None and owner and live is not None and live["owner"] == owner and live["request"] == request:
            previous = live
        if previous is not None:
            if previous["request"] != request or not previous["contract_id"]:
                raise ValueError("Conflicting or unfinished start event; inspect the existing task")
            result = _public(connection, previous)
            return {"run": result, "contract": show_contract(root, previous["contract_id"]), "reused": True}
        if live is not None:
            raise ValueError(f"A harness task is already live: {live['id']}; resume or cancel it explicitly")
        stamp = _now()
        connection.execute("INSERT INTO runs(id,state,owner,start_key,request,context_ready,created_at,updated_at) "
                           "VALUES (?,?,?,?,?,0,?,?)", (run_id, "starting", owner, key, request, stamp, stamp))
        _event(connection, run_id, "start_reserved", {"host": host})
    try:
        contract = begin_contract(root, task, scopes=scopes, budget=budget, test_profile=test_profile)
    except Exception:
        with _db(root, write=True) as connection:
            row = _row(connection, run_id)
            if row["state"] == "starting":
                _change(connection, row, "start_failed")
                _event(connection, run_id, "start_failed", {"reason": "Contract creation failed"})
        raise
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        if row["state"] != "starting":
            raise ValueError("Task start was superseded; the saved contract is not activated")
        _change(connection, row, "active", ready=context_ready, contract_id=contract["id"])
        _event(connection, run_id, "started", {"contract_id": contract["id"], "context_ready": context_ready})
        return {"run": _public(connection, _row(connection, run_id)), "contract": contract, "reused": False}


def task_context_for_run(root: Path, run_id: str, *, host: str = "manual", session_id: str | None = None) -> dict:
    """Refresh current evidence without replacing the original change baseline."""
    with _db(root) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        if row["state"] != "active" or not row["contract_id"]:
            raise ValueError("Resume an active task before requesting context")
        revision, contract_id = row["revision"], row["contract_id"]
    contract = show_contract(root, contract_id)
    pack = task_context_details(root, contract["task"], scope=contract["context_scope"], budget=contract["budget"])
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        if row["state"] != "active" or row["revision"] != revision:
            raise ValueError("Task changed while preparing context; retry")
        _change(connection, row, "active", ready=True)
        _event(connection, run_id, "context_prepared", {"index_revision": pack["index_revision"], "text_sha256": pack["text_sha256"]})
        return {"run": _public(connection, _row(connection, run_id)), "context": pack}


def pause_task(root: Path, run_id: str, *, host: str = "manual", session_id: str | None = None) -> dict:
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        if row["state"] not in {"active", "verifying", "review_required", "paused"}:
            raise ValueError("Task is not pausable")
        if row["state"] != "paused":
            _change(connection, row, "paused", ready=False)
            _event(connection, run_id, "paused", {})
        return _public(connection, _row(connection, run_id))


def resume_task(root: Path, run_id: str, *, recover_pending: bool = False, host: str = "manual",
                session_id: str | None = None, prepare_context: bool = True) -> dict:
    if type(recover_pending) is not bool or type(prepare_context) is not bool:
        raise ValueError("Invalid recovery option")
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        if row["state"] not in {"active", "paused", "review_required"} or not row["contract_id"]:
            raise ValueError("Task must be active, paused or awaiting review")
        owner = _owner(host, session_id) if session_id is not None else row["owner"]
        if row["state"] == "active" and row["owner"] and row["owner"] != owner:
            raise ValueError("Pause the active task before transferring to another session")
        pending = _pending(connection, run_id)
        if pending and not recover_pending:
            raise ValueError("Unpaired write events; explicitly confirm recovery after the tools have stopped")
        if pending:
            connection.execute("UPDATE writes SET abandoned=1 WHERE run_id=? AND decision='allow' AND observed=0", (run_id,))
            _event(connection, run_id, "pending_recovered", {"count": pending, "success_not_inferred": True})
        _change(connection, row, "active", owner=owner, ready=False)
        _event(connection, run_id, "resumed", {"host": host, "baseline_unchanged": True})
        result = _public(connection, _row(connection, run_id))
    return task_context_for_run(root, run_id, host=host, session_id=session_id) if prepare_context else {"run": result}


def cancel_task(root: Path, run_id: str, *, host: str = "manual", session_id: str | None = None) -> dict:
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        if row["state"] not in _LIVE:
            raise ValueError("Task is already terminal")
        _change(connection, row, "cancelled", ready=False)
        _event(connection, run_id, "cancelled", {"working_files_unchanged": True})
        return _public(connection, _row(connection, run_id))


def _write_paths(root: Path, paths: list[str]) -> list[str]:
    if not isinstance(paths, list) or not 1 <= len(paths) <= 64:
        raise ValueError("Provide 1–64 exact project-relative file paths")
    result = []
    for path in paths:
        if not isinstance(path, str) or not path or normalize_scope(path) != path or any(ch in path for ch in "*?[]"):
            raise ValueError("Write paths must be canonical, concrete project-relative paths")
        local = _local_path(root.resolve(), path)
        lowered = path.lower()
        if (".git" in lowered.split("/") or lowered.startswith((".ckb/harness/", ".ckb/contracts/", ".ckb/context-receipts/", ".ckb/index.sqlite3"))
                or lowered in {".ckb/harness", ".ckb/contracts", ".ckb/context-receipts", ".codex/hooks.json",
                               ".claude/settings.json", ".cursor/hooks.json", ".gemini/settings.json"}):
            raise ValueError("Harness runtime and hook metadata cannot be edited through a governed write")
        if local.exists() and not local.is_file():
            raise ValueError("Write target must be a regular file")
        result.append(path)
    return sorted(set(result))


def _ignored(root: Path, paths: list[str]) -> bool:
    result = subprocess.run(["git", "-C", str(root), "check-ignore", "-z", "--stdin"],
                            input=("\0".join(paths) + "\0").encode("utf-8"), capture_output=True, timeout=10)
    if result.returncode not in {0, 1}:
        raise ValueError("Cannot establish Git observation coverage for write paths")
    return result.returncode == 0


def pre_write(root: Path, run_id: str, paths: list[str], *, operation_id: str | None = None,
              host: str = "manual", session_id: str | None = None) -> dict:
    """Advisory host gate over reported file paths; never executes tool input."""
    operation = _hash(_token(operation_id, "operation ID")) if operation_id is not None else None
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        clean = []
        try:
            clean = _write_paths(root, paths)
            if row["state"] != "active" or not row["context_ready"]:
                raise ValueError("Task is not active with prepared context; resume/fetch context first")
            contract = show_contract(root, row["contract_id"])
            if not all(_in_scope(path, contract["scopes"]) for path in clean):
                raise ValueError("Reported write is outside the declared task scopes")
            if _ignored(root, clean):
                raise ValueError("Reported write includes Git-ignored untracked files outside contract observation")
            decision, reason = "allow", "Reported paths match the active task; host permissions still apply"
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            decision, reason = "deny", str(exc)[:300]
        if operation:
            old = connection.execute("SELECT * FROM writes WHERE run_id=? AND operation=?", (run_id, operation)).fetchone()
            if old is not None:
                if old["paths"] != _json(clean):
                    return {"decision": "deny", "reason": "Conflicting repeated operation ID", "paths": clean, "state": row["state"]}
                if old["observed"] or old["abandoned"]:
                    return {"decision": "deny", "reason": "Operation has already ended; use a new operation ID", "paths": clean, "state": row["state"]}
                if old["decision"] == "deny" or decision == "deny":
                    decision, reason = "deny", reason if decision == "deny" else old["reason"]
                return {"decision": decision, "reason": reason, "paths": clean, "state": row["state"], "reused": True}
            connection.execute("INSERT INTO writes(run_id,operation,paths,decision,reason) VALUES (?,?,?,?,?)",
                               (run_id, operation, _json(clean), decision, reason))
        _event(connection, run_id, "pre_write", {"decision": decision, "paths": clean, "reason": reason,
                                                 "correlation_available": operation is not None})
        return {"decision": decision, "reason": reason, "paths": clean, "state": row["state"]}


def post_write(root: Path, run_id: str, paths: list[str], *, operation_id: str | None = None,
               host: str = "manual", session_id: str | None = None) -> dict:
    """Observe a tool completion, never trust tool output as source/test evidence."""
    clean = _write_paths(root, paths)
    operation = _hash(_token(operation_id, "operation ID")) if operation_id is not None else None
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        old = connection.execute("SELECT * FROM writes WHERE run_id=? AND operation=?", (run_id, operation)).fetchone() if operation else None
        paired = bool(old is not None and old["paths"] == _json(clean) and not old["abandoned"])
        if paired and old["observed"]:
            return {"paired": True, "observed": True, "reused": True}
        if paired:
            connection.execute("UPDATE writes SET observed=1 WHERE run_id=? AND operation=?", (run_id, operation))
        _event(connection, run_id, "post_write", {"paths": clean, "paired": paired, "success_inferred": False})
        if row["state"] == "verifying":
            _change(connection, row, "review_required", ready=False, report={"status": "incomplete", "reason": "Write observed during verification"})
        return {"paired": paired, "observed": True, "success_inferred": False}


def finish_task(root: Path, run_id: str, *, run_tests: bool = False, host: str = "manual",
                session_id: str | None = None) -> dict:
    """Gate completion on real contract verification; no auto retries or repairs."""
    if type(run_tests) is not bool:
        raise ValueError("run_tests must be a boolean")
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        _assert_owner(row, host, session_id)
        if row["state"] not in {"active", "review_required"} or not row["contract_id"]:
            raise ValueError("Task must be active or awaiting review")
        if run_tests and json.loads(row["request"])["test_profile"] == "none":
            raise ValueError("Tests require a selected test profile")
        if _pending(connection, run_id):
            report = {"status": "incomplete", "passed": False, "reason": "Unpaired write events require explicit recovery"}
            _change(connection, row, "review_required", ready=False, report=report)
            _event(connection, run_id, "verification_deferred", report)
            return {"run": _public(connection, _row(connection, run_id)), "verification": report}
        if not row["context_ready"]:
            raise ValueError("Prepare task context before verification")
        _change(connection, row, "verifying")
        revision, contract_id = row["revision"] + 1, row["contract_id"]
        _event(connection, run_id, "verification_started", {"run_tests": run_tests})
    try:
        report = verify_contract(root, contract_id, run_tests=run_tests)
    except Exception as exc:
        report = {"status": "incomplete", "passed": False, "reason": str(exc)[:300]}
    with _db(root, write=True) as connection:
        row = _row(connection, run_id)
        if row["state"] != "verifying" or row["revision"] != revision:
            raise ValueError("Verification was superseded by another lifecycle event; no completion was certified")
        summary = {"status": report["status"], "passed": report.get("passed") is True,
                   "receipt_path": report.get("receipt_path"), "reason": report.get("reason"),
                   "checks": {name: check["status"] for name, check in report.get("checks", {}).items()}}
        _change(connection, row, "completed" if summary["passed"] else "review_required", report=summary)
        _event(connection, run_id, "verification_finished", summary)
        return {"run": _public(connection, _row(connection, run_id)), "verification": report}

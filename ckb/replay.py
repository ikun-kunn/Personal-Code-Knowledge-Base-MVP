"""Opt-in local context receipts: record, replay and compare source evidence."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .contextpack import task_context_details
from .model import normalize_scope
from .project import _local_path


_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_RECEIPT = 2 * 1024 * 1024


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _receipt_path(root: Path, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _ID.fullmatch(receipt_id):
        raise ValueError("Provide a valid context receipt ID (32 lowercase hexadecimal characters)")
    return _local_path(root, f".ckb/context-receipts/{receipt_id}.json")


def validate_context_inputs(query: str, scope: str, budget: int, limit: int, include_impact: bool) -> str:
    if not isinstance(query, str) or not query.strip() or len(query) > 4000:
        raise ValueError("Provide a query of 1–4000 characters")
    if type(budget) is not int or not 200 <= budget <= 16000:
        raise ValueError("Context budget must be 200–16000 characters")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Context limit must be 1–200")
    if type(include_impact) is not bool:
        raise ValueError("include_impact must be a boolean")
    return normalize_scope(scope)


def capture_context(root: Path, query: str, *, scope: str = "", budget: int = 6000,
                    limit: int = 8, include_impact: bool = True) -> dict:
    """Capture exactly the returned pack; ordinary task_context does not log prompts."""
    root = root.resolve()
    scope = validate_context_inputs(query, scope, budget, limit, include_impact)
    pack = task_context_details(root, query, scope=scope, budget=budget, limit=limit,
                                include_impact=include_impact, record_usage=True)
    receipt_id = uuid.uuid4().hex
    receipt = {"version": 1, "id": receipt_id, "created_at": datetime.now(timezone.utc).isoformat(),
               "receipt_path": f".ckb/context-receipts/{receipt_id}.json",
               "inputs": {"query": query, "scope": scope, "budget": budget, "limit": limit,
                          "include_impact": include_impact}, "pack": pack}
    receipt["checksum"] = _digest(receipt)
    data = json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
    if len(data.encode("utf-8")) > _MAX_RECEIPT:
        raise ValueError("Context receipt exceeds the storage bound")
    path = _receipt_path(root, receipt_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _receipt_path(root, receipt_id).open("x", encoding="utf-8") as stream:
        stream.write(data)
    return receipt


def _concrete_path(path: str) -> str:
    if not isinstance(path, str) or not path or normalize_scope(path) != path:
        raise ValueError("Invalid evidence path")
    return path


def show_context(root: Path, receipt_id: str) -> dict:
    """Load the historical pack without refreshing the index or counting usage."""
    path = _receipt_path(root.resolve(), receipt_id)
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_RECEIPT + 1)
        if len(raw) > _MAX_RECEIPT:
            raise ValueError("Context receipt exceeds the storage bound")
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            raise ValueError("Invalid receipt")
        checksum = receipt.pop("checksum", None)
        if receipt.get("version") != 1 or receipt.get("id") != receipt_id or checksum != _digest(receipt):
            raise ValueError("Invalid or modified context receipt")
        inputs = receipt["inputs"]
        validate_context_inputs(**inputs)
        pack = receipt["pack"]
        text = pack["text"]
        if len(text) > inputs["budget"] or hashlib.sha256(text.encode("utf-8")).hexdigest() != pack["text_sha256"]:
            raise ValueError("Invalid receipt text")
        for name, digest in pack["source_digests"].items():
            _concrete_path(name)
            if digest is not None and not _SHA.fullmatch(digest):
                raise ValueError("Invalid source digest")
        for section in pack["sections"]:
            if not (0 <= section["text_start"] <= section["body_start"] <= section["body_end"]
                    <= section["text_end"] <= len(text)):
                raise ValueError("Invalid receipt section offsets")
            if section["source_sha256"] != pack["source_digests"][section["path"]]:
                raise ValueError("Invalid section digest")
        for item in pack["impact"]:
            if not 0 <= item["text_start"] < item["text_end"] <= len(text):
                raise ValueError("Invalid impact offsets")
        receipt["checksum"] = checksum
        return receipt
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError(f"Cannot read valid context receipt {receipt_id}: {exc}") from exc


def _source_state(root: Path, path: str, expected: str | None) -> dict:
    result = {"path": path, "expected_sha256": expected, "actual_sha256": None}
    try:
        source = _local_path(root, _concrete_path(path))
        before = source.stat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Not a regular file")
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Source changed during verification")
        actual = digest.hexdigest()
        result.update(actual_sha256=actual, status="unavailable" if expected is None else
                      "unchanged" if actual == expected else "changed")
    except FileNotFoundError:
        result["status"] = "missing"
    except (OSError, ValueError) as exc:
        result.update(status="unavailable", reason=str(exc))
    return result


def verify_context(root: Path, receipt_id: str, *, regenerate: bool = False) -> dict:
    """Compare recorded source hashes with disk; optionally rerun the original retrieval."""
    if type(regenerate) is not bool:
        raise ValueError("regenerate must be a boolean")
    root = root.resolve()
    receipt = show_context(root, receipt_id)
    pack = receipt["pack"]
    sources = [_source_state(root, path, expected) for path, expected in sorted(pack["source_digests"].items())]
    statuses = {item["status"] for item in sources}
    source_status = ("no_evidence" if not sources else "changed" if statuses & {"changed", "missing"}
                     else "incomplete" if "unavailable" in statuses else "unchanged")
    report = {"id": receipt_id, "status": source_status, "source_status": source_status,
              "index_revision": pack["index_revision"], "sources": sources, "regeneration": None}
    if regenerate:
        current = task_context_details(root, **receipt["inputs"])
        same = current["text_sha256"] == pack["text_sha256"]
        old_paths, new_paths = set(pack["source_digests"]), set(current["source_digests"])
        report["regeneration"] = {"same_text": same, "index_revision": current["index_revision"],
                                  "same_revision": current["index_revision"] == pack["index_revision"],
                                  "previous_strategy": pack.get("strategy", "governed"), "current_strategy": current["strategy"],
                                  "strategy_changed": pack.get("strategy", "governed") != current["strategy"],
                                  "added_paths": sorted(new_paths - old_paths), "removed_paths": sorted(old_paths - new_paths),
                                  "text_sha256": current["text_sha256"]}
        if source_status == "unchanged" and not same:
            report["status"] = "pack_changed"
    return report

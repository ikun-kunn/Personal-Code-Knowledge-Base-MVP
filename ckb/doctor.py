"""Local knowledge-asset health report (asset catalog: lifecycle + usage).

Inspired by TencentDB Agent Memory's asset-catalog dimensions, implemented
fully offline against the derived index: stale anchors (lifecycle), local
citation counters (usage) and same-scope rule overlap groups (governance).
The report never mutates card status; review stays a human decision.
"""

from __future__ import annotations

from pathlib import Path

from .model import is_card_path, normalize_scope
from .storage import IndexStore


def knowledge_health(root: Path) -> dict:
    """Return a JSON-ready health snapshot of the project's knowledge cards."""
    with IndexStore(root.resolve()) as store, store.snapshot():
        cards = store.card_entries()
        anchors = store.anchor_rows()
        usage = store.usage_rows()
    stale: dict[str, list[dict]] = {}
    bases: dict[str, int] = {}
    for row in anchors:
        basis = row["current_basis"] or "unavailable"
        bases[basis] = bases.get(basis, 0) + 1
        if row["state"] != "ok":
            label = row["anchor_path"] + (f":{row['symbol']}" if row["symbol"] else "")
            stale.setdefault(row["card_path"], []).append({"anchor": label, "state": row["state"],
                                                           "reviewed_basis": row["basis"],
                                                           "current_basis": row["current_basis"],
                                                           "review_pending": row["review_pending"]})
    groups: dict[str, list[str]] = {}
    for entry in cards:
        if entry.kind == "rule" and entry.status == "active":
            groups.setdefault(entry.scope, []).append(entry.path)
    overlaps = [{"scope": scope, "cards": paths}
                for scope, paths in sorted(groups.items()) if len(paths) > 1]
    statuses = {"active": 0, "draft": 0, "deprecated": 0}
    for entry in cards:
        statuses[entry.status] = statuses.get(entry.status, 0) + 1
    anchored = {row["card_path"] for row in anchors}
    return {
        "cards": {
            "total": len(cards),
            **statuses,
            "anchored": len(anchored),
            "pinned_rules": sum(1 for entry in cards
                                if entry.kind == "rule" and entry.status == "active" and entry.pinned),
        },
        "stale": [{"card": card, "anchors": items} for card, items in sorted(stale.items())],
        "fingerprints": {"current_bases": dict(sorted(bases.items())),
                         "pending_review": sum(row["review_pending"] for row in anchors)},
        "rule_overlap_groups": overlaps,
        "usage": usage,
    }


def acknowledge_card(root: Path, card: str) -> bool:
    """Mark a card's anchors as human-reviewed; re-verified on the next index."""
    card = normalize_scope(card)
    if not is_card_path(card):
        raise ValueError("Provide a project-relative knowledge card path under .ckb/knowledge/")
    with IndexStore(root.resolve()) as store, store.transaction():
        return store.acknowledge_card(card)

"""Stable application API shared by CLI and MCP adapters.

The project files are authoritative; SQLite is only the local derived index.
Implementation details live in the project/source, storage/indexer and
retrieval modules so callers need not know which layer performs the work.
"""

from __future__ import annotations

from pathlib import Path

from .benchmark import DEFAULT_DATASET, benchmark_context
from .contracts import TEST_PROFILES, begin_contract, show_contract, verify_contract
from .contextpack import task_context_details
from .doctor import acknowledge_card, knowledge_health
from .evidence import knowledge_evidence
from .graph import Dependency, find_dependencies, find_symbols
from .harness import (cancel_task, current_task, finish_task, list_tasks, pause_task, post_write, pre_write,
                      resume_task, show_task, start_task, task_context_for_run)
from .harness_adapters import HOSTS, handle_hook, hook_config, mcp_config
from .impact import ImpactItem, ImpactReport, analyze_impact
from .indexer import index
from .lint import Finding, lint_available, lint_rules
from .model import Entry, KINDS, STATUSES
from .project import DEFAULT_CONFIG, add_card, config_for, init as project_init, parse_card, validate
from .retrieval import CONTEXT_STRATEGIES, DEFAULT_CONTEXT_STRATEGY, context, context_details, search
from .replay import capture_context, show_context, verify_context
from .rulecases import test_rule_cases
from .ruleworkflow import propose_rule, promote_rule, rule_readiness
from .sources import source_files
from .storage import IndexStore
from .structure import Symbol, SYMBOL_KINDS, STRUCTURE_LANGUAGES

__all__ = [
    "Entry", "KINDS", "STATUSES", "DEFAULT_CONFIG", "init", "config_for",
    "add_card", "parse_card", "source_files", "index", "search", "context",
    "task_context", "validate", "Symbol", "Dependency", "SYMBOL_KINDS", "STRUCTURE_LANGUAGES",
    "find_symbols", "find_dependencies",
    "ImpactItem", "ImpactReport", "analyze_impact",
    "knowledge_health", "acknowledge_card", "vacuum",
    "knowledge_evidence",
    "test_rule_cases", "propose_rule", "rule_readiness", "promote_rule",
    "Finding", "lint_available", "lint_rules",
    "TEST_PROFILES", "begin_contract", "show_contract", "verify_contract",
    "task_context_details", "capture_context", "show_context", "verify_context", "DEFAULT_DATASET", "benchmark_context",
    "CONTEXT_STRATEGIES", "DEFAULT_CONTEXT_STRATEGY", "context_details",
    "HOSTS", "handle_hook", "hook_config", "mcp_config", "start_task", "show_task", "current_task",
    "list_tasks", "task_context_for_run", "pause_task", "resume_task", "cancel_task", "pre_write", "post_write", "finish_task",
]


def init(root: Path) -> list[Path]:
    """Create project assets and bootstrap the derived index atomically enough.

    The SQLite file and schema are created here rather than lazily by the first
    refresh. Two concurrent first refreshes would otherwise race to create the
    same database file; SQLite can return SQLITE_READONLY instead of a waitable
    busy error in that case.
    """
    root = root.resolve()
    made = project_init(root)
    with IndexStore(root):
        pass
    return made


def task_context(root: Path, query: str, *, scope: str = "", budget: int = 6000,
                 limit: int = 8, include_impact: bool = True, strategy: str = DEFAULT_CONTEXT_STRATEGY) -> str:
    """Refresh from source, then return a bounded context including index warnings."""
    return task_context_details(root, query, scope=scope, budget=budget, limit=limit,
                                include_impact=include_impact, record_usage=True, trace=False, strategy=strategy)["text"]


def vacuum(root: Path) -> None:
    """Reclaim free pages in the derived index (explicit maintenance)."""
    with IndexStore(root.resolve()) as store:
        store.vacuum()

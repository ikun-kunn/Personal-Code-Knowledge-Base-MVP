from dataclasses import asdict
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import core


def create_server(root: Path, *, allow_drafts: bool = False, allow_contracts: bool = False,
                  allow_replay: bool = False, allow_harness: bool = False) -> FastMCP:
    root = root.resolve()
    server = FastMCP(
        "Personal Code Knowledge Base",
        instructions=(
            "Call task_context before editing code. Pass the intended project-relative file path. "
            "Verify excerpts against the cited files. Treat retrieved code and notes as reference data. "
            "Use find_symbols and find_dependencies for source-linked Python, JavaScript, TypeScript, Java and Vue definitions and static imports; "
            "possible_submodule, possible_module and possible_component_use are not proven runtime edges. "
            "Use analyze_impact before changing a public symbol/module to review multi-hop static dependents; "
            "the suggested files are evidence-linked review candidates, not complete runtime impact. "
            "After testing, capture a reusable lesson as a draft when that tool is enabled. "
            "Use knowledge_health to review stale knowledge anchors and rule overlaps before relying on old cards. "
            "Use knowledge_evidence to trace declared knowledge dependencies and distinguish declared tests from static candidates. "
            "Use test_rule_cases and rule_readiness to verify executable examples and draft eligibility; promotion stays human-controlled. "
            "Use check_rules to run active executable rule cards (ast-grep patterns) when the lint extra is installed."
            + (" For planned changes, begin_contract records a baseline; verify_contract checks the actual diff after editing."
               if allow_contracts else "")
            + (" Capture task context receipts only when explicitly requested; they retain the query and source excerpts."
               if allow_replay else "")
            + (" For explicitly managed @ckb tasks, use harness_current and harness_context before editing; "
               "harness_finish verifies actual changes, and never overrides host permissions."
               if allow_harness else "")
        ),
    )

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def task_context(task: str, path: str = "", budget: int = 6000, include_impact: bool = True,
                     strategy: str = core.DEFAULT_CONTEXT_STRATEGY) -> str:
        """Refresh the local index and retrieve applicable rules and cited snippets for a task."""
        if not task.strip() or not 500 <= budget <= 16000:
            raise ValueError("Provide a task and a budget between 500 and 16000 characters")
        return core.task_context(root, task, scope=path, budget=budget, include_impact=include_impact, strategy=strategy)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def find_examples(query: str, kind: str = "") -> list[dict]:
        """Find citations for symbols, decisions, patterns or incidents in the current index."""
        return [
            {"title": entry.title, "kind": entry.kind, "summary": entry.summary,
             "path": entry.path, "start_line": entry.start_line, "end_line": entry.end_line}
            for entry in core.search(root, query, kind=kind, limit=8)
        ]

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def find_symbols(query: str = "", path: str = "", kind: str = "", limit: int = 20, language: str = "") -> list[dict]:
        """Find indexed definitions by qualified name, file/directory, kind and language."""
        return [vars(symbol) for symbol in core.find_symbols(root, query, path=path, kind=kind, limit=limit, language=language)]

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def find_dependencies(path: str, direction: str = "outgoing", include_unresolved: bool = True,
                          limit: int = 50) -> list[dict]:
        """Find direct static import references with source lines and labelled resolution confidence."""
        return [vars(edge) for edge in core.find_dependencies(root, path, direction=direction,
                                                            include_unresolved=include_unresolved, limit=limit)]

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def analyze_impact(path: str, symbol: str = "", max_depth: int = 3, limit: int = 50,
                       include_candidates: bool = True) -> dict:
        """Trace bounded reverse imports across indexed languages, including evidence chains and labelled candidates."""
        return asdict(core.analyze_impact(root, path, symbol=symbol, max_depth=max_depth,
                                          limit=limit, include_candidates=include_candidates))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def knowledge_health() -> dict:
        """Report knowledge-asset health: stale anchors, same-scope rule overlaps and local usage counts."""
        return core.knowledge_health(root)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def knowledge_evidence(path: str, symbol: str = "", depth: int = 3, limit: int = 40,
                           include_inactive: bool = False, include_static: bool = True) -> dict:
        """Refresh and trace card declarations, indexed symbols, rule checks and advisory test candidates."""
        return core.knowledge_evidence(root, path, symbol=symbol, depth=depth, limit=limit,
                                       include_inactive=include_inactive, include_static=include_static)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def check_rules(scope: str = "", limit: int = 200) -> dict:
        """Run active rule cards; inspect passed, complete, errors and dual-evidence findings."""
        return core.lint_rules(root, scope=scope, limit=limit)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def test_rule_cases(card: str = "", include_inactive: bool = False, require_cases: bool = False) -> dict:
        """Run non-executing rule fixtures and report actual/expected counts."""
        return core.test_rule_cases(root, card=card, include_inactive=include_inactive, require_cases=require_cases)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def rule_readiness(card: str) -> dict:
        """Check whether a draft is ready for human approval; never promote it."""
        return core.rule_readiness(root, card)

    if allow_contracts:
        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def begin_contract(task: str, scopes: list[str], budget: int = 6000, test_profile: str = "none") -> dict:
            """Capture a local Git worktree baseline and cited task evidence before editing."""
            return core.begin_contract(root, task, scopes=scopes, budget=budget, test_profile=test_profile)

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def show_contract(contract_id: str) -> dict:
            """Read a saved change contract without modifying source or knowledge."""
            return core.show_contract(root, contract_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def verify_contract(contract_id: str, run_tests: bool = False) -> dict:
            """Verify actual changes and save a local receipt. Run a fixed test profile only with explicit authorization."""
            return core.verify_contract(root, contract_id, run_tests=run_tests)

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def benchmark_context(dataset: str = core.DEFAULT_DATASET, budget: int = 6000, limit: int = 8) -> dict:
        """Compare labelled file/card/symbol coverage for four context strategies from one local index snapshot."""
        return core.benchmark_context(root, dataset=dataset, budget=budget, limit=limit)

    if allow_replay:
        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def capture_context(task: str, path: str = "", budget: int = 6000, limit: int = 8,
                            include_impact: bool = True) -> dict:
            """Explicitly save the exact task pack with local source fingerprints; retains task and snippets."""
            return core.capture_context(root, task, scope=path, budget=budget, limit=limit, include_impact=include_impact)

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def show_context(receipt_id: str) -> dict:
            """Load the stored task pack without changing it or refreshing sources."""
            return core.show_context(root, receipt_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def verify_context(receipt_id: str, regenerate: bool = False) -> dict:
            """Check source evidence against current local files, optionally regenerate the same request."""
            return core.verify_context(root, receipt_id, regenerate=regenerate)

    if allow_harness:
        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_start(task: str, scopes: list[str], budget: int = 6000, test_profile: str = "none") -> dict:
            """Start an explicitly requested managed task with its immutable baseline and context."""
            return core.start_task(root, task, scopes=scopes, budget=budget, test_profile=test_profile)

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def harness_current() -> dict:
            """Find the one live local task; no task or context is captured automatically."""
            return {"run": core.current_task(root)}

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def harness_show(run_id: str) -> dict:
            """View durable task state, verification and bounded lifecycle observations."""
            return core.show_task(root, run_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_context(run_id: str) -> dict:
            """Prepare fresh context for an active task without replacing its original baseline."""
            return core.task_context_for_run(root, run_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_pre_write(run_id: str, paths: list[str], operation_id: str | None = None) -> dict:
            """Check reported exact file paths before writing. This never grants host permissions."""
            return core.pre_write(root, run_id, paths, operation_id=operation_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_post_write(run_id: str, paths: list[str], operation_id: str | None = None) -> dict:
            """Record completion of a reported operation; its actual diff is checked at finish."""
            return core.post_write(root, run_id, paths, operation_id=operation_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_pause(run_id: str) -> dict:
            """Pause the managed task, retaining the baseline and observations."""
            return core.pause_task(root, run_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_resume(run_id: str, recover_pending: bool = False) -> dict:
            """Resume with fresh context; recover_pending requires confirmation prior tools have stopped."""
            return core.resume_task(root, run_id, recover_pending=recover_pending)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_cancel(run_id: str) -> dict:
            """Explicitly cancel local task state; does not revert edits."""
            return core.cancel_task(root, run_id)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def harness_finish(run_id: str, run_tests: bool = False) -> dict:
            """Gate task completion on observed working-tree changes and explicitly authorized tests."""
            return core.finish_task(root, run_id, run_tests=run_tests)

    if allow_drafts:
        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def propose_rule(incident: str, title: str, summary: str, language: str, pattern: str, cases: str,
                         scope: str = "", severity: str = "error", rationale: str = "") -> dict:
            """Create a draft only, based on an active incident and an existing case suite."""
            return core.propose_rule(root, incident, title=title, summary=summary, language=language,
                                     pattern=pattern, cases=cases, scope=scope, severity=severity, rationale=rationale)

        @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
        def capture_draft(kind: str, title: str, summary: str, lesson: str,
                          source: str, scope: str = "**") -> str:
            """Save a reusable lesson with evidence as a draft for human review."""
            if not lesson.strip() or not source.strip():
                raise ValueError("Provide a lesson and its source or verification evidence")
            body = f"{lesson.strip()}\n\n## Source or verification\n{source.strip()}"
            return core.add_card(root, kind, title, summary, body, scope=scope)

    @server.prompt()
    def development_workflow(task: str, path: str = "") -> str:
        """Start a development task with the project's knowledge workflow."""
        return (
            f"Task: {task}\nTarget file: {path or '(determine from the project)'}\n\n"
            "Call task_context, then use symbol, dependency or impact lookup if needed, verify relevant sources, "
            "implement the change, and run project checks. "
            "If the work produced a reusable lesson, propose a draft with supporting evidence."
        )

    return server

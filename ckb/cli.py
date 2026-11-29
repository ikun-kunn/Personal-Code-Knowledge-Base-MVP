from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from . import core


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ckb", description="Local code knowledge base")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project directory (default: current directory)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create configuration and a draft rule card")
    index_cmd = commands.add_parser("index", help="incrementally index the project")
    index_cmd.add_argument("--vacuum", action="store_true", help="reclaim index disk space after the refresh")
    commands.add_parser("check", help="validate knowledge cards and configuration")
    doctor = commands.add_parser("doctor", help="knowledge health: stale anchors, rule overlaps, usage")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--ack", metavar="CARD", help="mark a card's anchors reviewed; re-verified on next index")
    lint = commands.add_parser("lint", help="run executable rule cards (ast-grep) over matching sources")
    lint.add_argument("--scope", default="", help="limit scanned files by glob, e.g. ckb/**")
    lint.add_argument("--limit", type=int, default=200, help="maximum findings reported")
    lint.add_argument("--json", action="store_true")
    rule = commands.add_parser("rule", help="test rule suites and review incident-derived proposals")
    rule_commands = rule.add_subparsers(dest="rule_command", required=True)
    rule_test = rule_commands.add_parser("test", help="compare expected and actual fixture matches")
    rule_test.add_argument("--card", default="")
    rule_test.add_argument("--include-inactive", action="store_true")
    rule_test.add_argument("--require-cases", action="store_true")
    rule_test.add_argument("--json", action="store_true")
    proposal = rule_commands.add_parser("propose", help="create an inert rule draft from an active incident")
    proposal.add_argument("incident")
    proposal.add_argument("--title", required=True)
    proposal.add_argument("--summary", required=True)
    proposal.add_argument("--language", required=True)
    proposal.add_argument("--pattern", required=True)
    proposal.add_argument("--cases", required=True)
    proposal.add_argument("--scope", default="")
    proposal.add_argument("--severity", default="error")
    proposal.add_argument("--rationale", default="")
    proposal.add_argument("--json", action="store_true")
    readiness = rule_commands.add_parser("readiness", help="review provenance, freshness, fixtures and draft scan")
    readiness.add_argument("card")
    readiness.add_argument("--json", action="store_true")
    promotion = rule_commands.add_parser("promote", help="explicitly approve an eligible draft (human operation)")
    promotion.add_argument("card")
    promotion.add_argument("--approve", action="store_true")
    promotion.add_argument("--json", action="store_true")
    evidence = commands.add_parser("evidence", help="trace knowledge cards, declared evidence and test candidates")
    evidence.add_argument("path", help="project-relative source file or knowledge card")
    evidence.add_argument("--symbol", default="", help="exact lexical symbol name")
    evidence.add_argument("--depth", type=int, default=3)
    evidence.add_argument("--limit", type=int, default=40)
    evidence.add_argument("--include-inactive", action="store_true")
    evidence.add_argument("--no-static", action="store_true", help="omit static test candidates")
    evidence.add_argument("--json", action="store_true")
    contract = commands.add_parser("contract", help="plan and verify evidence-linked code changes")
    contract_commands = contract.add_subparsers(dest="contract_command", required=True)
    begin = contract_commands.add_parser("begin", help="capture a working-tree baseline and task evidence")
    begin.add_argument("task")
    begin.add_argument("--scope", action="append", required=True, help="expected file/directory/glob; repeatable")
    begin.add_argument("--budget", type=int, default=6000, help="context budget in characters")
    begin.add_argument("--test-profile", choices=core.TEST_PROFILES, default="none")
    begin.add_argument("--json", action="store_true")
    show = contract_commands.add_parser("show", help="read a recorded contract and its planning evidence")
    show.add_argument("id")
    show.add_argument("--json", action="store_true")
    verify = contract_commands.add_parser("verify", help="verify working-tree changes against a contract")
    verify.add_argument("id")
    verify.add_argument("--run-tests", action="store_true", help="run the explicitly selected test profile in this trusted project")
    verify.add_argument("--json", action="store_true")
    replay = commands.add_parser("replay", help="capture, show and verify local context evidence")
    replay_commands = replay.add_subparsers(dest="replay_command", required=True)
    capture = replay_commands.add_parser("capture", help="explicitly save the actual task context and sources")
    capture.add_argument("query")
    capture.add_argument("--scope", default="")
    capture.add_argument("--budget", type=int, default=6000)
    capture.add_argument("--limit", type=int, default=8)
    capture.add_argument("--no-impact", action="store_true")
    capture.add_argument("--json", action="store_true")
    replay_show = replay_commands.add_parser("show", help="show the historical pack unchanged")
    replay_show.add_argument("id")
    replay_show.add_argument("--json", action="store_true")
    replay_verify = replay_commands.add_parser("verify", help="compare saved evidence with current source files")
    replay_verify.add_argument("id")
    replay_verify.add_argument("--regenerate", action="store_true")
    replay_verify.add_argument("--json", action="store_true")
    benchmark = commands.add_parser("benchmark", help="compare governed retrieval with a search-only baseline")
    benchmark.add_argument("--dataset", default=core.DEFAULT_DATASET)
    benchmark.add_argument("--budget", type=int, default=6000)
    benchmark.add_argument("--limit", type=int, default=8)
    benchmark.add_argument("--json", action="store_true")
    harness = commands.add_parser("harness", help="opt-in coding-task lifecycle and native host adapters")
    actions = harness.add_subparsers(dest="harness_action", required=True)
    start_task = actions.add_parser("start")
    start_task.add_argument("task")
    start_task.add_argument("--scope", action="append", required=True)
    start_task.add_argument("--budget", type=int, default=6000)
    start_task.add_argument("--test-profile", choices=core.TEST_PROFILES, default="none")
    start_task.add_argument("--auto-tests", action="store_true", help="explicitly allow selected tests at native Stop")
    actions.add_parser("list")
    actions.add_parser("current")
    for name in ("show", "context", "pause", "cancel", "resume", "finish", "pre-write", "post-write"):
        action = actions.add_parser(name)
        action.add_argument("id")
        if name == "resume":
            action.add_argument("--recover-pending", action="store_true", help="confirm earlier tools are no longer running")
        if name == "finish":
            action.add_argument("--run-tests", action="store_true")
        if name in {"pre-write", "post-write"}:
            action.add_argument("--path", action="append", required=True)
            action.add_argument("--operation-id")
    hook = actions.add_parser("hook", help="receive a documented native host JSON event on stdin")
    hook.add_argument("--host", choices=core.HOSTS, required=True)
    native_config = actions.add_parser("hook-config", help="print a config fragment for manual review/merge")
    native_config.add_argument("--host", choices=core.HOSTS, required=True)
    native_config.add_argument("--shell", choices=("powershell", "posix"))
    native_config.add_argument("--python")
    mcp_config = actions.add_parser("mcp-config", help="print an MCP config fragment")
    mcp_config.add_argument("--format", choices=("standard", "vscode", "opencode", "opencode-v1"), default="standard")
    mcp_config.add_argument("--python")
    mcp = commands.add_parser("mcp", help="serve the project over MCP stdio")
    mcp.add_argument("--allow-drafts", action="store_true", help="enable the draft writing tool")
    mcp.add_argument("--allow-contracts", action="store_true", help="enable local change-contract receipts and verification")
    mcp.add_argument("--allow-replay", action="store_true", help="enable explicit local task receipt capture and replay")
    mcp.add_argument("--allow-harness", action="store_true", help="enable explicitly requested task lifecycle tools")
    mcp.add_argument("--codex-home", type=Path, help="import local capability metadata from this Codex directory")
    mcp.add_argument("--upstream", action="append", default=[], help="allow a named local MCP server (repeatable)")
    search = commands.add_parser("search", help="search code and knowledge")
    search.add_argument("query")
    search.add_argument("--scope", default="", help="task path, e.g. src/auth/login.py")
    search.add_argument("--kind", default="", choices=["", "code", *sorted(core.KINDS)])
    search.add_argument("--limit", type=int, default=8)
    search.add_argument("--json", action="store_true")
    search.add_argument("--include-drafts", "--include-inactive", action="store_true", dest="include_drafts",
                        help="include draft and deprecated cards")
    symbols = commands.add_parser("symbols", help="find indexed source symbol definitions")
    symbols.add_argument("query", nargs="?", default="", help="symbol or qualified name")
    symbols.add_argument("--path", default="", help="filter by project-relative file or directory")
    symbols.add_argument("--kind", default="", choices=["", *core.SYMBOL_KINDS])
    symbols.add_argument("--language", default="", choices=["", *core.STRUCTURE_LANGUAGES])
    symbols.add_argument("--limit", type=int, default=20)
    symbols.add_argument("--json", action="store_true")
    dependencies = commands.add_parser("dependencies", help="find indexed static import references")
    dependencies.add_argument("path", help="project-relative source file")
    dependencies.add_argument("--direction", choices=["outgoing", "incoming"], default="outgoing")
    dependencies.add_argument("--local-only", action="store_true", help="omit external, unresolved and ambiguous references")
    dependencies.add_argument("--limit", type=int, default=50)
    dependencies.add_argument("--json", action="store_true")
    impact = commands.add_parser("impact", help="trace possible static change impact across indexed sources")
    impact.add_argument("path", help="project-relative source file to change")
    impact.add_argument("--symbol", default="", help="optional exact lexical qualified symbol name")
    impact.add_argument("--depth", type=int, default=3, help="maximum reverse-import hops (1-8)")
    impact.add_argument("--limit", type=int, default=50, help="maximum affected files (1-200)")
    impact.add_argument("--indexed-only", action="store_true", help="exclude uncertain module-candidate edges")
    impact.add_argument("--json", action="store_true")
    context = commands.add_parser("context", help="assemble a bounded, source-linked context pack")
    context.add_argument("query")
    context.add_argument("--scope", default="")
    context.add_argument("--budget", type=int, default=6000, help="maximum characters")
    context.add_argument("--limit", type=int, default=8)
    context.add_argument("--refresh", action="store_true", help="refresh from source before retrieval (like MCP)")
    context.add_argument("--no-impact", action="store_true", help="omit automatic impact preview when refreshing")
    context.add_argument("--strategy", choices=core.CONTEXT_STRATEGIES, default=core.DEFAULT_CONTEXT_STRATEGY,
                         help="symbolic compiler (default) or one of the retained context baselines")
    context.add_argument("--json", action="store_true", help="show emitted evidence and compiler reasons without a receipt")
    add = commands.add_parser("add", help="create a knowledge card")
    add.add_argument("kind", choices=sorted(core.KINDS))
    add.add_argument("title")
    add.add_argument("--summary", required=True)
    add.add_argument("--scope", default="**")
    add.add_argument("--body-file", type=Path, help="read Markdown body from file; defaults to stdin")
    add.add_argument("--status", choices=sorted(core.STATUSES), default="draft")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "init":
            made = core.init(root)
            print("Created: " + (", ".join(str(p.relative_to(root)) for p in made) or "nothing; already initialized"))
        elif args.command == "index":
            report = core.index(root)
            if args.vacuum:
                core.vacuum(root)
            print(json.dumps(report, ensure_ascii=False))
        elif args.command == "doctor":
            if args.ack:
                if core.acknowledge_card(root, args.ack):
                    print(f"Anchors acknowledged for {args.ack}; they will be re-verified on the next index.")
                else:
                    print(f"No indexed anchors for {args.ack}.")
            report = core.knowledge_health(root)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                cards = report["cards"]
                print(f"Knowledge cards: {cards['total']} (active {cards['active']}, draft {cards['draft']}, "
                      f"deprecated {cards['deprecated']}); anchored {cards['anchored']}; "
                      f"pinned rules {cards['pinned_rules']}.")
                bases = report["fingerprints"]["current_bases"]
                print("Fingerprint bases: " + (", ".join(f"{basis}={count}" for basis, count in bases.items()) or "none"))
                if report["stale"]:
                    print("Stale anchors (review the card, then run ckb doctor --ack CARD):")
                    for item in report["stale"]:
                        for anchor in item["anchors"]:
                            basis = anchor["current_basis"] or "unavailable"
                            print(f"  {item['card']} -> {anchor['anchor']} [{anchor['state']}; {basis}]")
                else:
                    print("No stale anchors.")
                if report["rule_overlap_groups"]:
                    print("Active rules sharing one scope (review for conflicts):")
                    for group in report["rule_overlap_groups"]:
                        print(f"  {group['scope']}: " + ", ".join(group["cards"]))
                if report["usage"]:
                    print("Card usage (task_context citations):")
                    for row in report["usage"]:
                        print(f"  {row['path']}: {row['hits']} hit(s), last {row['last_used'] or 'never'}")
        elif args.command == "check":
            errors = core.validate(root)
            for error in errors:
                print(error, file=sys.stderr)
            if errors:
                return 1
            print("Knowledge cards and configuration are valid.")
        elif args.command == "lint":
            report = core.lint_rules(root, scope=args.scope, limit=args.limit)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"Executable rules: {report['rules']}; files scanned: {report['files_scanned']}; "
                      f"findings: {report['total_findings']}; errors: {report['error_count']}; "
                      f"skipped files: {report['skipped_files']}.")
                for finding in report["findings"]:
                    print(f"{finding['path']}:{finding['start_line']}-{finding['end_line']} "
                          f"[{finding['severity']}] {finding['rule_title']}")
                    print(f"  rule: {finding['rule_path']}:{finding['rule_line']}  pattern: {finding['pattern']}")
                    print(f"  code: {finding['text']}")
                if report["truncated"]:
                    print("More findings exist than the limit permits.")
                for error in report["errors"]:
                    print(f"{error['path']}: [{error['stage']}] {error['message']}", file=sys.stderr)
                    if error["rule_path"] and error["rule_path"] != error["path"]:
                        print(f"  rule: {error['rule_path']}", file=sys.stderr)
                if not report["complete"]:
                    print("Rule check incomplete; cannot report a passing result.", file=sys.stderr)
            return 0 if report["passed"] else 1
        elif args.command == "rule":
            if args.rule_command == "test":
                report = core.test_rule_cases(root, card=args.card, include_inactive=args.include_inactive,
                                              require_cases=args.require_cases)
                if args.json:
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                else:
                    print(f"Rule self-test: {report['status']}; configured {report['rules_configured']}/"
                          f"{report['rules_selected']}; cases run {report['cases_run']}")
                    for item in report["rules"]:
                        print(f"  {item['card_path']}: {item['status']}")
                        if item.get("reason"):
                            print(f"    {item['reason']}")
                        for case in item["cases"]:
                            print(f"    {case['name']}: {case['status']} (expected {case['expected']}, actual {case['actual']})")
                            if case.get("reason"):
                                print(f"      {case['reason']}")
                    for error in report["errors"]:
                        print(f"  {error['path']}: {error['message']}")
                return 0 if report["status"] in {"passed", "not_applicable"} else 1
            if args.rule_command == "propose":
                report = core.propose_rule(root, args.incident, title=args.title, summary=args.summary,
                                           language=args.language, pattern=args.pattern, cases=args.cases,
                                           scope=args.scope, severity=args.severity, rationale=args.rationale)
                if args.json:
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                else:
                    print(f"Draft created: {report['card_path']} (not enforced)")
                return 0
            report = (core.promote_rule(root, args.card, approve=args.approve) if args.rule_command == "promote"
                      else core.rule_readiness(root, args.card))
            successful = report.get("promoted", False) if args.rule_command == "promote" else report["ready"]
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"Rule {report['card_path']}: " + ("promoted; refresh index" if report.get("promoted") else
                      "ready for human approval" if report["ready"] else "not ready"))
                for issue in report["issues"]:
                    print(f"  [{issue['stage']}] {issue['path']}: {issue['message']}")
            return 0 if successful else 1
        elif args.command == "evidence":
            report = core.knowledge_evidence(root, args.path, symbol=args.symbol, depth=args.depth,
                                             limit=args.limit, include_inactive=args.include_inactive,
                                             include_static=not args.no_static)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"Knowledge evidence: {report['target']['path']} [{report['target']['state']}]")
                print(f"Affected cards: {len(report['affected_cards'])}/{report['affected_total']}")
                for card in report["affected_cards"]:
                    print(f"  {card['path']} [{card['status']}; depth {card['depth']}] — {card['title']}")
                    for link in card["chain"]:
                        print(f"    {link['card_path']}:{link['source_line']} -> {link['target_path']} "
                              f"[{link['relation']}; {link['freshness']}; {link['current_basis'] or 'unavailable'}]")
                print("Declared tests (not executed):")
                for test in report["declared_tests"]:
                    target = test["target_path"] + (f":{test['symbol']}" if test["symbol"] else "")
                    print(f"  {target} <- {test['card_path']}:{test['source_line']} [{test['freshness']}]")
                print("Static test candidates (not coverage proof):")
                for test in report["candidate_tests"]["items"]:
                    print(f"  {test['path']} [{test['confidence']}] -> {test['target_path']}")
                for issue in report["issues"]:
                    print(f"  Review: {issue['card_path']}:{issue['source_line']} [{issue['freshness']}; {issue['target_state']}]")
                for cycle in report["dependency_cycles"]:
                    print("  Knowledge dependency cycle: " + ", ".join(cycle))
                if report["depth_limited"] or report["result_limited"] or report["edge_limited"]:
                    print("Evidence output is bounded; omitted relations may exist.")
        elif args.command == "contract":
            if args.contract_command == "begin":
                report = core.begin_contract(root, args.task, scopes=args.scope, budget=args.budget,
                                             test_profile=args.test_profile)
            elif args.contract_command == "show":
                report = core.show_contract(root, args.id)
            else:
                report = core.verify_contract(root, args.id, run_tests=args.run_tests)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            elif args.contract_command == "verify":
                print(f"Contract {report['id']}: {report['status']}")
                for name, check in report["checks"].items():
                    print(f"  {name}: {check['status']}")
                    if check.get("reason"):
                        print(f"    {check['reason']}")
                for change in report.get("changes", []):
                    print(f"  {change['kind']}: {change['path']}" + (" [outside scope]" if not change["in_scope"] else ""))
                print(f"Receipt: {report['receipt_path']}")
            else:
                print(f"Contract {report['id']}: {report['task']}")
                print("Scopes: " + ", ".join(report["scopes"]))
                print(f"Baseline: {report['baseline_count']} files; test profile: {report['test_profile']}")
                for card in report["applicable_knowledge"]:
                    print(f"  {card['kind']}: {card['path']} — {card['title']}")
                print(f"Receipt: {report['receipt_path']}")
                print(report["context"], end="")
            if args.contract_command == "verify":
                return 0 if report["passed"] else 1
        elif args.command == "replay":
            if args.replay_command == "capture":
                report = core.capture_context(root, args.query, scope=args.scope, budget=args.budget,
                                              limit=args.limit, include_impact=not args.no_impact)
            elif args.replay_command == "show":
                report = core.show_context(root, args.id)
            else:
                report = core.verify_context(root, args.id, regenerate=args.regenerate)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            elif args.replay_command == "verify":
                print(f"Context receipt {report['id']}: {report['status']}")
                for source in report["sources"]:
                    print(f"  {source['status']}: {source['path']}")
                if report["regeneration"] is not None:
                    print(f"Regenerated text identical: {report['regeneration']['same_text']}")
            else:
                print(f"Receipt: {report['receipt_path']}")
                print(report["pack"]["text"], end="")
            if args.replay_command == "verify":
                return 0 if report["status"] == "unchanged" else 1
        elif args.command == "harness":
            action = args.harness_action
            if action == "start":
                result = core.start_task(root, args.task, scopes=args.scope, budget=args.budget,
                                         test_profile=args.test_profile, auto_tests=args.auto_tests)
            elif action == "list":
                result = core.list_tasks(root)
            elif action == "current":
                result = core.current_task(root)
            elif action == "show":
                result = core.show_task(root, args.id)
            elif action == "context":
                result = core.task_context_for_run(root, args.id)
            elif action == "pause":
                result = core.pause_task(root, args.id)
            elif action == "cancel":
                result = core.cancel_task(root, args.id)
            elif action == "resume":
                result = core.resume_task(root, args.id, recover_pending=args.recover_pending)
            elif action == "finish":
                result = core.finish_task(root, args.id, run_tests=args.run_tests)
            elif action in {"pre-write", "post-write"}:
                function = core.pre_write if action == "pre-write" else core.post_write
                result = function(root, args.id, args.path, operation_id=args.operation_id)
            elif action == "hook-config":
                result = core.hook_config(root, args.host, shell=args.shell, python=args.python)
            elif action == "mcp-config":
                result = core.mcp_config(root, format=args.format, python=args.python)
            else:
                raw = sys.stdin.buffer.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("Hook input exceeds the size bound")
                result = core.handle_hook(root, args.host, json.loads(raw))
                print(json.dumps(result, ensure_ascii=True))
                return 0
            print(json.dumps(result, ensure_ascii=True, indent=2))
            if action == "finish":
                return 0 if result["run"]["state"] == "completed" else 1
            if action == "pre-write":
                return 0 if result["decision"] == "allow" else 1
        elif args.command == "benchmark":
            report = core.benchmark_context(root, dataset=args.dataset, budget=args.budget, limit=args.limit)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"Retrieval benchmark: {report['task_count']} tasks, {report['budget']} characters, limit {report['limit']}")
                for strategy, metrics in report["summary"].items():
                    print(f"  {strategy}:")
                    for key, value in metrics.items():
                        print(f"    {key}: {value:.3f}" if value is not None else f"    {key}: n/a")
                print(report["limitations"])
        elif args.command == "search":
            results = core.search(root, args.query, scope=args.scope, kind=args.kind,
                                  limit=args.limit, include_drafts=args.include_drafts)
            if args.json:
                print(json.dumps([vars(result) for result in results], ensure_ascii=False, indent=2))
            else:
                for result in results:
                    print(f"{result.path}:{result.start_line}-{result.end_line} [{result.kind}] {result.title}")
                    if result.summary:
                        print(f"  {result.summary}")
        elif args.command == "context":
            if args.json:
                if args.refresh:
                    report = core.task_context_details(root, args.query, scope=args.scope, budget=args.budget,
                                                       limit=args.limit, include_impact=not args.no_impact,
                                                       strategy=args.strategy, record_usage=True)
                else:
                    report = core.context_details(root, args.query, scope=args.scope, budget=args.budget,
                                                  limit=args.limit, strategy=args.strategy)
                print(json.dumps(report, ensure_ascii=False, indent=2))
            elif args.refresh:
                pack = core.task_context(root, args.query, scope=args.scope, budget=args.budget,
                                         limit=args.limit, include_impact=not args.no_impact, strategy=args.strategy)
                print(pack, end="")
            else:
                pack = core.context(root, args.query, scope=args.scope, budget=args.budget, limit=args.limit,
                                    strategy=args.strategy)
                print(pack, end="")
        elif args.command == "symbols":
            results = core.find_symbols(root, args.query, path=args.path, kind=args.kind, limit=args.limit,
                                        language=args.language)
            if args.json:
                print(json.dumps([vars(result) for result in results], ensure_ascii=False, indent=2))
            else:
                for result in results:
                    label = result.kind if result.language == "python" else f"{result.language}/{result.kind}"
                    print(f"{result.path}:{result.start_line}-{result.end_line} [{label}] {result.qualified_name}")
        elif args.command == "dependencies":
            results = core.find_dependencies(root, args.path, direction=args.direction,
                                             include_unresolved=not args.local_only, limit=args.limit)
            if args.json:
                print(json.dumps([vars(result) for result in results], ensure_ascii=False, indent=2))
            else:
                for result in results:
                    if result.language == "python":
                        imported = (f"from {'.' * result.level}{result.module} import {result.name}"
                                    if result.kind == "from" else f"import {result.module}")
                        if result.alias:
                            imported += f" as {result.alias}"
                    else:
                        imported = f"{result.kind} {result.module}"
                        if result.name:
                            imported += f" :: {result.name}"
                        if result.alias:
                            imported += f" as {result.alias}"
                    destination = result.target_path or result.resolved_module or "(unresolved)"
                    print(f"{result.source_path}:{result.line} [{result.resolution}] {imported} -> {destination}")
                    if result.candidates:
                        print("  Candidates: " + ", ".join(result.candidates))
        elif args.command == "impact":
            report = core.analyze_impact(root, args.path, symbol=args.symbol, max_depth=args.depth,
                                         limit=args.limit, include_candidates=not args.indexed_only)
            if args.json:
                print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
            else:
                print(f"Static impact: {report.target_path}; {report.reachable_files} files within {report.max_depth} hops.")
                print("Review suggestions only; not a runtime call or complete impact graph.")
                for definition in report.symbol_definitions:
                    print(f"Symbol: {definition.path}:{definition.start_line}-{definition.end_line} {definition.qualified_name}")
                for item in report.results:
                    print(f"{item.path} [depth={item.depth}; min={item.minimum_depth}; {item.confidence}; {item.root_reference}]")
                    for edge in item.chain:
                        print(f"  {edge.source_path}:{edge.line} [{edge.resolution}] -> {edge.target_path}")
                if report.depth_limited:
                    print("Additional files may be reachable beyond the depth limit.")
                if report.result_limited:
                    print("More affected files exist within the depth limit than the result limit permits.")
                if report.target_parse_error:
                    print(f"Target AST unavailable: {report.target_parse_error}")
                print(f"Coverage: {report.indexed_source_files} indexed source files ({report.indexed_python_files} Python); "
                      f"{report.parse_errors} parse errors; {report.unavailable_parser_files} files without parser; "
                      f"{report.unresolved_references} unresolved records.")
        elif args.command == "add":
            body = args.body_file.read_text(encoding="utf-8") if args.body_file else sys.stdin.read()
            print(core.add_card(root, args.kind, args.title, args.summary, body,
                                scope=args.scope, status=args.status))
        elif args.command == "mcp":
            try:
                from .mcp_server import create_server
            except ModuleNotFoundError as exc:
                if exc.name != "mcp":
                    raise
                raise ValueError('Install MCP support with python -m pip install -e ".[mcp]"') from exc
            core.config_for(root)
            server = create_server(root, allow_drafts=args.allow_drafts, allow_contracts=args.allow_contracts,
                                   allow_replay=args.allow_replay, allow_harness=args.allow_harness)
            if args.upstream and not args.codex_home:
                raise ValueError("--upstream requires --codex-home")
            if args.codex_home:
                from .mcp_bridge import register_bridge
                register_bridge(server, root, args.codex_home.resolve(), args.upstream)
            server.run(transport="stdio")
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"ckb: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

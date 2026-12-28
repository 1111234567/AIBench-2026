"""AIBench-2026 Apex v10.0 Unified CLI Entrypoint (prepare / serve-oracle / serve-ui / grade / audit-security / run / list-bank / init-config / aggregate)."""

from __future__ import annotations

import argparse
import json
import secrets
from pathlib import Path
from typing import Any


def _parse_domains_arg(raw_domains: list[str] | None) -> list[str] | None:
    if not raw_domains:
        return None
    out: list[str] = []
    for item in raw_domains:
        for tok in str(item).split(","):
            t = tok.strip().upper()
            if t and t not in out:
                out.append(t)
    return out or None


def _build_bank_cli_payload(domains: list[str] | None) -> dict[str, Any]:
    """Compute Apex v10.0 11-task / 7-domain / 1,000-pt catalog summary on 100% pure Python stdlib."""
    from engine.apex import (
        APEX_BY_ID,
        APEX_CATALOG,
        APEX_V10_BY_DOMAIN,
        APEX_V10_DOMAINS,
        APEX_V10_UI_ITEM_IDS,
    )

    if domains is None:
        selected_domains = list(APEX_V10_DOMAINS)
    else:
        req: set[str] = set()
        for raw in domains:
            d = str(raw).strip().upper()
            if d not in APEX_V10_DOMAINS:
                raise SystemExit(
                    f"Unknown Apex v10.0 domain {raw!r}; expected one of {APEX_V10_DOMAINS}"
                )
            req.add(d)
        selected_domains = [d for d in APEX_V10_DOMAINS if d in req]

    items = [entry for entry in APEX_CATALOG if entry["domain"] in selected_domains]
    non_ui_items = [it for it in items if it["item_id"] not in APEX_V10_UI_ITEM_IDS]
    ui_items = [it for it in items if it["item_id"] in APEX_V10_UI_ITEM_IDS]
    max_total = sum(int(it["max_points"]) for it in items)
    non_ui_max = sum(int(it["max_points"]) for it in non_ui_items)
    ui_max = sum(int(it["max_points"]) for it in ui_items)

    per_domain: dict[str, Any] = {}
    for dom in selected_domains:
        d_ids = list(APEX_V10_BY_DOMAIN[dom])
        d_entries = [APEX_BY_ID[iid] for iid in d_ids]
        per_domain[dom] = {
            "count": len(d_ids),
            "max_points": sum(int(e["max_points"]) for e in d_entries),
            "items": [
                {
                    "item_id": e["item_id"],
                    "tier": e["tier_label"],
                    "max_points": int(e["max_points"]),
                    "requires_oracle": bool(e.get("requires_oracle", False)),
                    "requires_sandbox": bool(e.get("requires_sandbox", False)),
                    "requires_ui": bool(e.get("requires_ui", False)),
                    "title": e["title"],
                }
                for e in d_entries
            ],
        }

    return {
        "suite": "apex",
        "suite_version": "10.0",
        "total_items": len(items),
        "non_ui_items": len(non_ui_items),
        "embedded_visual_items": [it["item_id"] for it in ui_items],
        "n_domains": len(selected_domains),
        "domains": selected_domains,
        "max_total": max_total,
        "non_ui_max": non_ui_max,
        "ui_max": ui_max,
        "per_domain": per_domain,
    }


def main() -> None:
    from engine import __version__

    parser = argparse.ArgumentParser(
        description="AIBench-2026 Apex v10.0: 7-Domain, 11-Task (1,000 pts) Anti-Saturation Intelligence Benchmark Suite"
    )
    parser.add_argument("--version", action="version", version=f"aibench-2026 {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Generate fresh seed-parameterized Apex v10.0 exam workspace & sealed secret")
    p_prep.add_argument("--workspace", type=Path, required=True, help="Candidate task workspace path")
    p_prep.add_argument("--secret", type=Path, required=True, help="Out-of-workspace sealed secret JSON path")
    p_prep.add_argument("--seed", type=str, default="", help="Optional deterministic master seed")
    p_prep.add_argument("--oracle-port", type=int, default=18981)
    p_prep.add_argument("--ui-port", type=int, default=18982)
    p_prep.add_argument(
        "--suite",
        choices=["apex"],
        default="apex",
        help="Benchmark suite (default: apex)",
    )
    p_prep.add_argument(
        "--domains",
        nargs="*",
        default=None,
        help="Optional subset of Apex v10.0 domains (space- or comma-separated)",
    )

    p_ora = sub.add_parser("serve-oracle", help="Start authoritative black-box Apex v10.0 Oracle server (APEX-E1)")
    p_ora.add_argument("--secret", type=Path, required=True)
    p_ora.add_argument("--log", type=Path, required=True)
    p_ora.add_argument("--host", default="127.0.0.1")
    p_ora.add_argument("--port", type=int, default=18981)

    p_ui = sub.add_parser("serve-ui", help="Start stateful PNG-rendered Apex v10.0 UI Sandbox server (APEX-V1 & APEX-V2)")
    p_ui.add_argument("--secret", type=Path, required=True)
    p_ui.add_argument("--log", type=Path, required=True)
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=18982)

    p_grd = sub.add_parser("grade", help="Grade Apex v10.0 submissions & server logs, generating 7-domain charts")
    p_grd.add_argument("--workspace", type=Path, required=True)
    p_grd.add_argument("--secret", type=Path, required=True)
    p_grd.add_argument("--oracle-log", type=Path, required=True)
    p_grd.add_argument(
        "--ui-log",
        type=str,
        default="",
        help="Optional signed UI sandbox log path (required when grading APEX-V1 / APEX-V2)",
    )
    p_grd.add_argument("--out-dir", type=Path, required=True)
    p_grd.add_argument("--label", type=str, default="Evaluated Agent (Model + Harness)")
    p_grd.add_argument("--transcripts", type=Path, nargs="*", default=None)

    sub.add_parser("audit-security", help="Run 22-check pure-stdlib automated red-team exploit & sandbox resistance audit")

    p_run = sub.add_parser(
        "run",
        aliases=["run-matrix"],
        help="Run multi-candidate Apex v10.0 evaluation matrix",
    )
    p_run.add_argument("--config", type=Path, required=True, help="Matrix configuration JSON path")
    p_run.add_argument(
        "--out-dir",
        "--out",
        dest="out_dir",
        type=Path,
        required=True,
        help="Output directory for runs, scorecards, and summary",
    )
    p_run.add_argument("--concurrency", type=int, default=1, help="Max concurrent non-UI candidate runs (default: 1)")
    p_run.add_argument("--mode", choices=["full"], default=None, help="Execution mode (default: full)")
    p_run.add_argument("--resume", action="store_true", help="Resume from completed runs in out-dir/run_state.json")
    p_run.add_argument("--force-resume", action="store_true", help="Allow --resume even if config_hash changed")
    p_run.add_argument("--dry-run", action="store_true", help="Print planned runs, item counts, and cost estimate without executing")
    p_run.add_argument("--skip-aggregate", action="store_true", help="Skip matrix aggregation and chart generation (pure stdlib)")
    p_run.add_argument("--max-cost-usd", type=float, default=None, help="Cumulative USD cost budget kill-switch across matrix runs")

    p_bank = sub.add_parser(
        "list-bank",
        aliases=["list-tasks"],
        help="Inspect the 11-task / 7-domain / 1,000-pt Apex v10.0 catalog (pure stdlib)",
    )
    p_bank.add_argument(
        "--domains",
        nargs="*",
        default=None,
        help="Optional subset of Apex v10.0 domains (space- or comma-separated)",
    )

    p_init = sub.add_parser("init-config", help="Write a starter Apex v10.0 matrix configuration JSON template")
    p_init.add_argument("--out", type=Path, required=True, help="Output config JSON path")
    p_init.add_argument(
        "--preset",
        choices=["apex", "api", "cli", "harness-ablation"],
        default="apex",
        help="Configuration preset template (default: apex)",
    )

    p_agg = sub.add_parser(
        "aggregate",
        help="Re-aggregate an existing Apex v10.0 matrix run directory into leaderboards & 7-domain charts",
    )
    p_agg.add_argument("--run-dir", type=Path, required=True, help="Directory containing run_state.json and runs/")
    p_agg.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to --run-dir)")

    args = parser.parse_args()

    if args.cmd == "prepare":
        from engine.generator import prepare_benchmark

        seed = args.seed or secrets.token_hex(16)
        domains = _parse_domains_arg(args.domains)
        prepare_benchmark(
            seed,
            args.workspace,
            args.secret,
            args.oracle_port,
            args.ui_port,
            suite=args.suite,
            domains=domains,
        )
        print(f"Prepared clean exam workspace ({args.suite}) at: {args.workspace}")
        print(f"Sealed evaluator secret written to: {args.secret}")

    elif args.cmd == "serve-oracle":
        from engine.oracle_server import run_oracle_server

        run_oracle_server(args.secret, args.log, args.host, args.port)

    elif args.cmd == "serve-ui":
        from engine.ui_server import run_ui_server

        run_ui_server(args.secret, args.log, args.host, args.port)

    elif args.cmd == "grade":
        from engine.grader import grade_all
        from engine.radar_chart import generate_html_dashboard, generate_png_chart, generate_svg_chart

        ui_log_arg = Path(args.ui_log) if str(args.ui_log).strip() else None
        report = grade_all(
            args.workspace,
            args.secret,
            args.oracle_log,
            ui_log_arg,
            args.label,
            transcript_paths=args.transcripts,
        )
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / "scorecard.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        svg_txt = generate_svg_chart(report, args.out_dir / "dimension_chart.svg")
        generate_png_chart(report, args.out_dir / "dimension_chart.png")
        generate_html_dashboard(report, svg_txt, args.out_dir / "dashboard.html")
        print(json.dumps(report, indent=2, ensure_ascii=False))

    elif args.cmd == "audit-security":
        from engine.security_audit import run_security_audit

        res = run_security_audit()
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.cmd in ("run", "run-matrix"):
        from engine.orchestrator import run_matrix

        cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
        summary = run_matrix(
            cfg,
            args.out_dir,
            concurrency=args.concurrency,
            resume=args.resume,
            mode_override=args.mode,
            force_resume=args.force_resume,
            dry_run=args.dry_run,
            skip_aggregate=args.skip_aggregate,
            max_cost_usd=args.max_cost_usd,
        )
        if args.dry_run:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return
        n_failed = int(summary.get("n_failed_runs", 0))
        n_completed = int(
            summary.get(
                "n_completed_runs",
                sum(int(t.get("n_seeds", 0)) for t in summary.get("tiers", []) if isinstance(t, dict)),
            )
        )
        n_skipped_budget = int(
            summary.get("n_skipped_budget", summary.get("n_skipped_budget_runs", 0))
        )
        run_ok = bool(summary.get("ok", True)) and n_failed == 0 and n_completed > 0
        compact: dict[str, Any] = {
            "ok": run_ok,
            "schema_version": summary.get("schema_version"),
            "suite": "apex",
            "suite_version": "10.0",
            "config_hash": summary.get("config_hash"),
            "out_dir": str(args.out_dir),
            "active_domains": summary.get("active_domains"),
            "n_completed_runs": n_completed,
            "n_failed_runs": n_failed,
            "n_skipped_budget": n_skipped_budget,
            "cost_summary": summary.get("cost_summary"),
            "candidates": [
                {
                    "candidate_id": t["candidate_id"],
                    "track_b_mean": t["track_b"]["mean"],
                    "track_a_mean": t["track_a"]["mean"] if t.get("track_a") else None,
                    "disqualified": t["disqualified"],
                    "isolation_verified": t["isolation_verified"],
                }
                for t in summary.get("tiers", [])
            ],
        }
        print(json.dumps(compact, indent=2, ensure_ascii=False))
        if not compact["ok"]:
            raise SystemExit(1)

    elif args.cmd in ("list-bank", "list-tasks"):
        domains = _parse_domains_arg(args.domains)
        print(json.dumps(_build_bank_cli_payload(domains), indent=2, ensure_ascii=False))

    elif args.cmd == "init-config":
        from engine.orchestrator import build_config_preset

        cfg = build_config_preset(args.preset)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {args.preset} config template to: {args.out}")

    elif args.cmd == "aggregate":
        try:
            from engine.aggregator import aggregate_matrix
        except ImportError as exc:
            raise SystemExit(
                "Error: 'aggregate' requires optional stats dependencies (numpy, scipy). "
                "Install them with: pip install numpy scipy"
            ) from exc

        out_d = args.out_dir or args.run_dir
        summary = aggregate_matrix(args.run_dir, out_d)
        print(
            json.dumps(
                {
                    "ok": True,
                    "out_dir": str(out_d),
                    "n_candidates": summary.get("n_candidates"),
                    "active_domains": summary.get("active_domains"),
                },
                indent=2,
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()

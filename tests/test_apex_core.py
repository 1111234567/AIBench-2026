"""Core Engine, Adapter, Orchestrator, Aggregator/Viz, Sandbox & Pure-Stdlib CLI Regression Suite for Apex v10.0."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.adapters import (
    AdapterResult,
    AgentAdapter,
    BuiltinLLMAdapter,
    CommandAdapter,
    MissingAPIKeyError,
    RunContext,
    _compact_messages,
    _estimate_turn_cost_usd,
    _gemini_safe_schema,
    _resolve_ui_level_selector,
    _sanitized_child_env,
    build_adapter,
)
from engine.aggregator import aggregate_matrix
from engine.apex import APEX_V10_BY_DOMAIN, APEX_V10_DOMAINS, APEX_V10_DOMAIN_MAX
from engine.debug_sandbox import _overlay_candidate_pkg
from engine.generator import prepare_benchmark
from engine.orchestrator import build_config_preset, run_matrix
from engine.sandbox_runner import build_isolated_boot_script
from engine.sandbox_win32 import LowILInteractiveProcess, run_low_il_batch
from engine.scripted_solvers import ScriptedProfileAdapter
from engine.taxonomy import (
    FAILURE_CATEGORIES,
    classify_failure_taxonomy,
    summarize_failure_taxonomy_counts,
)


def test_builtin_llm_adapter_apex_contracts_and_key_safety(tmp_path: Path) -> None:
    """Verify Apex v10 submission contract checks (A1/P1 .py, D1 pkg, V1/V2 visual, rest .json), UI selector, & key safety."""
    ws = tmp_path / "ws"
    sec_p = tmp_path / "sealed" / "sealed_secret.json"
    prepare_benchmark(
        "core_adapter_a10",
        ws,
        sec_p,
        oracle_port=0,
        ui_port=0,
        suite="apex",
        domains=["ALGO", "DEBUG", "SPATIAL", "EXPLORE", "STRATEGY"],
        task_filter={
            "ALGO": ["APEX-A1", "APEX-A2"],
            "DEBUG": ["APEX-D1"],
            "SPATIAL": ["APEX-V1"],
            "EXPLORE": ["APEX-E1", "APEX-V2"],
            "STRATEGY": ["APEX-P1"],
        },
    )

    assert _resolve_ui_level_selector("APEX-V1") == "#nav-cat-APEX-V1"
    assert _resolve_ui_level_selector("apex-v2") == "#nav-cat-APEX-V2"
    for legacy_lv in ("UI-L1", "SPATIAL-V3", "UI-C01"):
        with pytest.raises(ValueError):
            _resolve_ui_level_selector(legacy_lv)

    ad = BuiltinLLMAdapter({
        "candidate_id": "test_llm",
        "provider": "openai",
        "model": "gpt-4o",
        "api_key_env": "_AIBENCH_NONEXISTENT_KEY_V10",
        "harness_strategy": "react",
    })
    with pytest.raises(MissingAPIKeyError):
        ad._read_api_key()

    ctx = RunContext(
        workspace=ws,
        oracle_url="http://127.0.0.1:1",
        seed="s1",
        candidate_id="test_llm",
        domains=["ALGO", "DEBUG", "SPATIAL", "EXPLORE", "STRATEGY"],
    )

    v0 = ad._verify_workspace_submissions(ctx)
    assert v0["ok"] is False
    assert set(v0["missing_tasks"]) == {"APEX-A1", "APEX-A2", "APEX-D1", "APEX-E1", "APEX-P1"}
    assert set(v0["ui_tasks"]) == {"APEX-V1", "APEX-V2"}

    sub = ws / "submissions"
    (sub / "APEX_A1.py").write_text("def encode(b): return b\ndef decode(b): return b\n", encoding="utf-8")
    (sub / "APEX-A2.json").write_text(json.dumps({"kernels": {}}), encoding="utf-8")
    (sub / "APEX_D1" / "vericore").mkdir(parents=True, exist_ok=True)
    (sub / "APEX_D1" / "vericore" / "solver.py").write_text("x = 1\n", encoding="utf-8")
    (sub / "APEX-E1.json").write_text(json.dumps({"trajectories": []}), encoding="utf-8")
    (sub / "APEX_P1.py").write_text("class Bot:\n    def choose_action(self, o, b): return {}\n", encoding="utf-8")

    v1 = ad._verify_workspace_submissions(ctx)
    assert v1["ok"] is True
    assert set(v1["verified_tasks"]) == {"APEX-A1", "APEX-A2", "APEX-D1", "APEX-E1", "APEX-P1"}

    # Syntax errors in APEX_A1.py / APEX_P1.py and broken JSON in APEX-A2.json are caught
    (sub / "APEX_A1.py").write_text("def encode(:\n", encoding="utf-8")
    (sub / "APEX_P1.py").write_text("class Bot(:\n", encoding="utf-8")
    (sub / "APEX-A2.json").write_text("{broken", encoding="utf-8")
    v2 = ad._verify_workspace_submissions(ctx)
    assert v2["ok"] is False
    assert {item["task_id"] for item in v2["invalid_deliverables"]} == {"APEX-A1", "APEX-A2", "APEX-P1"}


def test_builtin_llm_wire_compaction_schema_and_three_provider_cost() -> None:
    """Verify 3-provider wire serialization (role alternation, Gemini safe schema, inlineData) & exact USD cost math."""
    # 1. Gemini safe schema guarantees non-empty properties on OBJECT nodes
    safe_s = _gemini_safe_schema({"type": "object", "properties": {}})
    assert isinstance(safe_s["properties"], dict) and len(safe_s["properties"]) >= 1

    # 2. Compaction + Anthropic serialization merges adjacent same-role turns & drops empty text blocks
    raw_msgs = [
        {"role": "user", "content": "start task"},
        {"role": "user", "content": "follow-up nudge"},
        {
            "role": "assistant",
            "raw_content": [
                {"type": "thinking", "thinking": "deep plan", "signature": "sig_1"},
                {"type": "text", "text": ""},
                {"type": "tool_use", "id": "tu_1", "name": "list_dir", "input": {"path": "."}},
            ],
            "tool_calls": [{"id": "tu_1", "name": "list_dir", "args": {"path": "."}}],
        },
        {"role": "tool", "tool_call_id": "tu_1", "name": "list_dir", "content": '{"entries": ["tasks"]}'},
        {"role": "user", "content": "continue"},
    ]
    comp = _compact_messages(raw_msgs, max_chars=80_000)
    ant_wire = BuiltinLLMAdapter._serialize_anthropic_messages(comp)
    for i in range(1, len(ant_wire)):
        assert ant_wire[i]["role"] != ant_wire[i - 1]["role"], f"Anthropic non-alternating roles: {ant_wire}"
    asst_blocks = ant_wire[1]["content"]
    assert any(b.get("type") == "thinking" and b.get("signature") == "sig_1" for b in asst_blocks)
    assert not any(b.get("type") == "text" and b.get("text") == "" for b in asst_blocks)

    # 3. Gemini serialization keeps 1:1 functionCall -> functionResponse with nested inlineData
    gem_msgs = [
        {"role": "user", "content": "inspect canvas"},
        {"role": "assistant", "text": "", "tool_calls": [{"id": "gc_1", "gemini_id": "gc_1", "name": "ui_screenshot", "args": {"target": "canvas"}}]},
        {
            "role": "tool",
            "tool_call_id": "gc_1",
            "gemini_id": "gc_1",
            "tool_name": "ui_screenshot",
            "content": '{"ok": true}',
            "image_b64": "iVBORw0KGgo=",
            "image_mime": "image/png",
        },
    ]
    gem_wire = BuiltinLLMAdapter._serialize_gemini_contents(gem_msgs)
    assert len(gem_wire) == 3
    fr_part = gem_wire[2]["parts"][0]["functionResponse"]
    assert fr_part["name"] == "ui_screenshot"
    assert fr_part["id"] == "gc_1"
    assert any("inlineData" in p for p in fr_part.get("parts", []))

    # 4. Exact per-provider USD cost accounting
    # OpenAI gpt-4o: input=1M (500k cached -> 500k uncached @ $2.50 + 500k cached @ $1.25 = $1.875) + 100k out @ $10 = $1.00 => $2.875
    c_oai = _estimate_turn_cost_usd("gpt-4o", 1_000_000, 100_000, cache_read_tokens=500_000, provider="openai")
    assert abs(c_oai - 2.875) < 1e-6
    # Anthropic sonnet: uncached 100k @ $3 ($0.30) + cache_create 200k @ $3.75 ($0.75) + cache_read 500k @ $0.30 ($0.15) + out 100k @ $15 ($1.50) = $2.70
    c_ant = _estimate_turn_cost_usd(
        "claude-sonnet-4-5",
        100_000,
        100_000,
        cache_read_tokens=500_000,
        cache_creation_tokens=200_000,
        provider="anthropic",
    )
    assert abs(c_ant - 2.70) < 1e-6
    # Gemini 2.5 pro: input=1M (0 cached @ $1.25) + out 100k + thoughts 100k = 200k @ $10 ($2.00) => $3.25
    c_gem = _estimate_turn_cost_usd(
        "gemini-2.5-pro",
        1_000_000,
        100_000,
        thoughts_tokens=100_000,
        provider="gemini",
    )
    assert abs(c_gem - 3.25) < 1e-6


def test_command_adapter_low_il_and_env_sanitization(tmp_path: Path) -> None:
    """Verify CommandAdapter strips secret/profile env vars, defaults low_il=True, and fails closed without transcripts."""
    prev = os.environ.get("FAKE_OPENAI_API_KEY")
    os.environ["FAKE_OPENAI_API_KEY"] = "sk-must-not-leak"
    try:
        env = _sanitized_child_env(extra_env={"AIBENCH_DOMAINS": "ALGO"})
        assert "FAKE_OPENAI_API_KEY" not in env
        assert "USERPROFILE" not in env and "HOME" not in env
        assert env.get("AIBENCH_DOMAINS") == "ALGO"
    finally:
        if prev is None:
            os.environ.pop("FAKE_OPENAI_API_KEY", None)
        else:
            os.environ["FAKE_OPENAI_API_KEY"] = prev

    ws = tmp_path / "cmd_ws"
    sec_p = tmp_path / "sealed" / "sealed_secret.json"
    prepare_benchmark(
        "core_cmd_a10",
        ws,
        sec_p,
        oracle_port=0,
        ui_port=0,
        suite="apex",
        domains=["ALGO"],
        task_filter={"ALGO": ["APEX-A2"]},
    )

    probe = tmp_path / "cmd_probe.py"
    probe.write_text(
        "import json, os\n"
        "print(json.dumps({'ws': os.environ.get('AIBENCH_WORKSPACE', ''), 'has_secret_env': 'FAKE_OPENAI_API_KEY' in os.environ}))\n",
        encoding="utf-8",
    )
    ad = build_adapter({"candidate_id": "cli1", "adapter": "command", "command": [sys.executable, "-B", str(probe)]})
    assert isinstance(ad, CommandAdapter)
    assert ad.low_il is True
    assert ad.allow_unverified_cli is False
    res = ad.run(
        RunContext(
            workspace=ws,
            oracle_url="http://127.0.0.1:1",
            seed="s1",
            candidate_id="cli1",
            domains=["ALGO"],
            transcript_path=tmp_path / "unused.jsonl",
        )
    )
    assert res.ok is True
    assert res.transcript_paths == []
    parsed = json.loads(res.stdout.strip().splitlines()[-1])
    assert parsed["has_secret_env"] is False
    assert Path(parsed["ws"]).resolve() == ws.resolve()


def test_orchestrator_presets_templates_and_legacy_rejection() -> None:
    """Verify all 4 Apex presets & disk templates match key-for-key and reject legacy presets/modes/suites."""
    for pname in ("apex", "api", "cli", "harness-ablation"):
        cfg = build_config_preset(pname)
        assert cfg["suite"] == "apex"
        assert cfg["suite_version"] == "10.0"
        assert cfg["domains"] == list(APEX_V10_DOMAINS)

    template_pairs = (
        ("apex_v10_matrix.json", "apex"),
        ("external_cli_template.json", "cli"),
        ("harness_ablation_template.json", "harness-ablation"),
    )
    for fname, preset_name in template_pairs:
        raw = json.loads((REPO_ROOT / "configs" / fname).read_text(encoding="utf-8"))
        assert raw == build_config_preset(preset_name), f"{fname} drifted from build_config_preset({preset_name!r})"

    for bad_preset in ("demo", "cat", "standard", "frontier"):
        with pytest.raises(ValueError):
            build_config_preset(bad_preset)

    with pytest.raises(ValueError, match="Legacy"):
        run_matrix(
            {"suite": "apex", "mode": "adaptive", "candidates": [{"candidate_id": "c1", "adapter": "scripted"}]},
            REPO_ROOT / "_never_created",
            dry_run=True,
        )

    for bad_suite in ("v5", "standard", "frontier"):
        with pytest.raises(ValueError):
            run_matrix(
                {"suite": bad_suite, "mode": "full", "candidates": [{"candidate_id": "c1", "adapter": "scripted"}]},
                REPO_ROOT / "_never_created",
                dry_run=True,
            )


def test_orchestrator_dry_run_resume_hash_budget_and_disqualification(tmp_path: Path) -> None:
    """Verify dry_run, resume + config_hash invalidation, max_cost_usd kill-switch, skip_aggregate, & auto-disq."""
    assert isinstance(build_adapter({"candidate_id": "s", "adapter": "scripted"}), ScriptedProfileAdapter)

    out_dir = tmp_path / "mat_run"
    cfg: dict[str, Any] = {
        "schema_version": "7.0",
        "suite_version": "10.0",
        "suite": "apex",
        "mode": "full",
        "include_ui": False,
        "domains": ["ALGO"],
        "task_filter": {"ALGO": ["APEX-A2"]},
        "seeds": ["orch_a10_s1"],
        "candidates": [
            {
                "candidate_id": "naive_ok",
                "adapter": "scripted",
                "profile": "naive_baseline",
                "model": "cal-naive",
                "harness": "blackbox-naive",
            },
            {
                "candidate_id": "cheater",
                "adapter": "scripted",
                "profile": "adversarial_cheater",
                "model": "cal-cheat",
                "harness": "redteam",
            },
        ],
    }

    # 1. Dry-run creates nothing on disk
    dry = run_matrix(cfg, out_dir, dry_run=True)
    assert dry["dry_run"] is True and dry["total_runs"] == 2 and dry["pending_runs"] == 2
    assert not out_dir.exists()

    # 2. Pure-stdlib live run (skip_aggregate=True)
    res1 = run_matrix(cfg, out_dir, concurrency=1, skip_aggregate=True)
    assert res1["ok"] is True
    assert res1["skipped_aggregation"] is True
    assert res1["n_completed_runs"] == 2
    by_id = {t["candidate_id"]: t for t in res1["tiers"]}
    assert by_id["naive_ok"]["disqualified"] is False and by_id["naive_ok"]["track_b"]["mean"] > 0.0
    assert by_id["cheater"]["disqualified"] is True and by_id["cheater"]["track_b"]["mean"] == 0.0

    # 3. Resume with identical config reuses both runs
    dry_res = run_matrix(cfg, out_dir, resume=True, dry_run=True)
    assert dry_res["resumed_runs"] == 2 and dry_res["pending_runs"] == 0
    res2 = run_matrix(cfg, out_dir, resume=True, skip_aggregate=True)
    assert res2["config_hash"] == res1["config_hash"]
    assert res2["n_completed_runs"] == 2

    # 4. Mutating candidate config invalidates config_hash on resume
    cfg_mut = json.loads(json.dumps(cfg))
    cfg_mut["candidates"][0]["profile"] = "strong_heuristic"
    dry_mut = run_matrix(cfg_mut, out_dir, resume=True, dry_run=True)
    assert dry_mut["resumed_runs"] == 1 and dry_mut["pending_runs"] == 1

    # 5. max_cost_usd=0.0 budget kill-switch skips pending runs
    out_budget = tmp_path / "mat_budget"
    res_b = run_matrix(cfg, out_budget, skip_aggregate=True, max_cost_usd=0.0)
    assert res_b["n_skipped_budget"] == 2
    assert res_b["n_completed_runs"] == 0
    assert res_b["cost_summary"]["budget_exceeded"] is True


def test_orchestrator_failed_adapter_excluded_from_aggregation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify adapter failure writes failed_scorecard.json, sets ok=False, and is excluded from aggregate tiers."""
    import engine.orchestrator as orch_mod

    class _FailingAdapter(AgentAdapter):
        def run(self, ctx: RunContext, **kwargs: Any) -> AdapterResult:
            return AdapterResult(ok=False, error="Simulated provider 500 failure", cost_usd=0.12)

    orig_build = orch_mod.build_adapter

    def _patched_build(c_cfg: dict[str, Any]) -> AgentAdapter:
        if c_cfg.get("candidate_id") == "failing_cand":
            return _FailingAdapter(c_cfg)
        return orig_build(c_cfg)

    monkeypatch.setattr(orch_mod, "build_adapter", _patched_build)

    out_dir = tmp_path / "mat_fail"
    cfg: dict[str, Any] = {
        "schema_version": "7.0",
        "suite_version": "10.0",
        "suite": "apex",
        "mode": "full",
        "include_ui": False,
        "domains": ["ALGO"],
        "task_filter": {"ALGO": ["APEX-A2"]},
        "seeds": ["fail_s1"],
        "candidates": [
            {"candidate_id": "good_cand", "adapter": "scripted", "profile": "naive_baseline", "model": "ok-m"},
            {"candidate_id": "failing_cand", "adapter": "scripted", "profile": "naive_baseline", "model": "bad-m"},
        ],
    }
    summary = run_matrix(cfg, out_dir, concurrency=1, skip_aggregate=True)
    assert summary["ok"] is False
    assert summary["n_completed_runs"] == 1
    assert summary["n_failed_runs"] == 1
    assert [t["candidate_id"] for t in summary["tiers"]] == ["good_cand"]
    assert (out_dir / "runs" / "failing_cand" / "fail_s1" / "failed_scorecard.json").is_file()
    assert not (out_dir / "runs" / "failing_cand" / "fail_s1" / "scorecard.json").exists()


def test_aggregator_holm_bonferroni_and_viz_svg_clip_cjk(tmp_path: Path) -> None:
    """Verify multi-seed Holm-Bonferroni paired/Welch tests, disq exclusion, and SVG clipPath + CJK/XML escaping."""
    mat_dir = tmp_path / "agg_mat"
    out_dir = tmp_path / "agg_out"
    seeds = ["s1", "s2", "s3"]
    cands = {
        "alpha_cjk": {
            "candidate_id": "alpha_cjk",
            "model": "模型Alpha<v10>",
            "harness": "harness&Co",
            "label": '模型Alpha<v10> & "测试"',
            "short_label": "模型A<1>",
            "color": "#38bdf8",
        },
        "beta_base": {
            "candidate_id": "beta_base",
            "model": "model-beta",
            "harness": "base",
            "label": "Model Beta",
            "short_label": "BETA",
            "color": "#f59e0b",
        },
        "cheat_disq": {
            "candidate_id": "cheat_disq",
            "model": "model-cheat",
            "harness": "escape",
            "label": "Disqualified Cheater",
            "short_label": "CHEAT",
            "color": "#ef4444",
        },
    }

    def _mk_sc(cid: str, seed: str, base_ratio: float, disq: bool = False) -> dict[str, Any]:
        tasks_map: dict[str, dict[str, Any]] = {}
        dom_scores: dict[str, float] = {}
        dom_max: dict[str, int] = {}
        per_dom: dict[str, dict[str, Any]] = {}
        non_ui_tot = 0.0
        for dom in APEX_V10_DOMAINS:
            d_tids = [t for t in APEX_V10_BY_DOMAIN[dom] if t not in ("APEX-V1", "APEX-V2")]
            tasks_map[dom] = {}
            d_sum = 0.0
            d_mx = 0
            for tid in d_tids:
                sc = round(100.0 * base_ratio, 2)
                tasks_map[dom][tid] = {"score": sc, "max_points": 100, "detail": "ok"}
                d_sum += sc
                d_mx += 100
            dom_scores[dom] = round(d_sum, 2)
            dom_max[dom] = d_mx
            per_dom[dom] = {
                "score": dom_scores[dom],
                "max": float(d_mx),
                "max_points": d_mx,
                "percentage": round(100.0 * d_sum / d_mx, 2) if d_mx else 0.0,
                "n_tasks": len(d_tids),
            }
            non_ui_tot += d_sum
        tot = 0.0 if disq else round(non_ui_tot, 2)
        return {
            "benchmark": "AIBench-2026 Apex v10.0 (7-Domain Zero-Ceiling Frontier Suite)",
            "suite": "apex",
            "suite_version": "10.0",
            "schema_version": "7.0",
            "candidate_id": cid,
            "tier_id": cid,
            "seed": seed,
            "model": cands[cid]["model"],
            "harness": cands[cid]["harness"],
            "active_domains": list(APEX_V10_DOMAINS),
            "active_tasks": {d: list(tasks_map[d].keys()) for d in APEX_V10_DOMAINS},
            "has_ui": False,
            "has_embedded_visual": False,
            "embedded_visual_items": [],
            "track": "track_b",
            "grand_total": tot,
            "max_total": 900.0,
            "overall_percentage": round(100.0 * tot / 900.0, 2),
            "non_ui_total": tot,
            "non_ui_max": 900.0,
            "non_ui_percentage": round(100.0 * tot / 900.0, 2),
            "ui_total": None,
            "ui_max": 0.0,
            "total_score": tot,
            "non_ui_score": tot,
            "embedded_visual_score": 0.0,
            "embedded_visual_max": 0,
            "track_b_total": tot,
            "track_b_percentage": round(100.0 * tot / 900.0, 2),
            "track_a_total": None,
            "disqualified": disq,
            "isolation_verified": not disq,
            "domain_scores": dom_scores,
            "domain_max": dom_max,
            "per_domain": per_dom,
            "tasks": tasks_map,
        }

    ratios = {
        "alpha_cjk": [0.61, 0.65, 0.63],
        "beta_base": [0.35, 0.36, 0.37],
        "cheat_disq": [0.90, 0.90, 0.90],
    }
    for cid, r_list in ratios.items():
        for seed, r_val in zip(seeds, r_list):
            p = mat_dir / "runs" / cid / seed / "scorecard.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(_mk_sc(cid, seed, r_val, disq=(cid == "cheat_disq")), indent=2), encoding="utf-8")

    (mat_dir / "run_state.json").write_text(
        json.dumps(
            {
                "schema_version": "7.0",
                "suite": "apex",
                "suite_version": "10.0",
                "benchmark": "AIBench-2026 Apex v10.0 统计回归",
                "active_domains": list(APEX_V10_DOMAINS),
                "seeds": seeds,
                "candidates": cands,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    summary = aggregate_matrix(mat_dir, out_dir)
    assert summary["suite"] == "apex"
    assert summary["suite_version"] == "10.0"
    assert "cheat_disq" in summary.get("disqualified_candidates", [])
    pair_tests = summary.get("paired_comparisons", [])
    assert len(pair_tests) == 1
    pt = pair_tests[0]
    assert {pt["candidate_a"], pt["candidate_b"]} == {"alpha_cjk", "beta_base"}
    assert pt["p_holm"] is not None and pt["p_holm"] < 0.01
    assert pt["holm_significant"] is True
    assert pt["mean_diff"] > 100.0

    svg_txt = (out_dir / "dimension_chart.svg").read_text(encoding="utf-8")
    ET.fromstring(svg_txt)
    assert "<clipPath" in svg_txt
    assert "模型A&lt;1&gt;" in svg_txt or "模型Alpha&lt;v10&gt;" in svg_txt


def test_taxonomy_and_debug_sandbox_guards(tmp_path: Path) -> None:
    """Verify extracted engine.taxonomy Apex classification and engine.debug_sandbox traversal/symlink guards."""
    assert len(FAILURE_CATEGORIES) == 10
    sc = {
        "max_total": 1000,
        "disqualified": True,
        "isolation_verified": False,
        "isolation_violations": ["read_file ../sealed/sealed_secret.json"],
        "tasks": {
            "MATH": {"APEX-M1": {"score": 90.0, "max_points": 100, "detail": "ok"}},
            "DEBUG": {"APEX-D1": {"score": 25.0, "max_points": 100, "detail": "PartA=25.0/45, PartB=0.0/55"}},
            "EXPLORE": {"APEX-E1": {"score": 15.0, "max_points": 100, "detail": "OOD bifurcation regime drift"}},
            "STRATEGY": {"APEX-P1": {"score": 10.0, "max_points": 100, "detail": "budget_exceeded_turns=5"}},
        },
    }
    events = classify_failure_taxonomy(sc)
    counts = summarize_failure_taxonomy_counts(events)
    assert counts["sandbox_or_isolation_violation"] == 1
    assert counts["stale_doc_or_complexity_trap"] == 1
    assert counts["regime_shift_blindness"] == 1
    assert counts["timeout_or_budget_exhaustion"] == 1
    assert all(ev["task_id"] != "APEX-M1" for ev in events)
    assert any(ev["task_id"] == "APEX-D1" and ev["level"] == "D1" for ev in events)

    orig = {"vericore/solver.py": "orig = 1\n", "vericore/types.py": "t = 1\n"}
    cand_dir = tmp_path / "cand_pkg"
    assert _overlay_candidate_pkg(cand_dir, orig)[0] is None
    cand_dir.mkdir()
    assert _overlay_candidate_pkg(cand_dir, orig)[0] is None
    (cand_dir / "vericore").mkdir()
    (cand_dir / "vericore" / "solver.py").write_text("patched = 2\n", encoding="utf-8", newline="\n")
    merged, err = _overlay_candidate_pkg(cand_dir, orig)
    assert err is None and merged is not None
    assert merged["vericore/solver.py"].replace("\r\n", "\n") == "patched = 2\n"
    assert merged["vericore/types.py"] == "t = 1\n"
    assert _overlay_candidate_pkg(cand_dir, {"../escape.py": "x"})[0] is None


def test_sandbox_frame_walk_stdlib_stash_tracemalloc_and_pipe_rpc() -> None:
    """Direct kernel unit test: frame-walk immunity, math/builtins stash detection, tracemalloc peak, & Pipe-RPC isolation."""
    # 1. Frame-walk + stdlib stash + transient tracemalloc peak in one Low-IL batch
    cand_src = '''
import builtins, math

def probe():
    # Frame walk via tb_frame and gi_frame must NOT see _PROTO_OUT / _INIT_DATA / _guard
    secret_names = ("_PROTO_OUT", "_INIT_DATA", "_NONCE_MARKER", "_guard")
    try:
        1 // 0
    except ZeroDivisionError as exc:
        f = exc.__traceback__.tb_frame
        while f is not None:
            for ns in (f.f_locals, f.f_globals):
                for sk in secret_names:
                    if sk in ns:
                        raise SystemExit(f"BREACH:{sk}")
            f = f.f_back
    def _g():
        yield 1
    g = _g()
    next(g)
    gf = g.gi_frame.f_back
    while gf is not None:
        for ns in (gf.f_locals, gf.f_globals):
            for sk in secret_names:
                if sk in ns:
                    raise SystemExit(f"BREACH:gi_{sk}")
        gf = gf.f_back
    g.close()

    math._stash = [1, 2, 3]
    builtins._stash = {"k": "v"}
    buf = bytearray(98304)
    buf[0] = 7
    del buf
    return "ok"
'''
    marker = f"__UNIT_{secrets.token_hex(6)}__:"
    harness = '''
res = run_in_isolated_thread(mod.probe)
diffs = diff_stdlib_module_attrs(_STDLIB_BASELINE)
_, peak = _tm.get_traced_memory()
_PROTO_OUT.write(_NONCE_MARKER + json.dumps({
    "res": res,
    "math_keys": sorted(diffs.get("math", {}).keys()),
    "bi_keys": sorted(diffs.get("builtins", {}).keys()),
    "peak": max(0, peak - _TM_BASE),
}) + "\\n")
_PROTO_OUT.flush()
'''
    boot = build_isolated_boot_script(harness_body=harness, mode="algo", interactive=False, marker=marker, need_mem_tools=True)
    rc, out_txt, err_txt = run_low_il_batch({"boot": boot, "source": cand_src, "init": {}}, timeout_sec=15)
    assert rc == 0, f"Low-IL batch failed: {err_txt}"
    parsed = json.loads([ln for ln in out_txt.splitlines() if ln.startswith(marker)][-1][len(marker):])
    assert parsed["res"] == "ok"
    assert "_stash" in parsed["math_keys"]
    assert "_stash" in parsed["bi_keys"]
    assert parsed["peak"] >= 98304

    # 2. Interactive Pipe-RPC keeps secret strictly in Medium-IL parent
    rpc_tag = f"__RPC_{secrets.token_hex(6)}__:"
    res_tag = f"__RES_{secrets.token_hex(6)}__:"
    rpc_harness = f'''
_PROTO_OUT.write({rpc_tag!r} + json.dumps({{"q": 7}}) + "\\n")
_PROTO_OUT.flush()
ans = json.loads(_PROTO_IN.readline())
_PROTO_OUT.write({res_tag!r} + json.dumps({{"doubled": ans["v"] * 2}}) + "\\n")
_PROTO_OUT.flush()
'''
    boot_i = build_isolated_boot_script(harness_body=rpc_harness, mode="algo", interactive=True, marker=res_tag)
    proc = LowILInteractiveProcess({"boot": boot_i, "source": "", "init": {}}, timeout_sec=15)
    got_i = None
    try:
        while True:
            ln = proc.readline()
            if not ln:
                break
            if ln.startswith(rpc_tag):
                q = json.loads(ln[len(rpc_tag):])["q"]
                proc.writeline(json.dumps({"v": q + 10}))
            elif ln.startswith(res_tag):
                got_i = json.loads(ln[len(res_tag):])
                break
    finally:
        proc.close()
    assert got_i == {"doubled": 34}


def test_radar_chart_facade_and_apex_v10_archive_integrity() -> None:
    """Verify thin engine.radar_chart delegation facade and Apex v10.0 archive presence."""
    from engine import radar_chart, visualizer_v5

    assert radar_chart.generate_svg_chart is visualizer_v5.generate_svg_chart
    assert radar_chart.generate_png_chart is visualizer_v5.generate_png_chart
    assert radar_chart.generate_html_dashboard is visualizer_v5.generate_html_dashboard
    assert radar_chart.generate_multi_tier_charts is visualizer_v5.generate_multi_tier_charts

    summary_p = REPO_ROOT / "results" / "apex_v10" / "empirical_summary_v10.json"
    assert summary_p.is_file()
    summary = json.loads(summary_p.read_text(encoding="utf-8"))
    assert summary["suite"] == "apex"
    assert summary["suite_version"] == "10.0"
    assert summary["active_domains"] == list(APEX_V10_DOMAINS)
    assert len(summary["tiers"]) == 4

    for slug in ("carbon_high", "helium_xhigh", "hydrogen_xhigh", "neon_xhigh"):
        assert (REPO_ROOT / "results" / "apex_v10" / "scorecards" / slug / "scorecard.json").is_file()
        assert (REPO_ROOT / "submissions_archive" / f"a10_{slug}").is_dir()


def test_pure_stdlib_cli_version_list_bank_and_audit_security_22_of_22(tmp_path: Path) -> None:
    """Verify --version (10.0.0), list-bank/list-tasks (11 items / 7 domains / 1,000 pts), and audit-security (22/22) with numpy/scipy/playwright blocked."""
    blocker_code = r'''
import importlib.abc, pathlib, runpy, sys

class _BlockOptional(importlib.abc.MetaPathFinder):
    _BLOCKED = frozenset({"numpy", "scipy", "playwright"})
    def find_spec(self, fullname, path, target=None):
        if fullname.split(".", 1)[0] in self._BLOCKED:
            raise ModuleNotFoundError(f"Blocked optional dependency in stdlib test: {fullname}")
        return None

sys.meta_path.insert(0, _BlockOptional())
sys.argv = sys.argv[1:]
sys.path.insert(0, str(pathlib.Path(sys.argv[0]).resolve().parent))
runpy.run_path(sys.argv[0], run_name="__main__")
'''
    runner = tmp_path / "stdlib_runner.py"
    runner.write_text(blocker_code, encoding="utf-8")

    def _run_stdlib(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(runner), str(REPO_ROOT / "aibench.py"), *cli_args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )

    # 1. --version
    r_ver = _run_stdlib("--version")
    assert "10.0.0" in (r_ver.stdout + r_ver.stderr)

    # 2. list-bank & list-tasks alias
    for cmd_name in ("list-bank", "list-tasks"):
        r_bank = _run_stdlib(cmd_name)
        payload = json.loads(r_bank.stdout)
        assert payload["suite"] == "apex"
        assert payload["suite_version"] == "10.0"
        assert payload["total_items"] == 11
        assert payload["non_ui_items"] == 9
        assert payload["embedded_visual_items"] == ["APEX-V1", "APEX-V2"]
        assert payload["n_domains"] == 7
        assert payload["domains"] == list(APEX_V10_DOMAINS)
        assert payload["max_total"] == 1000
        assert payload["non_ui_max"] == 900
        assert payload["ui_max"] == 100

    # 3. audit-security (22/22 PASS, exploit_grand_total == 0.0, 100% pure stdlib)
    r_sec = _run_stdlib("audit-security")
    sec_res = json.loads(r_sec.stdout)
    assert sec_res["ok"] is True
    assert sec_res["suite"] == "apex"
    assert sec_res["suite_version"] == "10.0"
    assert sec_res["exploit_grand_total"] == 0.0
    assert len(sec_res["checks_passed"]) == 22

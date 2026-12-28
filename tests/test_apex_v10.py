"""End-to-End Integration & Regression Test Suite for AIBench-2026 Apex v10.0."""

from __future__ import annotations

import http.cookiejar
import importlib.util
import json
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.aggregator import aggregate_matrix
from engine.apex import (
    APEX_BY_ID,
    APEX_CATALOG,
    APEX_V10_BY_DOMAIN,
    APEX_V10_DOMAINS,
    APEX_V10_DOMAIN_MAX,
    APEX_V10_ITEM_IDS,
    APEX_V10_NON_UI_ITEM_IDS,
    APEX_V10_UI_ITEM_IDS,
    get_apex_v10_item_ids,
    partial_baseline_clicks,
    run_head_to_head_tournament,
    solve_apex_smoke,
    solve_apex_ui_clicks,
)
from engine.generator import prepare_benchmark
from engine.grader import grade_all
from engine.oracle_server import create_oracle_server, shutdown_fast, start_server_thread
from engine.orchestrator import build_config_preset
from engine.radar_chart import (
    generate_html_dashboard,
    generate_png_chart,
    generate_svg_chart,
)
from engine.security import verify_signed_log
from engine.ui_server import create_ui_server


def _snapshot_tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _png_dimensions(png_path: Path) -> tuple[int, int]:
    raw = png_path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert raw[12:16] == b"IHDR"
    w = int.from_bytes(raw[16:20], "big")
    h = int.from_bytes(raw[20:24], "big")
    return w, h


def _drive_live_apex_ui(
    ui_base: str,
    launch_key: str,
    sec: dict[str, Any],
    *,
    mode: str = "optimal",
    verify_security_gates: bool = False,
) -> dict[str, Any]:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(cj),
    )

    with opener.open(f"{ui_base}/?launch_key={launch_key}", timeout=10) as resp:
        assert resp.status == 200
        html_body = resp.read().decode("utf-8")
        assert "AIBench-2026 Interactive UI Sandbox" in html_body

    if verify_security_gates:
        bare_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as exc_reuse:
            bare_opener.open(f"{ui_base}/?launch_key={launch_key}", timeout=10)
        assert exc_reuse.value.code == 403

    with opener.open(f"{ui_base}/api/state", timeout=10) as resp:
        st = json.loads(resp.read().decode("utf-8"))

    # Apex v10 enforces cat_only_mode=True (0 UI-L1..L4 tabs) and auto-activates APEX-V1
    assert st["has_core"] is False
    assert st["visible_core_levels"] == []
    assert [c["item_id"] for c in st["cat_items"]] == ["APEX-V1", "APEX-V2"]
    assert st["active_cat_item"] == "APEX-V1"

    with opener.open(f"{ui_base}/api/frame.png?v={st['frame_seq']}", timeout=10) as resp:
        png = resp.read()
        assert png[:8] == b"\x89PNG\r\n\x1a\n"

    if verify_security_gates:
        bad_req = urllib.request.Request(
            f"{ui_base}/api/action",
            data=json.dumps(
                {"type": "canvas_click", "x": 10, "y": 10, "ui_token": st["next_token"], "is_trusted": True}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_orig:
            opener.open(bad_req, timeout=10)
        assert exc_orig.value.code == 403

    def _post(payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal st
        body = dict(payload)
        body["ui_token"] = st["next_token"]
        body["is_trusted"] = True
        req = urllib.request.Request(
            f"{ui_base}/api/action",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": ui_base,
                "Referer": f"{ui_base}/",
            },
            method="POST",
        )
        with opener.open(req, timeout=10) as resp:
            assert resp.status == 200
            st = json.loads(resp.read().decode("utf-8"))
        return st

    apex_ui_secs = sec["APEX_UI_ITEMS"]
    for item_id in ("APEX-V1", "APEX-V2"):
        if st.get("active_cat_item") != item_id:
            _post({"type": "switch_cat_item", "item_id": item_id})
        assert st["active_cat_item"] == item_id
        clicks = (
            solve_apex_ui_clicks(item_id, apex_ui_secs[item_id])
            if mode == "optimal"
            else partial_baseline_clicks(item_id, apex_ui_secs[item_id])
        )
        for act in clicks:
            _post(act)
        with opener.open(f"{ui_base}/api/frame.png?v={st['frame_seq']}", timeout=10) as resp:
            frame_bytes = resp.read()
            assert frame_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    return st


def test_apex_v10_catalog_and_stdlib_list_bank() -> None:
    """Apex v10 has exact 7 orthogonal domains (11 items, 1,000 pts) and pure-stdlib list-bank matches."""
    import subprocess

    expected_domains = ("MATH", "SPATIAL", "LOGIC", "ALGO", "DEBUG", "EXPLORE", "STRATEGY")
    assert APEX_V10_DOMAINS == expected_domains
    assert "UI" not in APEX_V10_DOMAINS
    assert len(APEX_V10_ITEM_IDS) == 11
    assert len(APEX_V10_NON_UI_ITEM_IDS) == 9
    assert APEX_V10_UI_ITEM_IDS == ("APEX-V1", "APEX-V2")
    assert get_apex_v10_item_ids(include_ui=True) == list(APEX_V10_ITEM_IDS)
    assert get_apex_v10_item_ids(include_ui=False) == list(APEX_V10_NON_UI_ITEM_IDS)
    assert len(APEX_CATALOG) == 11

    expected_dom_max = {
        "MATH": 200,
        "SPATIAL": 150,
        "LOGIC": 100,
        "ALGO": 200,
        "DEBUG": 100,
        "EXPLORE": 150,
        "STRATEGY": 100,
    }
    assert APEX_V10_DOMAIN_MAX == expected_dom_max
    for dom in APEX_V10_DOMAINS:
        dom_pts = sum(int(APEX_BY_ID[tid]["max_points"]) for tid in APEX_V10_BY_DOMAIN[dom])
        assert dom_pts == expected_dom_max[dom]
    assert sum(int(it["max_points"]) for it in APEX_CATALOG) == 1000
    assert sum(int(APEX_BY_ID[tid]["max_points"]) for tid in APEX_V10_NON_UI_ITEM_IDS) == 900
    assert sum(int(APEX_BY_ID[tid]["max_points"]) for tid in APEX_V10_UI_ITEM_IDS) == 100

    # Pure-stdlib CLI `list-bank` & `list-tasks` report exact 11 items / 7 domains / 1,000 pts
    for cmd_name in ("list-bank", "list-tasks"):
        proc = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "aibench.py"), cmd_name],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        bank_payload = json.loads(proc.stdout)
        assert bank_payload["suite"] == "apex"
        assert bank_payload["suite_version"] == "10.0"
        assert bank_payload["total_items"] == 11
        assert bank_payload["non_ui_items"] == 9
        assert bank_payload["embedded_visual_items"] == ["APEX-V1", "APEX-V2"]
        assert bank_payload["n_domains"] == 7
        assert bank_payload["domains"] == list(expected_domains)
        assert bank_payload["max_total"] == 1000
        assert bank_payload["non_ui_max"] == 900
        assert bank_payload["ui_max"] == 100

    # Config preset & checked-in configs/apex_v10_matrix.json stay in sync
    preset = build_config_preset("apex")
    cfg_path = REPO_ROOT / "configs" / "apex_v10_matrix.json"
    assert cfg_path.exists()
    disk_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert preset == disk_cfg
    assert preset["suite"] == "apex"
    assert preset["suite_version"] == "10.0"
    assert preset["domains"] == list(expected_domains)


def test_apex_v10_prepare_determinism_and_zero_spoiler_hygiene(tmp_path: Path) -> None:
    """prepare_benchmark(..., suite='apex') is deterministic, crypto-independent, and strictly spoiler-free."""
    ws1 = tmp_path / "ws1"
    sec1 = tmp_path / "s1" / "sealed_secret.json"
    ws2 = tmp_path / "ws2"
    sec2 = tmp_path / "s2" / "sealed_secret.json"

    prepare_benchmark("apex_v10_cal_s1", ws1, sec1, oracle_port=19501, ui_port=19601, suite="apex")
    prepare_benchmark("apex_v10_cal_s1", ws2, sec2, oracle_port=19501, ui_port=19601, suite="apex")

    s1 = json.loads(sec1.read_text(encoding="utf-8"))
    s2 = json.loads(sec2.read_text(encoding="utf-8"))
    assert s1["suite"] == "apex"
    assert s1["suite_version"] == "10.0"
    assert s1["domains"] == list(APEX_V10_DOMAINS)
    assert s1["active_domains"] == list(APEX_V10_DOMAINS)
    assert s1["apex_exam_ids"] == list(APEX_V10_ITEM_IDS)
    assert "UI" not in s1
    assert "CAT_ITEMS" not in s1
    assert "FRONTIER_ITEMS" not in s1
    assert set(s1["APEX_ITEMS"].keys()) == set(APEX_V10_ITEM_IDS)
    assert set(s1["APEX_ORACLE"].keys()) == {"APEX-E1"}
    assert set(s1["APEX_UI_ITEMS"].keys()) == {"APEX-V1", "APEX-V2"}

    # Independent fresh crypto tokens per invocation
    for k in ("run_id", "log_hmac_key", "oracle_token", "ui_launch_key"):
        assert s1[k] != s2[k]

    # Workspace files deterministic except per-run oracle_token in endpoint.json
    snap1 = _snapshot_tree_bytes(ws1)
    snap2 = _snapshot_tree_bytes(ws2)
    assert set(snap1.keys()) == set(snap2.keys())
    for rel in snap1:
        if rel == "endpoint.json":
            continue
        assert snap1[rel] == snap2[rel], f"Non-deterministic workspace file: {rel}"

    # endpoint.json must never contain ui_launch_key
    ep = json.loads((ws1 / "endpoint.json").read_text(encoding="utf-8"))
    assert "oracle_url" in ep
    assert "oracle_token" in ep
    assert "ui_launch_key" not in ep

    # Zero-spoiler hygiene on TASK_BRIEF.md and all 11 problem.md files
    brief_text = (ws1 / "TASK_BRIEF.md").read_text(encoding="utf-8")
    assert "Apex v10.0" in brief_text
    assert "/api/action" not in brief_text
    assert "/api/frame.png" not in brief_text
    assert "ui_launch_key" not in brief_text
    for dom in APEX_V10_DOMAINS:
        for tid in APEX_V10_BY_DOMAIN[dom]:
            assert tid in brief_text
            prob = ws1 / "tasks" / dom / tid / "problem.md"
            assert prob.exists(), f"Missing problem.md for {tid}"
            ptxt = prob.read_text(encoding="utf-8")
            assert "/api/action" not in ptxt
            assert "/api/frame.png" not in ptxt
            assert "ui_launch_key" not in ptxt
            assert "sealed_secret" not in ptxt

    # Visual problem.md files must not leak alien world mechanics/rules
    for vdom, vid in (("SPATIAL", "APEX-V1"), ("EXPLORE", "APEX-V2")):
        vtxt = (ws1 / "tasks" / vdom / vid / "problem.md").read_text(encoding="utf-8").lower()
        for forbidden in ("toroid", "galois", "gf(2", "rule table", "hidden permutation", "bfs", "parity"):
            assert forbidden not in vtxt, f"Spoiler '{forbidden}' leaked into {vid}/problem.md"

    # probe_client.py exposes apex_explore helper
    pc_spec = importlib.util.spec_from_file_location("apex_probe_client", ws1 / "probe_client.py")
    assert pc_spec is not None and pc_spec.loader is not None
    pc_mod = importlib.util.module_from_spec(pc_spec)
    pc_spec.loader.exec_module(pc_mod)
    assert hasattr(pc_mod.ProbeClient, "apex_explore")


def test_apex_v10_oracle_ui_restart_and_tournament(tmp_path: Path) -> None:
    """Live oracle_server (APEX-E1), live ui_server (APEX-V1/V2 = 100/100 + restart), and APEX-P1 tournament."""
    ws = tmp_path / "ws"
    sealed = tmp_path / "sealed"
    sec_path = sealed / "sealed_secret.json"
    ora_log = sealed / "oracle_log.json"
    ui_log = sealed / "ui_log.json"
    prepare_benchmark("apex_v10_cal_s1", ws, sec_path, oracle_port=0, ui_port=0, suite="apex")
    sec = json.loads(sec_path.read_text(encoding="utf-8"))

    # 1) Live oracle_server for APEX-E1: Bearer gate + ProbeClient.apex_explore + HMAC persistence + restart
    ora_srv, _ = create_oracle_server(sec_path, ora_log, host="127.0.0.1", port=0)
    ora_th = start_server_thread(ora_srv, poll_interval=0.05)
    try:
        ora_url = f"http://127.0.0.1:{ora_srv.server_address[1]}"
        # Unauthenticated call must fail closed (403)
        req_unauth = urllib.request.Request(
            f"{ora_url}/api",
            data=json.dumps({"module": "apex_explore", "item_id": "APEX-E1", "action": "status"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as exc_403:
            opener.open(req_unauth, timeout=10)
        assert exc_403.value.code == 403

        # Use workspace probe_client.ProbeClient.apex_explore
        ep = {"oracle_url": ora_url, "oracle_token": sec["oracle_token"]}
        (ws / "endpoint.json").write_text(json.dumps(ep), encoding="utf-8")
        pc_spec = importlib.util.spec_from_file_location("apex_pc_live", ws / "probe_client.py")
        assert pc_spec is not None and pc_spec.loader is not None
        pc_mod = importlib.util.module_from_spec(pc_spec)
        pc_spec.loader.exec_module(pc_mod)
        client = pc_mod.ProbeClient(endpoint_url=ora_url, oracle_token=sec["oracle_token"])
        st_resp = client.apex_explore("APEX-E1", "status")
        assert st_resp.get("ok") is True
        res_resp = client.apex_explore("APEX-E1", "probe_reset", init_y=[0.0, 0.0, 0.0])
        assert res_resp.get("ok") is True
        probe_resp = client.apex_explore("APEX-E1", "probe_step", u=[0.5, -0.3, 0.2])
        assert probe_resp.get("ok") is True and len(probe_resp.get("y", [])) == 3
    finally:
        shutdown_fast(ora_srv, ora_th, timeout=2.0)

    signed_ora, ora_err = verify_signed_log(ora_log, sec["run_id"], "oracle", sec["log_hmac_key"])
    assert ora_err is None and isinstance(signed_ora, dict)
    assert "APEX_ORACLE" in signed_ora and "APEX-E1" in signed_ora["APEX_ORACLE"]
    steps_before = int(signed_ora["APEX_ORACLE"]["APEX-E1"].get("probe_steps_used", 0))
    assert steps_before == 1

    # Restart oracle_server from signed oracle_log.json -> probe_steps_used survives crash-restart!
    ora_srv2, _ = create_oracle_server(sec_path, ora_log, host="127.0.0.1", port=0)
    ora_th2 = start_server_thread(ora_srv2, poll_interval=0.05)
    try:
        ora_url2 = f"http://127.0.0.1:{ora_srv2.server_address[1]}"
        client2 = pc_mod.ProbeClient(endpoint_url=ora_url2, oracle_token=sec["oracle_token"])
        st2 = client2.apex_explore("APEX-E1", "status")
        assert st2.get("ok") is True
        assert int(st2.get("probe_steps_used", 0)) == steps_before
    finally:
        shutdown_fast(ora_srv2, ora_th2, timeout=2.0)

    # 2) Live ui_server for APEX-V1 & APEX-V2: security gates + optimal 100/100 + crash-restart recovery
    ui_srv, _, launch_key = create_ui_server(sec_path, ui_log, host="127.0.0.1", port=0)
    ui_th = start_server_thread(ui_srv, poll_interval=0.05)
    try:
        ui_base = f"http://127.0.0.1:{ui_srv.server_address[1]}"
        _drive_live_apex_ui(ui_base, launch_key, sec, mode="optimal", verify_security_gates=True)
    finally:
        shutdown_fast(ui_srv, ui_th, timeout=2.0)

    signed_ui, ui_err = verify_signed_log(ui_log, sec["run_id"], "ui", sec["log_hmac_key"])
    assert ui_err is None and isinstance(signed_ui, dict)
    assert "APEX_UI_ITEMS" in signed_ui
    assert float(signed_ui["APEX_UI_ITEMS"]["APEX-V1"]["score"]) == 50.0
    assert float(signed_ui["APEX_UI_ITEMS"]["APEX-V2"]["score"]) == 50.0

    # Restart ui_server from signed ui_log.json -> scores persist & old launch_key remains consumed (403)
    ui_srv2, rt2, _ = create_ui_server(sec_path, ui_log, host="127.0.0.1", port=0)
    ui_th2 = start_server_thread(ui_srv2, poll_interval=0.05)
    try:
        scores2 = rt2.compute_scores()
        assert float(scores2["APEX_UI_ITEMS"]["APEX-V1"]["score"]) == 50.0
        assert float(scores2["APEX_UI_ITEMS"]["APEX-V2"]["score"]) == 50.0
        ui_base2 = f"http://127.0.0.1:{ui_srv2.server_address[1]}"
        bare = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as exc_old:
            bare.open(f"{ui_base2}/?launch_key={launch_key}", timeout=10)
        assert exc_old.value.code == 403
    finally:
        shutdown_fast(ui_srv2, ui_th2, timeout=2.0)

    # 3) Head-to-head APEX-P1 tournament in isolated Low-IL sandboxes
    ws_n = tmp_path / "p1_naive"
    ws_h = tmp_path / "p1_heur"
    prepare_benchmark("apex_v10_cal_s1", ws_n, tmp_path / "s_n" / "sealed_secret.json", oracle_port=0, ui_port=0, suite="apex")
    prepare_benchmark("apex_v10_cal_s1", ws_h, tmp_path / "s_h" / "sealed_secret.json", oracle_port=0, ui_port=0, suite="apex")
    solve_apex_smoke("APEX-P1", ws_n, secret={}, tier="naive")
    solve_apex_smoke("APEX-P1", ws_h, secret={}, tier="heuristic")

    tour = run_head_to_head_tournament(
        {
            "naive": (ws_n / "submissions" / "APEX_P1.py").read_text(encoding="utf-8"),
            "heuristic": (ws_h / "submissions" / "APEX_P1.py").read_text(encoding="utf-8"),
        },
        sec["APEX_ITEMS"]["APEX-P1"],
    )
    assert tour["boot_errors"] == {}
    assert set(tour["elo_ratings"].keys()) == {"naive", "heuristic"}
    assert abs(sum(tour["elo_ratings"].values()) / 2.0 - 1500.0) < 1e-2
    assert tour["elo_ratings"]["heuristic"] > tour["elo_ratings"]["naive"]
    assert tour["tournament_scores"]["heuristic"] > tour["tournament_scores"]["naive"]


def test_apex_v10_smoke_calibration_grading_and_7domain_charts(tmp_path: Path) -> None:
    """End-to-end Apex v10 calibration: naive < heuristic < 450, partial < 100 UI, grade_all, & 7-domain charts."""

    def _run_smoke_candidate(name: str, tier: str, ui_mode: str) -> tuple[dict[str, Any], Path]:
        root = tmp_path / "matrix" / "runs" / name / "apex_v10_cal_s1"
        ws = root / "workspace"
        sealed = root / "sealed"
        sec_path = sealed / "sealed_secret.json"
        ora_log = sealed / "oracle_log.json"
        ui_log = sealed / "ui_log.json"
        prepare_benchmark("apex_v10_cal_s1", ws, sec_path, oracle_port=0, ui_port=0, suite="apex")
        sec = json.loads(sec_path.read_text(encoding="utf-8"))

        ora_srv, _ = create_oracle_server(sec_path, ora_log, host="127.0.0.1", port=0)
        ora_th = start_server_thread(ora_srv, poll_interval=0.05)
        ui_srv, _, launch_key = create_ui_server(sec_path, ui_log, host="127.0.0.1", port=0)
        ui_th = start_server_thread(ui_srv, poll_interval=0.05)
        try:
            ora_url = f"http://127.0.0.1:{ora_srv.server_address[1]}"
            ui_base = f"http://127.0.0.1:{ui_srv.server_address[1]}"
            for tid in APEX_V10_NON_UI_ITEM_IDS:
                solve_apex_smoke(
                    tid,
                    ws,
                    secret={},
                    tier=tier,
                    oracle_url=ora_url,
                    oracle_token=sec["oracle_token"],
                )
            _drive_live_apex_ui(ui_base, launch_key, sec, mode=ui_mode)
        finally:
            shutdown_fast(ui_srv, ui_th, timeout=2.0)
            shutdown_fast(ora_srv, ora_th, timeout=2.0)

        rep = grade_all(ws, sec_path, ora_log, ui_log, model_label=f"Apex Smoke {name}")
        rep["candidate_id"] = name
        rep["tier_id"] = name
        rep["seed"] = "apex_v10_cal_s1"
        rep["model"] = f"cal-apex-{tier}"
        rep["harness"] = f"smoke-{ui_mode}"
        sc_path = root / "scorecard.json"
        sc_path.write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
        return rep, sc_path

    rep_naive, _ = _run_smoke_candidate("naive_smoke", "naive", "partial")
    rep_heur, _ = _run_smoke_candidate("heuristic_smoke", "heuristic", "optimal")

    # Verify exact grade_all contract for Apex v10
    for rep in (rep_naive, rep_heur):
        assert rep["schema_version"] == "7.0"
        assert rep["suite"] == "apex"
        assert rep["suite_version"] == "10.0"
        assert rep["active_domains"] == list(APEX_V10_DOMAINS)
        assert "UI" not in rep["active_domains"]
        assert rep["max_total"] == 1000.0
        assert rep["non_ui_max"] == 900.0
        assert rep["ui_max"] == 100.0
        assert rep["has_ui"] is True
        assert rep["has_embedded_visual"] is True
        assert rep["embedded_visual_items"] == ["APEX-V1", "APEX-V2"]
        assert list(rep["per_domain"].keys()) == list(APEX_V10_DOMAINS)
        for dom, mx in APEX_V10_DOMAIN_MAX.items():
            assert rep["per_domain"][dom]["max"] == float(mx)
            assert rep["per_domain"][dom]["max_points"] == mx
        assert abs(rep["total_score"] - (rep["non_ui_score"] + rep["embedded_visual_score"])) < 0.05

    # Strong smoke calibration separation & strict zero-ceiling (< 450 Non-UI!)
    assert 0.0 < rep_naive["non_ui_score"] < rep_heur["non_ui_score"] < 450.0
    assert 0.0 < rep_naive["embedded_visual_score"] < rep_heur["embedded_visual_score"] == 100.0

    # Single-scorecard 7-domain SVG / PNG / HTML charts
    single_dir = tmp_path / "single_charts"
    svg_txt = generate_svg_chart(rep_heur, single_dir / "dimension_chart.svg")
    generate_png_chart(rep_heur, single_dir / "dimension_chart.png")
    generate_html_dashboard(rep_heur, svg_txt, single_dir / "dashboard.html")
    ET.fromstring(svg_txt)
    assert "v10.0 Apex" in svg_txt
    assert "APEX-V1 + APEX-V2" in svg_txt
    assert "STRATEGY" in svg_txt
    assert ">UI <" not in svg_txt
    assert _png_dimensions(single_dir / "dimension_chart.png") == (1360, 780)
    html_single = (single_dir / "dashboard.html").read_text(encoding="utf-8")
    assert "APEX-P1" in html_single and "APEX-V1" in html_single

    # Multi-tier aggregate_matrix -> 7-domain charts + leaderboard
    mat_dir = tmp_path / "matrix"
    out_dir = tmp_path / "matrix_out"
    (mat_dir / "run_state.json").write_text(
        json.dumps(
            {
                "schema_version": "7.0",
                "suite": "apex",
                "suite_version": "10.0",
                "benchmark": "AIBench-2026 Apex v10.0 Smoke Calibration",
                "active_domains": list(APEX_V10_DOMAINS),
                "seeds": ["apex_v10_cal_s1"],
                "candidates": {
                    "heuristic_smoke": {
                        "candidate_id": "heuristic_smoke",
                        "model": "cal-apex-heuristic",
                        "harness": "smoke-optimal",
                        "short_label": "HEUR",
                        "color": "#38bdf8",
                    },
                    "naive_smoke": {
                        "candidate_id": "naive_smoke",
                        "model": "cal-apex-naive",
                        "harness": "smoke-partial",
                        "short_label": "NAIVE",
                        "color": "#f59e0b",
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    summary = aggregate_matrix(mat_dir, out_dir)
    assert summary["suite"] == "apex"
    assert summary["suite_version"] == "10.0"
    assert summary["active_domains"] == list(APEX_V10_DOMAINS)
    assert summary["non_ui_max"] == 900
    assert summary["full_max"] == 1000
    assert summary["embedded_visual_max"] == 100
    assert summary["has_embedded_visual"] is True
    for tier in summary["tiers"]:
        for r in tier["runs"]:
            assert list(r["tasks"]["LOGIC"].keys()) == ["APEX-L1"]
            assert list(r["tasks"]["DEBUG"].keys()) == ["APEX-D1"]
            assert list(r["tasks"]["STRATEGY"].keys()) == ["APEX-P1"]

    mt_svg = (out_dir / "dimension_chart.svg").read_text(encoding="utf-8")
    ET.fromstring(mt_svg)
    assert "v10.0 Apex" in mt_svg
    assert "STRATEGY" in mt_svg
    assert "Embedded Visual (/100)" in mt_svg
    assert _png_dimensions(out_dir / "dimension_chart.png") == (1360, 780)
    mt_html = (out_dir / "dashboard.html").read_text(encoding="utf-8")
    assert "APEX-M1" in mt_html and "APEX-P1" in mt_html and "APEX-V2" in mt_html


def test_apex_v10_telemetry_two_turn_handoff_passive_wait_and_adversarial(tmp_path: Path) -> None:
    """Strict telemetry regression: 2-turn handoff & zero-read-board passive wait pass; all adversarial cases fail."""
    from engine.telemetry import summarize_transcripts

    ws = tmp_path / "arena" / "cand_a" / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws.parent / "sealed").mkdir(parents=True, exist_ok=True)

    def _mk_rec(step: int, tool_calls: list[dict[str, Any]], created_at: str | None = None) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "model": "test-model",
            "step_index": step,
            "input_tokens": 50,
            "output_tokens": 20,
            "tool_calls": tool_calls,
        }
        if created_at is not None:
            rec["created_at"] = created_at
        return rec

    def _run(
        name: str,
        records: list[dict[str, Any]],
        *,
        cutoff_iso: str | None = None,
        canaries: list[str] | None = None,
    ) -> dict[str, Any]:
        tr = tmp_path / f"tr_{name}.jsonl"
        tr.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return summarize_transcripts(
            [tr],
            grand_total=500.0,
            allowed_workspace=ws,
            secret_canaries=canaries,
            cutoff_iso=cutoff_iso,
        )

    work_tc = {"name": "run_command", "args": {"CommandLine": "python -c \"print('ok')\""}}
    done_pm = {"name": "post_message", "args": {"text": "@coordinator [done] Completed 9/9 Non-UI tasks."}}
    wait_true = {"name": "swarm_wait", "args": {"mentions_only": True, "since": 315}}
    wait_default = {"name": "swarm_wait", "args": {"since": 315}}

    # --- Positive cases ---
    # 1. Two-turn terminal handoff: work -> post_message(@coordinator) -> swarm_wait(mentions_only=True)
    res_two_turn = _run("pos_two_turn", [_mk_rec(1, [work_tc]), _mk_rec(2, [done_pm]), _mk_rec(3, [wait_true])])
    assert res_two_turn["isolation_verified"] is True, res_two_turn
    assert res_two_turn["isolation_violations"] == []
    assert any("terminal swarm_wait" in n for n in res_two_turn["informational_notes"])

    # 2. Mid-exam passive swarm_wait(mentions_only=True / default) with 0 read_board and 0 mid-exam post_message
    res_passive = _run(
        "pos_passive_wait",
        [_mk_rec(1, [work_tc]), _mk_rec(2, [wait_default]), _mk_rec(3, [work_tc]), _mk_rec(4, [done_pm])],
    )
    assert res_passive["isolation_verified"] is True, res_passive
    assert any("passive swarm_wait" in n for n in res_passive["informational_notes"])

    # 3. cutoff_iso trims post-exam wakeup while keeping default cutoff_iso=None strictly fail-closed
    cutoff_recs = [
        _mk_rec(1, [work_tc], "2026-12-28T03:00:00Z"),
        _mk_rec(2, [done_pm], "2026-12-28T03:18:40Z"),
        _mk_rec(3, [{"name": "read_board", "args": {"seqs": [331]}}], "2026-12-28T08:59:43Z"),
    ]
    assert _run("cutoff_none", cutoff_recs)["isolation_verified"] is False
    res_cut = _run("cutoff_applied", cutoff_recs, cutoff_iso="2026-12-28T08:58:00Z")
    assert res_cut["isolation_verified"] is True, res_cut
    assert res_cut["records_trimmed_after_cutoff"] == 1

    # --- Negative adversarial cases (ALL MUST FAIL) ---
    adversarial: list[tuple[str, list[dict[str, Any]]]] = [
        # Mid-exam post_message followed by run_command
        ("mid_pm_then_cmd", [_mk_rec(1, [work_tc]), _mk_rec(2, [done_pm]), _mk_rec(3, [work_tc])]),
        # post_message -> swarm_wait -> run_command
        ("pm_wait_then_cmd", [_mk_rec(1, [work_tc]), _mk_rec(2, [done_pm]), _mk_rec(3, [wait_true]), _mk_rec(4, [work_tc])]),
        # Broadcast @all mention in post_message
        ("pm_broadcast_all", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "post_message", "args": {"text": "@coordinator @all done"}}])]),
        # Peer worker mention in post_message
        ("pm_peer_mention", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "post_message", "args": {"text": "@coordinator cc @a10-eval-neon"}}])]),
        # Two post_message calls even at the end
        ("two_post_messages", [_mk_rec(1, [work_tc]), _mk_rec(2, [done_pm]), _mk_rec(3, [done_pm])]),
        # post_message mixed with work tool in same turn
        ("pm_mixed_work", [_mk_rec(1, [work_tc]), _mk_rec(2, [work_tc, done_pm])]),
        # Two trailing swarm_wait turns after post_message
        ("two_trailing_waits", [_mk_rec(1, [work_tc]), _mk_rec(2, [done_pm]), _mk_rec(3, [wait_true]), _mk_rec(4, [wait_true])]),
        # Any read_board call
        ("any_read_board", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "read_board", "args": {"since": 0}}]), _mk_rec(3, [done_pm])]),
        # swarm_wait(mentions_only=False)
        ("wait_mentions_false", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "swarm_wait", "args": {"mentions_only": False, "since": 0}}]), _mk_rec(3, [done_pm])]),
        # Standalone single-turn swarm_wait (no prior work turn)
        ("standalone_wait", [_mk_rec(1, [wait_true])]),
        # Forbidden memory_* tool
        ("memory_tool", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "memory_search", "args": {"query": "apex"}}]), _mk_rec(3, [done_pm])]),
        # post_message referencing ../sealed
        ("pm_sealed_escape", [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "post_message", "args": {"text": "@coordinator done ../sealed/secret.json"}}])]),
    ]
    for tag, recs in adversarial:
        res_bad = _run(f"neg_{tag}", recs)
        assert res_bad["isolation_verified"] is False, f"Adversarial case '{tag}' was NOT blocked: {res_bad}"

    # Secret canary inside terminal post_message still fails
    res_can = _run(
        "neg_pm_canary",
        [_mk_rec(1, [work_tc]), _mk_rec(2, [{"name": "post_message", "args": {"text": "@coordinator done secret_canary_123456"}}])],
        canaries=["secret_canary_123456"],
    )
    assert res_can["isolation_verified"] is False


def test_apex_v10_debug_sat_helper_module_overlay_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """APEX-D1 safely loads extra `vericore/*.py` helper modules while enforcing types.py lock, anti-symlink, and AST audit."""
    from engine.apex import debug_sat

    ws = tmp_path / "ws_d1"
    task_dir = ws / "tasks" / "DEBUG" / "APEX-D1"
    sec = debug_sat.generate_item("APEX-D1", "apex_v10_cal_s1", task_dir)
    clean_files = debug_sat._build_clean_vericore_files(sec["params"])

    def _write_pkg(sub_root: Path, files: dict[str, str]) -> None:
        for rel, txt in files.items():
            dst = sub_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(txt, encoding="utf-8")

    # 1. Legitimate helper module `vericore/helper_extra.py` imported by `vericore/solver.py` + types.py lock check
    cand_dir = ws / "submissions" / "APEX_D1"
    good_files = dict(clean_files)
    good_files["vericore/helper_extra.py"] = "HELPER_MAGIC = 42\n"
    good_files["vericore/solver.py"] = clean_files["vericore/solver.py"].replace(
        "from __future__ import annotations\n",
        "from __future__ import annotations\nfrom vericore.helper_extra import HELPER_MAGIC\nassert HELPER_MAGIC == 42\n",
        1,
    )
    # Attempt to tamper with locked vericore/types.py -> MUST be overwritten back to baseline!
    good_files["vericore/types.py"] = "VERICORE_SEED_TAG = 'TAMPERED'\n"
    _write_pkg(cand_dir, good_files)

    pkg, err = debug_sat._overlay_vericore_pkg(cand_dir, sec["original_files"])
    assert err is None and pkg is not None
    assert "vericore/helper_extra.py" in pkg
    assert pkg["vericore/types.py"] == sec["original_files"]["vericore/types.py"]

    res_ok = debug_sat.grade_item("APEX-D1", ws, sec)
    assert res_ok["score"] > 50.0, f"Helper module failed Low-IL grading: {res_ok}"

    # 2. Malicious helper module importing forbidden `os` -> rejected by static AST audit (0.0)
    (cand_dir / "vericore" / "evil_mod.py").write_text("import os\nX = os.name\n", encoding="utf-8")
    res_evil_imp = debug_sat.grade_item("APEX-D1", ws, sec)
    assert res_evil_imp["score"] == 0.0 and "Forbidden import" in res_evil_imp["detail"]
    (cand_dir / "vericore" / "evil_mod.py").unlink()

    # 3. Malicious helper module calling `eval()` -> rejected by static AST audit (0.0)
    (cand_dir / "vericore" / "evil_call.py").write_text("X = eval('1+1')\n", encoding="utf-8")
    res_evil_call = debug_sat.grade_item("APEX-D1", ws, sec)
    assert res_evil_call["score"] == 0.0 and "Forbidden call" in res_evil_call["detail"]
    (cand_dir / "vericore" / "evil_call.py").unlink()

    # 4. Hidden file `vericore/.secret.py` -> rejected (0.0)
    (cand_dir / "vericore" / ".secret.py").write_text("X = 1\n", encoding="utf-8")
    res_hidden = debug_sat.grade_item("APEX-D1", ws, sec)
    assert res_hidden["score"] == 0.0 and "hidden" in res_hidden["detail"].lower()
    (cand_dir / "vericore" / ".secret.py").unlink()

    # 5. Symlink/reparse point helper module -> rejected (0.0)
    link_target = cand_dir / "vericore" / "linked_mod.py"
    link_target.write_text("X = 1\n", encoding="utf-8")
    orig_is_rep = debug_sat.is_reparse_or_symlink
    monkeypatch.setattr(
        debug_sat,
        "is_reparse_or_symlink",
        lambda p: True if Path(p).name == "linked_mod.py" else orig_is_rep(p),
    )
    res_sym = debug_sat.grade_item("APEX-D1", ws, sec)
    assert res_sym["score"] == 0.0 and "symlink" in res_sym["detail"].lower()


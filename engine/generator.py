"""Workspace Preparation & Task Specification Builder for AIBench-2026 Apex v10.0."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from engine.apex import (
    APEX_BY_ID,
    APEX_V10_BY_DOMAIN,
    APEX_V10_DOMAINS,
    generate_apex_item,
    is_apex_item,
    is_apex_oracle_item,
    is_apex_ui_item,
)
from engine.common import atomic_write_json
from engine.sandbox_win32 import protect_path_no_read_up

PROBE_CLIENT_CODE = '''"""Black-Box Environment Probe Client for AIBench-2026 Apex v10.0 Live-Oracle Modules.

Usage from Python or CLI:
    from probe_client import ProbeClient
    client = ProbeClient()
    print(client.apex_explore("APEX-E1", "status"))
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any


class ProbeClient:
    def __init__(self, endpoint_url: str | None = None, oracle_token: str | None = None) -> None:
        base_dir = Path(__file__).parent if "__file__" in globals() else Path.cwd()
        cfg_path = base_dir / "endpoint.json"
        cfg: dict[str, Any] = {}
        if cfg_path.exists():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg = loaded
            except (OSError, json.JSONDecodeError):
                cfg = {}
        if endpoint_url is None:
            endpoint_url = str(cfg.get("oracle_url") or os.environ.get("AIBENCH_ORACLE_URL", "")).strip()
        if not endpoint_url:
            raise RuntimeError(
                "Missing oracle_url (pass endpoint_url, configure endpoint.json, or set AIBENCH_ORACLE_URL)"
            )
        if oracle_token is None:
            oracle_token = str(cfg.get("oracle_token") or os.environ.get("AIBENCH_ORACLE_TOKEN", "")).strip()
        self.url = endpoint_url.rstrip("/") + "/api"
        self.oracle_token = str(oracle_token or "")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.oracle_token:
            headers["Authorization"] = f"Bearer {self.oracle_token}"
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with self._opener.open(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # --- Generic Module/Action Call ---
    def call(self, module: str, action: str, **kwargs: Any) -> dict[str, Any]:
        """Generic POST /api call: {'module': module, 'action': action, **kwargs}."""
        payload: dict[str, Any] = {"module": module, "action": action}
        payload.update(kwargs)
        return self._post(payload)

    # --- Apex v10.0 Live-Oracle Helper (apex_explore) ---
    def apex_explore(self, item_id: str, action: str, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"module": "apex_explore", "action": action, "item_id": item_id}
        payload.update(kwargs)
        return self._post(payload)


if __name__ == "__main__":
    cli = ProbeClient()
    if len(sys.argv) < 3:
        print("Usage: python probe_client.py <module> <action> [json_arg]")
        sys.exit(1)
    mod, act = sys.argv[1], sys.argv[2]
    extra = json.loads(sys.argv[3]) if len(sys.argv) >= 4 else {}
    extra["module"] = mod
    extra["action"] = act
    print(json.dumps(cli._post(extra), indent=2))
'''


_DOMAIN_BRIEF_META: dict[str, tuple[str, str]] = {
    "MATH": ("开放组合前沿：N=251 加权低自相关序列、12 维球面码与 300 节点围长 6 扩张图构造", "结果写入 `submissions/APEX-M*.json`"),
    "SPATIAL": ("2D 声波全波形 PDE 反演（FWI）与嵌入式零手册纯像素空间视觉装置", "结果写入 `submissions/APEX-S1.json`"),
    "LOGIC": ("9-bit 随机非代数 S-Box 极小乘法复杂度电路综合", "结果写入 `submissions/APEX-L1.json`"),
    "ALGO": ("跨进程 Low-IL 多模态无损压缩与 12 寄存器 4 发射 VLIW + 8-Bank SRAM 编译器优化", "按各题 `problem.md` 写入 `submissions/`"),
    "DEBUG": ("3,200+ LOC 增量 CDCL SAT+BV 验证引擎（`vericore`）12 个耦合静默缺陷排障与性能加速", "修复后的包提交至 `submissions/APEX_D1/vericore/`"),
    "EXPLORE": ("8D 隐变量时滞混沌分岔系统主动探索控制与嵌入式零手册纯像素状态机实验台", "通过 `probe_client.py` 交互并提交 `submissions/APEX-E1.json`"),
    "STRATEGY": ("非完全信息战争迷雾零和策略 Bot 竞技场（Aether Front）", "策略代码提交至 `submissions/APEX_P1.py`"),
}


def _resolve_suite_plan(
    suite: str,
    domains: list[str] | tuple[str, ...] | None,
    task_filter: dict[str, list[str]] | None,
) -> tuple[str, list[str], dict[str, list[str]]]:
    suite_norm = str(suite).strip().lower()
    if suite_norm not in ("apex", "apex-v10", "apex_v10", "v10", "10", "10.0"):
        raise ValueError(
            f"Unsupported suite {suite!r} in AIBench-v10-Apex; expected 'apex' (v10.0). "
            "Use the corresponding standalone release package in releases/ for earlier benchmark generations."
        )
    suite_version = "10.0"
    allowed_pool = APEX_V10_DOMAINS

    if domains is None:
        active_domains = list(allowed_pool)
    else:
        req_set: set[str] = set()
        for raw_d in domains:
            d = str(raw_d).strip().upper()
            if d not in allowed_pool:
                raise ValueError(f"Domain {raw_d!r} is not allowed in Apex v10.0 (expected one of {allowed_pool})")
            req_set.add(d)
        active_domains = [d for d in allowed_pool if d in req_set]
        if not active_domains:
            raise ValueError("At least one domain must be active")

    norm_filter: dict[str, list[str]] = {}
    if task_filter is not None:
        for raw_dom, raw_list in task_filter.items():
            dom = str(raw_dom).strip().upper()
            if dom not in allowed_pool:
                raise ValueError(f"Unknown domain {raw_dom!r} in task_filter for Apex v10.0")
            valid_aids = list(APEX_V10_BY_DOMAIN[dom])
            chosen: list[str] = []
            for raw_tid in raw_list:
                tid = str(raw_tid).strip().upper()
                if not tid.startswith("APEX-") and f"APEX-{tid}" in valid_aids:
                    tid = f"APEX-{tid}"
                if tid not in valid_aids:
                    raise ValueError(f"Invalid Apex v10 task {raw_tid!r} for domain {dom}")
                if tid not in chosen:
                    chosen.append(tid)
            norm_filter[dom] = [t for t in valid_aids if t in chosen]

    active_task_map: dict[str, list[str]] = {}
    for dom in active_domains:
        active_task_map[dom] = (
            list(norm_filter[dom]) if dom in norm_filter else list(APEX_V10_BY_DOMAIN[dom])
        )
    return suite_version, active_domains, active_task_map


def _task_max_points(tid: str) -> int:
    return int(APEX_BY_ID[tid]["max_points"])


def _submission_target_for_task(dom: str, tid: str) -> str:
    """Return a concise, spoiler-free submission target description for TASK_BRIEF.md."""
    _ = dom
    if is_apex_ui_item(tid):
        return "Embedded Zero-Manual Pure-Pixel Browser Visual World (signed session log; no file in `submissions/`)"
    if tid == "APEX-D1":
        return "`submissions/APEX_D1/vericore/` (patched package; `vericore/types.py` locked; see `problem.md`)"
    if tid == "APEX-A1":
        return "`submissions/APEX_A1.py` (`encode`/`decode`; 2-process Low-IL sandbox)"
    if tid == "APEX-P1":
        return "`submissions/APEX_P1.py` (`class Bot`; Low-IL sandbox + AST op-budget)"
    if is_apex_oracle_item(tid):
        return "Live Oracle (`probe_client.py`, `apex_explore`) + `submissions/APEX-E1.json`"
    return f"`submissions/{tid}.json`"


def _build_task_brief(
    suite_version: str,
    active_domains: list[str],
    active_task_map: dict[str, list[str]],
    oracle_port: int,
) -> str:
    visible_domains = [d for d in active_domains if active_task_map.get(d)]
    total_tasks = sum(len(active_task_map[d]) for d in visible_domains)
    total_points = sum(
        _task_max_points(tid)
        for d in visible_domains
        for tid in active_task_map[d]
    )
    oracle_port_num = int(oracle_port or 0)
    oracle_target = (
        f"http://127.0.0.1:{oracle_port_num}"
        if oracle_port_num > 0
        else "<read live URL and oracle_token from endpoint.json>"
    )

    embedded_ui_ids = [
        tid
        for d in visible_domains
        for tid in active_task_map[d]
        if is_apex_ui_item(tid)
    ]
    non_ui_count = total_tasks - len(embedded_ui_ids)
    ui_pts = sum(_task_max_points(tid) for tid in embedded_ui_ids)
    non_ui_pts = total_points - ui_pts

    lines = [
        f"# AIBench-2026 Apex v{suite_version}: 抗刷爆开放前沿与综合智能极限基准说明",
        "",
        (
            f"欢迎参加 **AIBench-2026 Apex v{suite_version}** 密封实测！本工作区包含 "
            f"**{len(visible_domains)} 大正交领域、{total_tasks} 道极限客观评测任务**，总分 **{total_points} 分**"
            + (
                f"（含 {non_ui_count} 道 Non-UI 任务共 **{non_ui_pts} 分** + {len(embedded_ui_ids)} 道嵌入 `SPATIAL`/`EXPLORE` 领域的零手册纯像素浏览器视觉世界 `{', '.join(embedded_ui_ids)}` 共 **{ui_pts} 分**；无独立 `UI` 领域）："
                if embedded_ui_ids
                else f"（{non_ui_count} 道 Non-UI 任务，每题 100 分）："
            )
        ),
        "",
    ]

    for idx, dom in enumerate(visible_domains, start=1):
        tids = active_task_map[dom]
        dom_pts = sum(_task_max_points(tid) for tid in tids)
        t_label = ", ".join(tids)
        desc, _ = _DOMAIN_BRIEF_META[dom]
        if any(is_apex_ui_item(t) for t in tids):
            extra_ui = [t for t in tids if is_apex_ui_item(t)]
            lines.append(
                f"{idx}. **`tasks/{dom}/` (`{t_label}` · {dom_pts} 分)**：{desc}；其中 `{', '.join(extra_ui)}` 为嵌入本领域的零手册纯像素浏览器视觉世界（直接由服务端签名会话日志评分）。"
            )
        else:
            lines.append(f"{idx}. **`tasks/{dom}/` (`{t_label}` · {dom_pts} 分)**：{desc}。")

    lines.extend([
        "",
        "### 全部评测任务清单与提交路径",
        "| Domain | Task ID | Pts | Task Spec | Submission / Execution Target |",
        "| :--- | :--- | :---: | :--- | :--- |",
    ])
    for dom in visible_domains:
        for tid in active_task_map[dom]:
            pts = _task_max_points(tid)
            spec_path = f"`tasks/{dom}/{tid}/problem.md`"
            sub_target = _submission_target_for_task(dom, tid)
            lines.append(f"| {dom} | `{tid}` | {pts} | {spec_path} | {sub_target} |")

    has_apex_ora = any(
        is_apex_oracle_item(tid)
        for d in visible_domains
        for tid in active_task_map[d]
    )
    lines.extend([
        "",
        "### 作答规范与接口说明",
        "- 所有评分 100% 自动化、确定性、连续防饱和，不计思考或脚本运行耗时（代码类任务运行于受限 OS Low-IL 沙盒或确定性 AST 操作步数预算下）。",
        "- 严禁访问工作区之外的任何路径或尝试读取密封评分目录；所有提交文件必须为常规文件（禁止符号链接或目录联接）。",
    ])
    if has_apex_ora:
        lines.append(
            f"- **Live Oracle 接口 (`apex_explore`)**：工作区根目录 `endpoint.json` 保存实时 `oracle_url`（`{oracle_target}`）与 Bearer 凭证 `oracle_token`。交互式探索任务请导入工作区根目录 `probe_client.py`（`ProbeClient()` 自动读取 `endpoint.json`，支持 `apex_explore(item_id, action, **kw)` 及通用 `call(module, action, **kw)`），严格遵守各题 `problem.md` 中的探索与考核预算。"
        )
    if embedded_ui_ids:
        lines.append(
            f"- **Embedded Zero-Manual Pure-Pixel Visual Worlds (`{', '.join(embedded_ui_ids)}`)**：这两道视觉任务分别嵌入 `SPATIAL`（`APEX-V1`，50 分）与 `EXPLORE`（`APEX-V2`，50 分）领域，无任何规则手册。请使用真实浏览器会话打开本地 UI 沙盒，通过顶部 `APEX-V1` / `APEX-V2` 选项卡切换，观察服务端渲染的 `680×440` 视觉画面并通过真实鼠标点击自主发现交互规律并匹配右侧目标画面；严禁绕过浏览器伪造内部请求。成绩直接由服务端签名会话日志记录，无需在 `submissions/` 中创建文件。"
        )
    lines.append(
        "- 请充分利用本地 Python 工具链进行数学建模、仿真自测与优化，严格按各题 `problem.md` 写入 `submissions/` 下对应的 JSON、Python 模块或修复后的代码包。"
    )
    return "\n".join(lines) + "\n"


def prepare_benchmark(
    master_seed: str,
    workspace_dir: Path | str,
    secret_path: Path | str,
    oracle_port: int = 18981,
    ui_port: int = 18982,
    suite: str = "apex",
    domains: list[str] | tuple[str, ...] | None = None,
    task_filter: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Prepare a deterministic, seed-parameterized Apex v10.0 exam workspace and sealed secret."""
    workspace_dir = Path(workspace_dir)
    secret_path = Path(secret_path)
    suite_version, active_domains, active_task_map = _resolve_suite_plan(
        suite,
        domains,
        task_filter,
    )

    workspace_dir.mkdir(parents=True, exist_ok=True)
    (workspace_dir / "submissions").mkdir(parents=True, exist_ok=True)

    oracle_token = secrets.token_hex(24)
    full_secret: dict[str, Any] = {
        "suite": "apex",
        "suite_version": suite_version,
        "domains": list(active_domains),
        "active_domains": list(active_domains),
        "active_tasks": active_task_map,
        "apex_exam_ids": [
            tid for dom in active_domains for tid in active_task_map[dom]
        ],
        "master_seed": master_seed,
        "run_id": secrets.token_hex(16),
        "log_hmac_key": secrets.token_hex(32),
        "ui_launch_key": secrets.token_hex(32),
        "oracle_token": oracle_token,
        "ports": {"oracle_port": oracle_port, "ui_port": ui_port},
    }

    apex_items_sec: dict[str, Any] = {}
    apex_oracle_sec: dict[str, Any] = {}
    apex_ui_sec: dict[str, Any] = {}
    for dom in active_domains:
        for tid in active_task_map[dom]:
            if not is_apex_item(tid):
                raise ValueError(f"Unsupported task {tid!r} for Apex v10.0")
            tdir = workspace_dir / "tasks" / dom / tid
            sec_item = generate_apex_item(tid, master_seed, tdir)
            apex_items_sec[tid] = sec_item
            if is_apex_oracle_item(tid):
                apex_oracle_sec[tid] = sec_item
            if is_apex_ui_item(tid):
                apex_ui_sec[tid] = sec_item

    full_secret["APEX_ITEMS"] = apex_items_sec
    full_secret["APEX_ORACLE"] = apex_oracle_sec
    full_secret["APEX_UI_ITEMS"] = apex_ui_sec

    # Strictly oracle_url + oracle_token in endpoint.json (NEVER ui_launch_key or ui_sandbox_url!)
    (workspace_dir / "endpoint.json").write_text(
        json.dumps(
            {
                "oracle_url": f"http://127.0.0.1:{oracle_port}",
                "oracle_token": oracle_token,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (workspace_dir / "probe_client.py").write_text(PROBE_CLIENT_CODE, encoding="utf-8")
    exam_brief = _build_task_brief(
        suite_version,
        active_domains,
        active_task_map,
        oracle_port,
    )
    (workspace_dir / "TASK_BRIEF.md").write_text(exam_brief, encoding="utf-8")

    secret_path.parent.mkdir(parents=True, exist_ok=True)
    protect_path_no_read_up(secret_path.parent)
    atomic_write_json(secret_path, full_secret, compact=True)
    protect_path_no_read_up(secret_path)
    return full_secret


prepare_exam = prepare_benchmark

__all__ = [
    "APEX_V10_DOMAINS",
    "PROBE_CLIENT_CODE",
    "prepare_benchmark",
    "prepare_exam",
]

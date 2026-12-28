# AIBench-2026：反饱和前沿智能基准（Apex v10.0）

> **文档导航**：[Apex v10.0 深度报告](docs/APEX_V10_REPORT.md) ｜ [引擎架构、安全红队与文件索引](docs/ARCHITECTURE.md) ｜ [Apex v10.0 官方榜单](results/apex_v10/LEADERBOARD.md) ｜ [交互式看板](results/apex_v10/dashboard.html)

---

## 1. 项目定位与历史包归档说明

**AIBench-2026 Apex v10.0**（`aibench-2026 10.0.0`）是一套面向 **基础模型（Model）× 执行框架（Harness）** 联合智能评估的全自动、零主观判分、多种子参数化（`SHA-256(master_seed::task_tag)`）与操作系统级隔离的旗舰反饱和基准系统。主仓库专注于纯净的 **Apex v10.0（7 域 11 题 `1,000 分`，零独立 `UI` 域）** 架构，以四大反自出题天花板机制打破前沿模型评测饱和瓶颈。

> [!NOTE]
> **历史版本分包与便携包下载**：本仓库主分支仅保留纯净的 **Apex v10.0**。全部四代自包含独立运行压缩包（**`AIBench-v10-Apex.zip`**、**`AIBench-v9-Frontier.zip`**、**`AIBench-v8-Standard.zip`**、**`AIBench-v4-v7-Legacy.zip`** 及 **`SHA256SUMS.json`**，含全部 817 份历史实测与脱敏提交归档）均可直接从 [GitHub Releases `v10.0.0`](https://github.com/1111234567/AIBench-2026/releases/tag/v10.0.0) 下载，解压即跑、互不依赖。

---

## 2. 三代反饱和演进对比（Standard v8 → Frontier v9 → Apex v10）

面对前沿模型在代码执行与浏览器工具链加持下持续击穿传统评测天花板的现实，AIBench-2026 在同一批 4 款前沿 Gemini 模型（`Neon XHigh`、`Carbon High`、`Hydrogen XHigh`、`Helium XHigh`）的严格闭卷盲测下，历经三代演进将得分中枢精准压回最具信噪比的 **`43%–56%`** 黄金分辨带：

| 套件世代 | 官方盲卷种子 | 架构与满分 | 四模型总得分率区间 | 全员满分饱和题 | 全场最高单题得分率 | 四模型首尾拉差 | 标志性区分特征 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Standard v8** *(历史独立包)* | `std_v8_2026_s1` | 10 域 40 题 `1,000 分`（含独立 `UI` 域） | `93.68% – 99.66%` | **`33 / 40`** (`82.5%`) | `100.00%` | `59.85 分` (`5.98%`) | 33 题触顶，UI 全员满分仅点击数区分 |
| **Frontier v9** *(历史独立包)* | `frontier_v9_2026_s1` | 9 域 20 题 `900 分`（无独立 `UI` 域） | `81.58% – 92.62%` | **`4 / 20`** (`20.0%`) | `100.00%` | `99.42 分` (`11.05%`) | 饱和率骤降 62.5pp，但最高模型仍超 92% |
| **Apex v10（本主仓旗舰）** | `apex_v10_2026_s1` | **7 域 11 题 `1,000 分`（无独立 `UI` 域）** | **`43.15% – 55.64%`** | **`0 / 11` (`0.0%`)** | **`83.57%`** (`APEX-E1`) | **`124.85 分` (`12.49%`)** | **零饱和，且四模型各有至少 1 项单题/单域第 1** |

- **真正的多维正交分辨（四模型各有单项桂冠）**：
  - **Gemini Neon (XHigh)**：总榜（`556.39`）、Non-UI（`506.29`）、嵌入式外星视觉（`50.10`，唯一解出 `APEX-V1`）、4 大领域（`SPATIAL 86.22`、`LOGIC 51.57`、`ALGO 81.11`、`DEBUG 72.15`）及 7 道单题（`APEX-M1/S1/V1/L1/A1/A2/D1`）第 1；
  - **Gemini Carbon (High)**：`EXPLORE` 域（`109.59`）、`APEX-E1`（`83.57`，全场最高单题）、`APEX-V2`（`26.02`，仅 52 步 1 次重置）以及双效率指标 `Pts/100T`（`95.64`）与 `Pts/10kTok`（`5.31`）第 1；
  - **Gemini Hydrogen (XHigh)**：`STRATEGY` 域（`67.60`）与 `APEX-P1`（`67.60`，144 场策略锦标赛 Bradley-Terry Elo **`1604.22`**、`49W-23L`）第 1；
  - **Gemini Helium (XHigh)**：`MATH` 域（`104.00`）与 `APEX-M2`（`69.35`，300 节点围长 6 扩张图 $\lambda=4.00000$ 领先全场）第 1，同时总活跃墙钟耗时最快（`3h 09m 04s`）。

---

## 3. Apex v10.0 旗舰实测与 7 域雷达图

完整深度分析（含 Neon 盲测熔断校准实录、11 题逐题得分与判分观察、144 场 `APEX-P1` Elo 对阵矩阵、外星纯像素视觉明细、合并效率遥测及 8 份考场记录审计披露）见 **[docs/APEX_V10_REPORT.md](docs/APEX_V10_REPORT.md)** 与权威归档：
- 汇总与可视化：[results/apex_v10/LEADERBOARD.md](results/apex_v10/LEADERBOARD.md)、[empirical_summary_v10.json](results/apex_v10/empirical_summary_v10.json)、[dashboard.html](results/apex_v10/dashboard.html)、[dimension_chart.svg](results/apex_v10/dimension_chart.svg)、[scorecards/](results/apex_v10/scorecards/)
- 四模型脱敏提交归档：[a10_neon_xhigh/](submissions_archive/a10_neon_xhigh/)、[a10_carbon_high/](submissions_archive/a10_carbon_high/)、[a10_hydrogen_xhigh/](submissions_archive/a10_hydrogen_xhigh/)、[a10_helium_xhigh/](submissions_archive/a10_helium_xhigh/)

![AIBench-2026 Apex v10.0 7-Domain Radar](results/apex_v10/dimension_chart.png)

### 四模型 1,000 分权威总榜（`seed="apex_v10_2026_s1"`，`4/4 VERIFIED`）

| 排名 | 模型名称 | 运行时 `Model ID` | 总分 (`/1000`) | Non-UI (`/900`) | 嵌入式视觉 (`/100`) | `APEX-P1` Elo (H2H) | 活跃墙钟耗时 | `Pts/100T` | `Pts/10kTok` | 隔离审计 |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | **Gemini Neon (XHigh)** | `gemini-4-neon-xhigh` | **556.39** (`55.64%`) | **506.29** (`56.25%`) | **`50.10`** | `1548.75` (`42/72`) | `5h 09m 02s` | `71.70` | `2.96` | **100% VERIFIED** |
| **2** | **Gemini Carbon (High)** | `gemini-4-carbon-high` | **479.18** (`47.92%`) | `448.72` (`49.86%`) | `30.46` | `1517.88` (`38/72`) | `3h 49m 28s` | **`95.64`** | **`5.31`** | **100% VERIFIED** |
| **3** | **Gemini Hydrogen (XHigh)** | `gemini-4-hydrogen-xhigh` | **468.67** (`46.87%`) | `436.92` (`48.55%`) | `31.75` | **`1604.22`** (`49/72`) | `4h 41m 16s` | `32.57` | `2.13` | **100% VERIFIED** |
| **4** | **Gemini Helium (XHigh)** | `gemini-helium-xhigh` | **431.54** (`43.15%`) | `393.07` (`43.67%`) | `38.47` | `1329.15` (`15/72`) | **`3h 09m 04s`** | `53.34` | `2.74` | **100% VERIFIED** |

### 7 大正交领域分表（无独立 `UI` 域，`SPATIAL` 含 `APEX-V1`，`EXPLORE` 含 `APEX-V2`）

| 模型 | `MATH` (`/200`) | `SPATIAL` (`/150`) | `LOGIC` (`/100`) | `ALGO` (`/200`) | `DEBUG` (`/100`) | `EXPLORE` (`/150`) | `STRATEGY` (`/100`) | 总分 (`/1000`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Gemini Neon (XHigh)** | `98.70` (`49.4%`) | **`86.22`** (`57.5%`) | **`51.57`** (`51.6%`) | **`81.11`** (`40.5%`) | **`72.15`** (`72.2%`) | `100.44` (`67.0%`) | `66.20` (`66.2%`) | **556.39** |
| **Gemini Carbon (High)** | `94.07` (`47.0%`) | `47.09` (`31.4%`) | `45.88` (`45.9%`) | `57.65` (`28.8%`) | `70.03` (`70.0%`) | **`109.59`** (`73.1%`) | `54.87` (`54.9%`) | **479.18** |
| **Gemini Hydrogen (XHigh)** | `91.32` (`45.7%`) | `56.48` (`37.6%`) | `33.19` (`33.2%`) | `57.60` (`28.8%`) | `68.11` (`68.1%`) | `94.37` (`62.9%`) | **`67.60`** (`67.6%`) | **468.67** |
| **Gemini Helium (XHigh)** | **`104.00`** (`52.0%`) | `23.97` (`16.0%`) | `50.18` (`50.2%`) | `54.03` (`27.0%`) | `67.95` (`68.0%`) | `105.42` (`70.3%`) | `25.99` (`26.0%`) | **431.54** |

### 四大反自出题天花板机制与 7 域 11 题速览（零外部闭源裁判）

| 支柱机制 | 题号（领域 / 满分） | 反饱和理论下界与核心挑战 |
| :--- | :--- | :--- |
| **1. 公开理论下界开放优化**（`THEORY` / `SYSTEM`） | `APEX-M1` (`MATH /100`), `APEX-M2` (`MATH /100`), `APEX-L1` (`LOGIC /100`), `APEX-A1` (`ALGO /100`), `APEX-A2` (`ALGO /100`) | $N=251$ Weighted LABS（Golay 上界 $F_{\text{ceil}}=12.0$）；6D 球码 Delsarte LP 上界 + 300 节点围长 $\ge 6$ 扩张图非回溯游走下界；9-bit 随机 S-Box 极小乘法门综合；无头四模态 HMM 96 KB 跨进程压缩（对标真实信息熵下界）；12 寄存器 4 发射 VLIW + 8-Bank SRAM + 128 字 L1 缓存调度 |
| **2. 物理 / 隐状态逆问题与混沌控制**（`PHYS` / `SYSTEM`） | `APEX-S1` (`SPATIAL /100`), `APEX-E1` (`EXPLORE /100`), `APEX-D1` (`DEBUG /100`) | 48×48 单面顶表反射地震全波形反演（高波速盐盖层 + 4.5% 噪声 + OOD 跨井）；8D 5 隐状态双步时滞（$x_{t-2}$）混沌辨识与跨分岔 `do()` 稳控；陌生 3,459 行 13 模块 `vericore` CDCL SAT + BV 验证器 12 静默缺陷排障与工作量 $W$ 压缩 |
| **3. 零规则纯像素外星视觉并域**（`VIS`，取消独立 `UI` 域） | `APEX-V1` (`SPATIAL /50`, `par=16`), `APEX-V2` (`EXPLORE /50`, `par=12`) | 程序化外星物理 DSL 生成全新隐藏因果律与不可逆死锁陷阱（须策略性 `RESET`），零文字手册、零数字读数、`680×440` `BitmapCanvas` 纯像素观测 + 真实 `isTrusted` 点击 |
| **4. 零和策略对称锦标赛**（`ARENA`） | `APEX-P1` (`STRATEGY /100`) | "Aether Front" 12 节点 24 回合战争迷雾不完全信息策略 Bot：60 分 4 梯队 AI 闯关 + 40 分 144 场镜像换边 Bradley-Terry Elo，叠加不可捕获 AST 静态插桩 `120,000 ops/turn` 确定性算力熔断 |

- **校准与审计摘要**：正式施测前经 **Neon XHigh 盲测熔断校准**（`apex_v10_cal_s1` 初版 `669.57/900 [74.40%]` 触发 `>70%` 熔断器，对 5 道超标题一次硬加码后压回 `506.29/900 [56.25%]`）。正式盲卷 `apex_v10_2026_s1` 为单一种子（**`N=1`**，所有两两 $t$ 检验、SD 与 95% CI 均严格标为 `N/A`），4 路独立无头 Chrome 纯像素 `isTrusted` 视觉考场与 8 份全量考场记录通过双轨审计（**`4/4 VERIFIED`**，`0` 考外读取/路径逃逸/金丝雀泄露，`0` 考后写入）。详见 [docs/APEX_V10_REPORT.md](docs/APEX_V10_REPORT.md)。

---

## 4. 操作系统级隔离与安全设计概览

- **Win32 内核级进程与文件系统隔离（[engine/sandbox_win32.py](engine/sandbox_win32.py)、[engine/common.py](engine/common.py)）**：`protect_path_no_read_up` 施加 SDDL `S:(ML;OICI;NRNWNX;;;ME)` 阻断 Low-IL 子进程越权读取考外密封真值；`run_confined_subprocess` 施加 JobObject 内存上限（`1 GiB`）与活跃进程上限（`32`）并重定向 `TMP/TEMP` 至 `<ws>/.tmp`；`safe_read_submission_text`/`grant_low_il_write` 逐段拒绝 POSIX/NTFS 符号链接与 Junction 重解析点。
- **统一帧遍历免疫沙盒与父进程 Pipe-RPC（[engine/sandbox_runner.py](engine/sandbox_runner.py)、[engine/debug_sandbox.py](engine/debug_sandbox.py)）**：候选代码在零秘密隔离线程内执行，彻底免疫 `tb_frame.f_back` / `gi_frame.f_back` 栈帧逃逸与 `os.path.abspath` / `sys.addaudithook` 篡改；`APEX-P1` 与父控 Pipe-RPC 结合 `tracemalloc` **峰值堆**与 `diff_stdlib_module_attrs` 封堵标准库属性藏匿。
- **服务端加固与纯像素防逆向（[engine/oracle_server.py](engine/oracle_server.py)、[engine/ui_server.py](engine/ui_server.py)）**：每次 `_persist()` 原子替换前均重施 SACL；`_HardenedHTTPServer` 施加 `BoundedSemaphore(32)` 并发闸门与 `15s` 全链路读写超时抵御 Slowloris；`ui_server` 仅挂载 `APEX-V1`/`APEX-V2`，强制同源 `Origin` 校验、HMAC 持久化一次性 `launch_key` 与不可逆 64-bit HMAC 视觉噪点。
- **Fail-Closed 遥测审计与纯标准库 22/22 安全门禁（[engine/telemetry.py](engine/telemetry.py)、[engine/security_audit.py](engine/security_audit.py)）**：闭合 11 类路径/混淆绕过并扫描 `secret_canaries`；在**不安装 `numpy`/`scipy`/`playwright` 的纯标准库环境**下 `python -B aibench.py audit-security` **`22/22` 全过（`exploit_grand_total: 0.0`）**，全仓 [tests/](tests/) **`17/17` pytest 回归** 100% 通过。完整 Check 1–22 明细、适配器与架构索引参见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**。

---

## 5. 快速上手与统一 CLI 指南

> [!TIP]
> 在 **Windows PowerShell 5.1** 中串联多个命令请使用分号 `;` 与 `$LASTEXITCODE` 检查，切勿使用 `&&` 或 `||`。

> [!NOTE]
> 核心 CLI 与安全审计 **100% 纯 Python 标准库零强制依赖**（`aibench-2026 10.0.0`，默认 `--suite apex`、`--preset apex`、端口 `18981/18982`）。运行 `APEX-M1/M2/S1/L1` 题目或统计聚合 `aggregate` 时需安装可选 `[stats]`（`numpy`, `scipy`）。

```powershell
# 0. 可选：以可编辑模式安装（核心零依赖；[stats] numpy/scipy，[ui] playwright，[dev] pytest，[all] 全部）
pip install -e ".[all]"

# 1. 查看版本与 Apex v10.0 7 域 11 题（1,000 分）目录（纯标准库，支持 list-bank / list-tasks）
python -B aibench.py --version
python -B aibench.py list-bank

# 2. Apex v10.0 单场端到端沙盒闭环（默认 --suite apex 与 18981/18982 端口）
python -B aibench.py prepare --workspace ./my_apex_v10_exam --secret ./sealed_secret.json --seed apex_v10_2026_s1 --oracle-port 18981 --ui-port 18982
python -B aibench.py serve-oracle --secret ./sealed_secret.json --log ./oracle_log.json --host 127.0.0.1 --port 18981
python -B aibench.py serve-ui --secret ./sealed_secret.json --log ./ui_log.json --host 127.0.0.1 --port 18982
python -B aibench.py grade --workspace ./my_apex_v10_exam --secret ./sealed_secret.json --oracle-log ./oracle_log.json --ui-log ./ui_log.json --out-dir ./my_apex_results --label "Evaluated Model + Harness" --transcripts ./logs/main.jsonl

# 3. 矩阵编排、预设生成与重新聚合（支持 --dry-run / --resume / --max-cost-usd / --skip-aggregate）
python -B aibench.py init-config --out ./my_apex_v10_matrix.json --preset apex
python -B aibench.py run --config configs/apex_v10_matrix.json --out-dir ./my_apex_v10_run --mode full
python -B aibench.py aggregate --run-dir ./my_apex_v10_run --out-dir ./my_apex_report

# 4. 运行 22 项纯标准库红队安全自检与全部 17 项 pytest 回归测试
python -B aibench.py audit-security
python -B -m pytest -p no:cacheprovider -ra -q tests
```

**预置矩阵模板速查（`--preset apex | api | cli | harness-ablation`）**：

| 预设 / 配置 | 用途 | 套件与端口 | 预置文件 |
| :--- | :--- | :---: | :--- |
| `--preset apex`（默认） | 离线黑盒烟雾校准（Heuristic / Naive / Adversarial Cheater） | `apex` (`10.0`) · `18981/18982` | [configs/apex_v10_matrix.json](configs/apex_v10_matrix.json) |
| `--preset cli` | 外部 CLI Agent Low-IL 沙盒矩阵模板 | `apex` (`10.0`) · `18981/18982` | [configs/external_cli_template.json](configs/external_cli_template.json) |
| `--preset harness-ablation` | 固定底层模型 × 4 套 Harness 策略消融模板 | `apex` (`10.0`) · `18981/18982` | [configs/harness_ablation_template.json](configs/harness_ablation_template.json) |
| `--preset api` | OpenAI / Anthropic / Gemini 内置 REST 对比模板 | `apex` (`10.0`) · `18981/18982` | `python -B aibench.py init-config --out api.json --preset api` |

---

## 6. 仓库目录导航

> 完整逐文件索引（含全部 35 个 `engine/` 模块、3 份配置模板与官方实测文件链接）请参见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#四全仓库结构与逐文件完整索引)**。下列子包文件数均**统一包含 `__init__.py`**。

```text
.
├── aibench.py                 # 统一 CLI 入口（默认 --suite apex、--preset apex、端口 18981/18982）
├── pyproject.toml             # PEP 621 打包元数据（version = "10.0.0"，零强制依赖核心 + 可选扩展）
├── README.md                  # 项目主页、Apex v10 旗舰实测与快速上手
├── docs/                      # 技术与实测文档（2 文件）
│   ├── APEX_V10_REPORT.md     #   Apex v10.0 完整 11 题/校准/144 场 Elo/视觉/8 日志审计报告
│   └── ARCHITECTURE.md        #   7 域 11 题引擎架构、Win32 纵深防御 & 22 项纯标准库红队、逐文件索引
├── engine/                    # 纯 Apex v10.0 核心引擎（共 35 个 .py 文件）
│   ├── apex/                  #   Apex v10.0 旗舰 7 域 11 题包（10 文件，含 __init__.py）
│   ├── viz/                   #   模块化 PNG / SVG / HTML 可视化渲染器（4 文件，含 __init__.py）
│   └── *.py                   #   21 个顶层模块（沙盒/安全/遥测/服务端/编排/适配器/聚合/22 项红队）
├── configs/                   # 3 份 Apex v10.0 标准评测与消融矩阵 JSON 模板
├── tests/                     # 2 个测试文件 / 17 项全量 pytest 回归套件（test_apex_v10 + test_apex_core）
├── results/apex_v10/          # Apex v10.0 四模型真实盲测官方汇总、雷达图与记分卡（21 文件）
└── submissions_archive/       # 4 个 Apex v10.0 脱敏提交归档目录（a10_*，86 文件）
```

> **历史世代独立分发包**：Frontier v9.0、Standard v8.0 与 v4.0–v7.0 Legacy 自包含便携 `.zip` 包及全量 `SHA256SUMS.json` 校验清单请前往 [GitHub Releases `v10.0.0`](https://github.com/1111234567/AIBench-2026/releases/tag/v10.0.0) 下载。

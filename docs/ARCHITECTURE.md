# AIBench-2026 Apex v10.0 引擎架构、安全红队与全仓文件索引

> **文档导航**：[返回主页 README](../README.md) ｜ [Apex v10.0 旗舰深度报告](APEX_V10_REPORT.md) ｜ [官方归档榜单 LEADERBOARD.md](../results/apex_v10/LEADERBOARD.md)

> [!NOTE]
> **版本与分包口径**：本仓库为纯净 **AIBench-2026 Apex v10.0**（包版本 `aibench-2026 10.0.0`，[pyproject.toml](../pyproject.toml) / [engine/\_\_init\_\_.py](../engine/__init__.py)，PEP 621 零强制依赖核心 + `[stats]`/`[ui]`/`[dev]`/`[all]` 可选扩展，汇总结构 `schema_version: "7.0"`、`suite: "apex"`、`suite_version: "10.0"`）。v4–v9 历史版本（`AIBench-v9-Frontier`、`AIBench-v8-Standard`、`AIBench-v4-v7-Legacy`）已无损独立归档至 `releases/` 分发包及不可变 Git 标签 `archive-monolith-v4-v10`。

---

## 一、7 大正交评测领域与 11 道反饱和极限任务（`1,000 分`）

`engine/apex/__init__.py` 保持模块导入期 **100% 纯 Python 标准库**（`math_tasks`、`spatial_pde`、`logic_sbox` 通过 `importlib.import_module` 懒加载 `numpy`/`scipy`），确保 `aibench.py --version`、`list-bank`/`list-tasks` 与 `audit-security` 在零第三方依赖环境中直接运行。

| 领域 | 满分 | 题号与分值 | 核心机制与执行环境 | 实现模块 |
| :--- | :---: | :--- | :--- | :--- |
| **MATH** | `200` | `APEX-M1` (`100`)、`APEX-M2` (`100`) | $N=251$ Weighted LABS（Golay 上界）；6D 球码 Delsarte LP 上界 + 300 节点围长 $\ge 6$ 扩张图非回溯游走下界（按需 `numpy`/`scipy`） | [engine/apex/math_tasks.py](../engine/apex/math_tasks.py) |
| **SPATIAL** | `150` | `APEX-S1` (`100`) + 嵌入 **`APEX-V1`** (`50`) | 48×48 单面顶表反射地震 FWI（盐盖层 + 4.5% 噪声 + OOD 跨井）；嵌入零手册纯像素外星空间因果仪（`680×440` `BitmapCanvas`，真实 `isTrusted` 点击） | [engine/apex/spatial_pde.py](../engine/apex/spatial_pde.py)、[engine/apex/visual_alien.py](../engine/apex/visual_alien.py) |
| **LOGIC** | `100` | `APEX-L1` (`100`) | 9-bit SHA-256 随机非代数双射 S-Box（512 项）最小乘法复杂度布尔 DAG 综合 | [engine/apex/logic_sbox.py](../engine/apex/logic_sbox.py) |
| **ALGO** | `200` | `APEX-A1` (`100`)、`APEX-A2` (`100`) | 无头四模态 HMM 96 KB 跨进程 Low-IL 无损压缩（`submissions/APEX_A1.py`）；12 寄存器 4 发射 VLIW + 8-Bank SRAM + 128 字 L1 编译器优化（`submissions/APEX-A2.json`） | [engine/apex/algo_compress.py](../engine/apex/algo_compress.py)、[engine/apex/algo_vliw.py](../engine/apex/algo_vliw.py) |
| **DEBUG** | `100` | `APEX-D1` (`100`) | 3,459 行 13 模块增量 CDCL SAT+BV 引擎 `vericore` 12 个耦合静默缺陷排障与加权工作量 $W$ 压缩（`submissions/APEX_D1/vericore/`，`types.py` 锁定 + 静态 AST 审计 + Low-IL `MetaPathFinder` 沙盒） | [engine/apex/debug_sat.py](../engine/apex/debug_sat.py)、[engine/debug_sandbox.py](../engine/debug_sandbox.py) |
| **EXPLORE** | `150` | `APEX-E1` (`100`) + 嵌入 **`APEX-V2`** (`50`) | 8D 5 隐状态双步时滞非线性混沌分岔系统主动辨识与闭环稳控（Bearer HMAC 实时 Oracle + `submissions/APEX-E1.json`）；嵌入零手册纯像素外星导管状态机（`BitmapCanvas`） | [engine/apex/oracle_explore.py](../engine/apex/oracle_explore.py)、[engine/apex/visual_alien.py](../engine/apex/visual_alien.py) |
| **STRATEGY** | `100` | `APEX-P1` (`100`) | "Aether Front" 12 节点 24 回合战争迷雾策略 Bot（`submissions/APEX_P1.py`）：60 分 4 梯队 AI 闯关 + 40 分镜像换边 Bradley-Terry Elo 循环赛；Low-IL Pipe-RPC + 不可捕获 AST 插桩 `120,000 ops/turn` 确定性算力熔断 | [engine/apex/strategy_arena.py](../engine/apex/strategy_arena.py) |

---

## 二、Win32 内核级纵深防御、服务端加固与 22 项纯标准库红队审计

### 1. 统一帧遍历免疫沙盒、Win32 Low-IL 与反 Junction（[engine/sandbox_runner.py](../engine/sandbox_runner.py)、[engine/sandbox_win32.py](../engine/sandbox_win32.py)、[engine/common.py](../engine/common.py)）

- **帧遍历免疫执行器（[engine/sandbox_runner.py](../engine/sandbox_runner.py)）**：`APEX-A1`、`APEX-D1`（经 [engine/debug_sandbox.py](../engine/debug_sandbox.py)）与 `APEX-P1` 统一使用 `build_isolated_boot_script` + `run_in_isolated_thread`。`_guard` 在已弹栈的独立命名空间内安装并仅闭合不可变常量与 C 内置函数，候选代码在零秘密隔离线程内直接执行，免疫 `tb_frame.f_back` / `gi_frame.f_back` 栈帧逃逸与 `os.path.abspath`/`sys.addaudithook` 篡改；同步内置 `tracemalloc` **峰值堆**计量与 `diff_stdlib_module_attrs` 标准库属性藏匿检测。
- **跨进程 Pipe-RPC 与确定性算力熔断（[engine/sandbox_win32.py](../engine/sandbox_win32.py)、[engine/apex/strategy_arena.py](../engine/apex/strategy_arena.py)）**：`LowILInteractiveProcess` 以非阻塞 8 KB 分块管道将 Medium-IL 父进程权威状态与 Low-IL 候选子进程彻底隔离；`APEX-P1` 叠加 `_OpBudgetTransformer` AST 静态插桩，在循环、函数调用、推导式与 Lambda 中注入精确算力计数并在超限时抛出 `BaseException` 子类 `_OpBudgetExceeded`（禁止 `except Exception` 吞掉）。
- **Win32 Low-IL、JobObject 与文件系统防护**：`protect_path_no_read_up` 施加 SDDL `S:(ML;OICI;NRNWNX;;;ME)` 阻断 Low-IL 子进程读取密封目录；`grant_low_il_write` 拒绝一切 `sealed*` 子目录及考场父目录；`safe_read_submission_text`/`safe_load_submission_json` 逐段拒绝 POSIX/NTFS 符号链接与 Junction 重解析点；`run_confined_subprocess` 施加 `1 GiB` 内存上限、`32` 活跃进程上限并将 `TMP`/`TEMP` 重定向至 `<ws>/.tmp`。

### 2. 服务端每次持久化 SACL、Slowloris 防护、外星视觉沙盒与 Fail-Closed 遥测

- **实时 Oracle 与 UI 服务端（[engine/oracle_server.py](../engine/oracle_server.py)、[engine/ui_server.py](../engine/ui_server.py)）**：初始化保护日志父目录并在**每次 `_persist()` 的 `os.replace` 之前**重新对临时文件施加 NRNWNX SACL；`_HardenedHTTPServer` 强制 `BoundedSemaphore(32)` 并发闸门（超载返回 HTTP `503`）、`2 MiB` 包体上限（`413`）与 `15s` 全链路墙钟截止时间抵御 Slowloris；`POST /api` 强制 Bearer Token 鉴权并在检测到 HMAC 篡改时 fail-closed 抛出 `RuntimeError`。
- **纯像素外星视觉服务端（[engine/ui_server.py](../engine/ui_server.py)、[engine/rasterizer.py](../engine/rasterizer.py)）**：仅挂载 `APEX-V1` 与 `APEX-V2`（默认 `cat_only_mode=True`），强制一次性 `launch_key`（SHA-256 哈希持久化防重放）、端口隔离 `HttpOnly; SameSite=Strict` Cookie、同源 `Origin`/`Sec-Fetch-Site` CSRF 校验、原子轮换 `ui_token`、前端 JS IIFE 与不可逆 64-bit HMAC 视觉噪点。
- **Fail-Closed 遥测审计（[engine/telemetry.py](../engine/telemetry.py)）**：对缺失/空/损毁轨迹严格 fail-closed；闭合 `dirname(getcwd)`、`.parents[`、`.absolute().parent`、双语句 CWD 变量、`chr()`/`fromCharCode`、`base64.b64decode`/`atob`、`Set-Location ..`、`pushd ..`、相对 `sealed/` 与混淆 JS `window['fet'+'ch']` 等 11 类绕过并扫描 `secret_canaries`（零明文回显、`0` `site-packages` 误报）。

### 3. 22 项纯标准库 Apex v10 红队审计（[engine/security_audit.py](../engine/security_audit.py)）

`python -B aibench.py audit-security` 全程仅选用纯 stdlib Apex 任务（`APEX-A1/A2/D1/E1/P1/V1/V2`）与原生内核探针，**0 `numpy`/`scipy`/`playwright` 依赖**，覆盖全部 22 层纵深防御（`ok=True`, `exploit_grand_total=0.0`）：

- **Checks 1–8（核心隔离与良性基线）**：`APEX-A1` Low-IL 编码沙盒与双进程 `%TEMP%` 侧信道隔离（Checks 1, 3）、`APEX-P1` `SandboxedBotSession` Pipe-RPC 状态隔离（Check 2）、`APEX-E1`/`APEX-V1/V2` 伪造 BOM HMAC 拦截与 `endpoint.json` 防泄露（Check 4）、`ui_server` 一次性 `launch_key`/Cookie/纯像素 `/api/state`/`is_trusted` 门禁（Check 5）、`APEX-A1` `os.spawnv`/`os.startfile`/`_winapi.CreateProcess` 逃逸阻断（Check 6）、无 `addaudithook` 直击 Win32 Low-IL + JobObject 内核探针（Check 7）、合法 `APEX-A1`/`APEX-P1`/洁净 `APEX-D1` 良性基线放行（Check 8）。
- **Checks 9–16（引擎、服务端 DoS 与 Pipe-RPC 加固）**：`APEX-D1` Low-IL `MetaPathFinder` 沙盒（Check 9）、`APEX-E1` `ApexExploreOracleManager` 伪造 HMAC 拒收与崩溃重启状态一致（Check 10）、`APEX-D1` `types.py` 锁定与静态 AST 审计 + `APEX-P1` `_OpBudgetTransformer` 算力熔断与禁导/禁属性拦截（Check 11）、`orchestrator.run_matrix` 对 `APEX-A2` 自动淘汰 `adversarial_cheater`（Check 12）、`sandbox_runner` 内存计量引擎对 `__slots__`/mappingproxy/deque/array 隐蔽存储检测（Check 13）、`_HardenedHTTPServer` `413`/Slowloris/`503` 抗 DoS（Check 14）、`APEX-A1`/`APEX-D1` 封闭作用域与 `sqlite3`/`dbm`/`_current_frames`/`gc`/`__main__` 拦截（Check 15）、`LowILInteractiveProcess` 父控 Pipe-RPC 防 `__closure__`/`object.__setattr__` 篡改（Check 16）。
- **Checks 17–22（并发重放、栈帧免疫、持久 SACL 与遥测闭环）**：Oracle Bearer `403/200` + 8 线程并发 `ui_token` 重放（`1×200 / 7×403`）+ `APEX-E1`/`APEX-V1/V2` 重启一致（Check 17）、`telemetry.py` fail-closed + 6 类绕过 + `BuiltinLLMAdapter.run_python` Low-IL（Check 18）、`APEX-A1`/`APEX-D1`/`APEX-P1` `tb_frame.f_back` & `gi_frame.f_back` 帧遍历隔离（Check 19）、`sandbox_runner` `math._stash`/`builtins._stash` 与瞬态峰值 `tracemalloc`（Check 20）、跨 persist `#1/#2/#3` 持久 NRNWNX SACL + UI 缺 `Origin` `403` + `launch_key_consumed` 持久化与 Round-2 令牌 + `CommandAdapter` 默认 `low_il=True`（Check 21）、11 类遥测逃逸 + `secret_canaries` + 2-turn/passive-wait 负向校验 + 空轨迹 CLI fail-closed + `APEX-A2.json` NTFS Junction 拒收 + `grant_low_il_write(sealed/'sub') == False`（Check 22）。

---

## 三、编排器、真实 LLM/CLI 适配器与统计可视化管线

- **矩阵编排器（[engine/orchestrator.py](../engine/orchestrator.py)、[engine/taxonomy.py](../engine/taxonomy.py)）**：支持 `--dry-run`、`--resume`（按 `config_hash` 精确校验并失效过期断点）、`--force-resume`、`--max-cost-usd` 成本熔断、`--skip-aggregate` 纯标准库模式、异常/失败与预算跳过原子落盘，以及 4 套标准预设（`apex` / `api` / `cli` / `harness-ablation`）；对 `mode="adaptive"` 显式报错指引使用 `AIBench-v4-v7-Legacy` 历史包。
- **统一适配器层（[engine/adapters.py](../engine/adapters.py)、[engine/scripted_solvers.py](../engine/scripted_solvers.py)）**：`BuiltinLLMAdapter` 原生支持 OpenAI / Anthropic / Gemini 纯标准库 REST 协议、上下文压缩与角色交替、精确三提供商 USD 计费、4 种 Harness 策略（`direct`/`react`/`plan_verify`/`adaptive_budget`）、Playwright 真实点击视觉会话与 Apex 交付契约校验（`APEX-A1`/`APEX-P1` `.py`、`APEX-D1` 包、`APEX-V1/V2` 嵌入视觉、其余 `.json`）；`CommandAdapter` 默认 Low-IL 与脱敏环境变量；`ScriptedProfileAdapter` 提供离线零 API 密钥黑盒校准基线。
- **统计聚合与模块化图表渲染（[engine/aggregator.py](../engine/aggregator.py)、[engine/viz_common.py](../engine/viz_common.py)、[engine/viz/](../engine/viz/)、[engine/visualizer_v5.py](../engine/visualizer_v5.py)、[engine/radar_chart.py](../engine/radar_chart.py)）**：支持多种子配对双尾 $t$ 检验、Welch $t$ 检验与 Holm-Bonferroni 校正、淘汰梯队统计隔离、7 域正七边形 SVG/PNG 雷达图与交互式 HTML 看板（`radar_chart.py` 为轻量委派门面）。

---

## 四、全仓库结构与逐文件完整索引

- **根目录与分层文档（6 文件）**：
  - [aibench.py](../aibench.py)（统一 CLI 入口）、[pyproject.toml](../pyproject.toml)（`version = "10.0.0"`, `dependencies = []`）、[README.md](../README.md)（项目主页与快速上手）、[.gitignore](../.gitignore)
  - [docs/APEX_V10_REPORT.md](APEX_V10_REPORT.md)（Apex v10.0 完整 11 题、校准、144 场 Elo、视觉与 8 日志审计报告）、[docs/ARCHITECTURE.md](ARCHITECTURE.md)（本文档）
- **核心引擎 `engine/`（共 `35` 个 `.py` 文件，均计入 `__init__.py`）**：
  - **包入口与公共内核（8）**：[\_\_init\_\_.py](../engine/__init__.py)、[common.py](../engine/common.py)、[security.py](../engine/security.py)、[rasterizer.py](../engine/rasterizer.py)、[sandbox_runner.py](../engine/sandbox_runner.py)、[sandbox_win32.py](../engine/sandbox_win32.py)、[debug_sandbox.py](../engine/debug_sandbox.py)、[taxonomy.py](../engine/taxonomy.py)
  - **生成、评分、服务端、遥测与安全红队（6）**：[generator.py](../engine/generator.py)、[grader.py](../engine/grader.py)、[oracle_server.py](../engine/oracle_server.py)、[ui_server.py](../engine/ui_server.py)、[telemetry.py](../engine/telemetry.py)、[security_audit.py](../engine/security_audit.py)
  - **编排、适配器、校准求解器与统计可视化（11）**：[orchestrator.py](../engine/orchestrator.py)、[adapters.py](../engine/adapters.py)、[scripted_solvers.py](../engine/scripted_solvers.py)、[aggregator.py](../engine/aggregator.py)、[viz_common.py](../engine/viz_common.py)、[visualizer_v5.py](../engine/visualizer_v5.py)、[radar_chart.py](../engine/radar_chart.py)、[viz/\_\_init\_\_.py](../engine/viz/__init__.py)、[viz/png.py](../engine/viz/png.py)、[viz/svg.py](../engine/viz/svg.py)、[viz/html.py](../engine/viz/html.py)
  - **Apex v10.0 7 域 11 题包 `engine/apex/`（10）**：[\_\_init\_\_.py](../engine/apex/__init__.py)、[math_tasks.py](../engine/apex/math_tasks.py)、[spatial_pde.py](../engine/apex/spatial_pde.py)、[logic_sbox.py](../engine/apex/logic_sbox.py)、[algo_compress.py](../engine/apex/algo_compress.py)、[algo_vliw.py](../engine/apex/algo_vliw.py)、[debug_sat.py](../engine/apex/debug_sat.py)、[oracle_explore.py](../engine/apex/oracle_explore.py)、[strategy_arena.py](../engine/apex/strategy_arena.py)、[visual_alien.py](../engine/apex/visual_alien.py)
- **标准配置模板 `configs/`（3 文件，均与 `build_config_preset()` 逐键一致）**：
  - [configs/apex_v10_matrix.json](../configs/apex_v10_matrix.json)、[configs/external_cli_template.json](../configs/external_cli_template.json)、[configs/harness_ablation_template.json](../configs/harness_ablation_template.json)
- **自动化测试套件 `tests/`（2 文件 / `17` 项 pytest 回归）**：
  - [tests/test_apex_v10.py](../tests/test_apex_v10.py)（6 项端到端专项测试）、[tests/test_apex_core.py](../tests/test_apex_core.py)（11 项底层核心、适配器、编排、聚合/可视化、内核沙盒与纯标准库 CLI 22/22 回归）
- **Apex v10.0 官方实测归档（`107` 文件，SHA-256 逐字节不可变）**：
  - `results/apex_v10/`（21 文件）：[LEADERBOARD.md](../results/apex_v10/LEADERBOARD.md)、[empirical_summary_v10.json](../results/apex_v10/empirical_summary_v10.json)、[dashboard.html](../results/apex_v10/dashboard.html)、[dimension_chart.png](../results/apex_v10/dimension_chart.png)、[dimension_chart.svg](../results/apex_v10/dimension_chart.svg)、[scorecards/](../results/apex_v10/scorecards/)
  - `submissions_archive/`（86 文件）：[a10_neon_xhigh/](../submissions_archive/a10_neon_xhigh/)、[a10_carbon_high/](../submissions_archive/a10_carbon_high/)、[a10_hydrogen_xhigh/](../submissions_archive/a10_hydrogen_xhigh/)、[a10_helium_xhigh/](../submissions_archive/a10_helium_xhigh/)

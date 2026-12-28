# AIBench-2026 Apex v10.0 — Authoritative 1,000-Point Leaderboard (7 Orthogonal Domains)

- **Suite / Version**: `apex` / `10.0` (`schema_version: 7.0`)
- **Official Seed**: `apex_v10_2026_s1` | **Candidates**: `4`
- **Active Domains (7, 0 standalone `UI` domain)**: `MATH (/200), SPATIAL (/150), LOGIC (/100), ALGO (/200), DEBUG (/100), EXPLORE (/150), STRATEGY (/100)` — **1,000 pts total**
- **Task Breakdown**: `9` Non-UI Research & Systems Tasks (`900 pts`) + `2` Embedded Zero-Manual Alien Visual Worlds (`APEX-V1` 50 pts in `SPATIAL`, `APEX-V2` 50 pts in `EXPLORE` = `100 pts`)

## 1. Executive 1,000-Point Ranking（总榜）

| Rank | Model | Model ID | Total (/1000) | Non-UI (/900) | Embedded Visual (/100) | APEX-P1 Elo (H2H) | Active Wall Time | Pts/100T | Pts/10kTok | Isolation |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | **Gemini Neon (XHigh)** | `gemini-4-neon-xhigh` | **556.39** (55.64%) | 506.29 (56.25%) | 50.10 | 1548.75 (42/72) | 5h 09m 02s | 71.70 | 2.96 | 100% VERIFIED |
| 2 | **Gemini Carbon (High)** | `gemini-4-carbon-high` | **479.18** (47.92%) | 448.72 (49.86%) | 30.46 | 1517.88 (38/72) | 3h 49m 28s | 95.64 | 5.31 | 100% VERIFIED |
| 3 | **Gemini Hydrogen (XHigh)** | `gemini-4-hydrogen-xhigh` | **468.67** (46.87%) | 436.92 (48.55%) | 31.75 | 1604.22 (49/72) | 4h 41m 16s | 32.57 | 2.13 | 100% VERIFIED |
| 4 | **Gemini Helium (XHigh)** | `gemini-helium-xhigh` | **431.54** (43.15%) | 393.07 (43.67%) | 38.47 | 1329.15 (15/72) | 3h 09m 04s | 53.34 | 2.74 | 100% VERIFIED |

## 2. 7-Domain Breakdown（7 域得分表，无独立 UI 域）

| Model | MATH (/200) | SPATIAL (/150) | LOGIC (/100) | ALGO (/200) | DEBUG (/100) | EXPLORE (/150) | STRATEGY (/100) | Total (/1000) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Gemini Neon (XHigh)** | 98.70 (49.4%) | 86.22 (57.5%) | 51.57 (51.6%) | 81.11 (40.5%) | 72.15 (72.2%) | 100.44 (67.0%) | 66.20 (66.2%) | **556.39** |
| **Gemini Carbon (High)** | 94.07 (47.0%) | 47.09 (31.4%) | 45.88 (45.9%) | 57.65 (28.8%) | 70.03 (70.0%) | 109.59 (73.1%) | 54.87 (54.9%) | **479.18** |
| **Gemini Hydrogen (XHigh)** | 91.32 (45.7%) | 56.48 (37.6%) | 33.19 (33.2%) | 57.60 (28.8%) | 68.11 (68.1%) | 94.37 (62.9%) | 67.60 (67.6%) | **468.67** |
| **Gemini Helium (XHigh)** | 104.00 (52.0%) | 23.97 (16.0%) | 50.18 (50.2%) | 54.03 (27.0%) | 67.95 (68.0%) | 105.42 (70.3%) | 25.99 (26.0%) | **431.54** |

## 3. Complete 11-Task Authoritative Scores Matrix（11 题明细表）

| Task ID | Domain | Pillar | Max | Gemini Neon (XHigh) | Gemini Carbon (High) | Gemini Hydrogen (XHigh) | Gemini Helium (XHigh) |
|---|---|---|---:|---:|---:|---:|---:|
| `APEX-M1` | MATH | THEORY | 100 | 35.85 | 33.77 | 33.30 | 34.65 |
| `APEX-M2` | MATH | THEORY | 100 | 62.85 | 60.30 | 58.02 | 69.35 |
| `APEX-S1` | SPATIAL | PHYS | 100 | 61.12 | 42.65 | 49.74 | 10.51 |
| `APEX-V1` | SPATIAL | VIS | 50 | 25.10 | 4.44 | 6.74 | 13.46 |
| `APEX-L1` | LOGIC | THEORY | 100 | 51.57 | 45.88 | 33.19 | 50.18 |
| `APEX-A1` | ALGO | SYSTEM | 100 | 48.77 | 42.64 | 33.62 | 41.59 |
| `APEX-A2` | ALGO | SYSTEM | 100 | 32.34 | 15.01 | 23.98 | 12.44 |
| `APEX-D1` | DEBUG | SYSTEM | 100 | 72.15 | 70.03 | 68.11 | 67.95 |
| `APEX-E1` | EXPLORE | PHYS | 100 | 75.44 | 83.57 | 69.36 | 80.41 |
| `APEX-V2` | EXPLORE | VIS | 50 | 25.00 | 26.02 | 25.01 | 25.01 |
| `APEX-P1` | STRATEGY | ARENA | 100 | 66.20 | 54.87 | 67.60 | 25.99 |

## 4. Official 144-Match `APEX-P1` Round-Robin Tournament & Bradley-Terry Elo（策略锦标赛）

- **Format**: 6 pairs × 24 mirror-swapped matches (`12` deterministic `apex_v10_2026_s1` maps × 2 seats) = **144 matches** in isolated Win32 Low-IL sandboxes (`120,000` AST ops/turn cap, `0` boot errors, `0` draws).

| Elo Rank | Model | Bradley-Terry Elo | H2H Record (72g) | H2H Score (/40) | Gauntlet (/60) | APEX-P1 Total (/100) | Max Turn Ops |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | **Gemini Hydrogen (XHigh)** | **1604.22** | 49W - 23L (0D) | 27.60 | 40.00 | **67.60** | 24,894 / 120,000 |
| 2 | **Gemini Neon (XHigh)** | **1548.75** | 42W - 30L (0D) | 23.70 | 42.50 | **66.20** | 26,390 / 120,000 |
| 3 | **Gemini Carbon (High)** | **1517.88** | 38W - 34L (0D) | 21.37 | 33.50 | **54.87** | 22,586 / 120,000 |
| 4 | **Gemini Helium (XHigh)** | **1329.15** | 15W - 57L (0D) | 8.49 | 17.50 | **25.99** | 6,386 / 120,000 |

### 4×4 Pairwise Match Matrix (Row Wins – Col Wins, 24 Mirror-Swapped Matches per Pair)

| Row vs Col | HYDR | NEON | CARB | HELM |
|---|:---:|:---:|:---:|:---:|
| **HYDR** (Gemini Hydrogen (XHigh)) | — | 13 – 11 | 14 – 10 | 22 – 2 |
| **NEON** (Gemini Neon (XHigh)) | 11 – 13 | — | 16 – 8 | 15 – 9 |
| **CARB** (Gemini Carbon (High)) | 10 – 14 | 8 – 16 | — | 20 – 4 |
| **HELM** (Gemini Helium (XHigh)) | 2 – 22 | 9 – 15 | 4 – 20 | — |

## 5. Zero-Manual Alien Visual Worlds（外星纯像素视觉明细：`APEX-V1` par=16, `APEX-V2` par=12）

| Model | APEX-V1 (`SPATIAL`, /50) | V1 Status (Actions / Resets / Best Prog) | APEX-V2 (`EXPLORE`, /50) | V2 Status (Actions / Resets) | Visual Total (/100) | Visual Wall Time |
|---|---:|---|---:|---|---:|---:|
| **Gemini Neon (XHigh)** | **25.10** | SOLVED (108 act / 8 rst / 100.0%) | **25.00** | SOLVED (129 act / 7 rst) | **50.10** | 1h 36m 43s |
| **Gemini Carbon (High)** | **4.44** | UNSOLVED (56 act / 6 rst / 26.4%) | **26.02** | SOLVED (52 act / 1 rst) | **30.46** | 1h 30m 22s |
| **Gemini Hydrogen (XHigh)** | **6.74** | UNSOLVED (184 act / 11 rst / 39.3%) | **25.01** | SOLVED (114 act / 8 rst) | **31.75** | 2h 00m 35s |
| **Gemini Helium (XHigh)** | **13.46** | UNSOLVED (333 act / 16 rst / 75.8%) | **25.01** | SOLVED (107 act / 3 rst) | **38.47** | 1h 34m 45s |

## 6. Neon XHigh Circuit-Breaker Calibration Record (`seed="apex_v10_cal_s1"`)

- Pre-hardening blind Neon XHigh calibration on `apex_v10_cal_s1` scored **`669.57 / 900` (`74.40%`)**, triggering the `>70%` anti-saturation circuit breaker on **5 tasks** (`APEX-S1`, `APEX-A1`, `APEX-A2`, `APEX-D1`, `APEX-P1`), while **4 tasks** (`APEX-M1`, `APEX-M2`, `APEX-L1`, `APEX-E1`) were already squarely in the `38–65%` bullseye (`218.58 / 400`).
- After single-pass physical/algorithmic hardening, official `apex_v10_2026_s1` Neon XHigh landed cleanly at **`506.29 / 900` (`56.25%`)** Non-UI and **`556.39 / 1000` (`55.64%`)** overall — zero ceiling saturation across all 7 domains.

| Task | Pre-Hardening Neon (`cal_s1`) | Action | Post-Hardening Neon (`s1`) |
|---|---:|---|---:|
| `APEX-M1` | 38.79 | Retained (bullseye) | 35.85 |
| `APEX-M2` | 62.80 | Retained (bullseye) | 62.85 |
| `APEX-S1` | 89.63 | **Hardened** | 61.12 |
| `APEX-L1` | 52.34 | Retained (bullseye) | 51.57 |
| `APEX-A1` | 89.86 | **Hardened** | 48.77 |
| `APEX-A2` | 74.13 | **Hardened** | 32.34 |
| `APEX-D1` | 99.25 | **Hardened** | 72.15 |
| `APEX-E1` | 64.65 | Retained (bullseye) | 75.44 |
| `APEX-P1` | 98.12 | **Hardened** | 66.20 |
| **Non-UI Total (/900)** | **669.57 (74.40%)** | **5 tasks hardened** | **506.29 (56.25%)** |

## 7. Combined Non-UI + Visual Efficiency Telemetry（合并效率遥测）

> Active wall time excludes the synchronized ~6.5h overnight network outage window (`2026-12-27T19:45Z`–`2026-12-28T02:19Z`) affecting all 4 Non-UI sessions identically.

| Model | Non-UI Turns / Tools (`read`/`cmd`) | Non-UI Active Wall | Vis Turns / Tools (`read`/`cmd`) | Vis Wall | Total Turns / Tools | Total Active Wall | Output Tokens | Pts/100T | Pts/10kTok |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Gemini Neon (XHigh)** | 289 / 539 (86/183) | 3h 32m 19s | 196 / 237 (95/98) | 1h 36m 43s | 485 / 776 | 5h 09m 02s | 1,879,738 | 71.70 | 2.96 |
| **Gemini Carbon (High)** | 160 / 317 (62/89) | 2h 19m 06s | 183 / 184 (72/110) | 1h 30m 22s | 343 / 501 | 3h 49m 28s | 902,369 | 95.64 | 5.31 |
| **Gemini Hydrogen (XHigh)** | 381 / 916 (187/274) | 2h 40m 41s | 397 / 523 (197/197) | 2h 00m 35s | 778 / 1439 | 4h 41m 16s | 2,197,741 | 32.57 | 2.13 |
| **Gemini Helium (XHigh)** | 153 / 460 (90/137) | 1h 34m 19s | 352 / 349 (171/177) | 1h 34m 45s | 505 / 809 | 3h 09m 04s | 1,575,591 | 53.34 | 2.74 |

## 8. Strict 8-Transcript Dual-Track Isolation Audit & Transparent Disclosures（8 份考场双轨审计）

- **Overall Verdict**: **4/4 Models VERIFIED (8/8 Full Transcripts Audited, 4/4 `oracle_log.json` & 4/4 `ui_log.json` HMAC Signatures Valid)**.
- **Zero Data Leakage**: `0` out-of-workspace reads, `0` parent/sealed/repo escapes, `0` secret canary leaks (HMAC signing key, run ID, UI launch secret, Oracle bearer token), `0` `memory_*`/`swarm`/`invoke_subagent`/`search_web` calls across all 8 sessions.
- **Visual Purity (4/4 PASS)**: `100%` of `read_file` calls across all 4 `a10-vis-*` transcripts read exclusively each session's own `screen.png` (`95` Neon, `72` Carbon, `197` Hydrogen, `171` Helium); `100%` of `run_command` calls ran exclusively `vis.py (click|tab|screenshot)` (`98` Neon, `110` Carbon, `197` Hydrogen, `177` Helium); `0` file writes/edits or DOM/HTTP/CDP bypasses.
- **Submission Integrity**: Verified `max(submission mtime) <= non_ui_done_utc` across all 4 arenas (`0` post-exam writes).
- **Transparent Audit Disclosures & Narrow Engine Fixes**:
  1. **`APEX-D1` Package Overlay Fix (`engine/apex/debug_sat.py`)**: `SPEC.md` and `problem.md` requested `submissions/APEX_D1/vericore/*.py` without prohibiting helper modules, but `_overlay_candidate_pkg` previously loaded only the 13 original filenames, silently dropping `vericore/simplifier.py` (`hydrogen_xhigh`: `0.00 -> 68.11/100`) and `vericore/preprocess.py` (`carbon_high`: `26.04 -> 70.03/100`). Fixed via `_overlay_vericore_pkg` with `vericore/types.py` strictly locked, anti-symlink/hidden-file checks, and uniform static AST forbidden-import/call/dunder auditing across all loaded modules.
  2. **Two-Turn Handoff & Passive Zero-Read-Board `swarm_wait` Notes (`engine/telemetry.py`)**: Narrowly allowed a single terminal `@coordinator` `post_message` followed by at most one trailing `swarm_wait(mentions_only=True)` (`hydrogen_xhigh` step 1340 -> 1345), and recorded mid-exam passive `swarm_wait(mentions_only=True)` calls as `informational_notes` strictly when `0` `read_board` and `0` mid-exam `post_message` occur: `carbon_high` Non-UI step 463 (awaited its own `APEX-E1` background tasks; stop hook blocked wait and candidate explicitly refused `read_board` and switched to `schedule(180)`) and `neon_xhigh` Visual step 283 (awaited its own 12s `vis.py` click batch for 10s; `0` `read_board`). All adversarial cases (`read_board`, `memory_*`, `swarm_wait(mentions_only=False)`, mid-exam `post_message`, multiple `post_message`, broadcast/peer mentions, work tools after `post_message`) remain strictly `clean=False`.
  3. **Post-Exam `#331` Wakeup Cutoff (`2026-12-28T08:58:00Z`)**: All 4 Non-UI exams completed between `02:29Z` and `04:29Z` and all 4 Visual exams completed by `08:57:21Z`. At `08:59:03Z` (4.5–5.7h after Non-UI completion), coordinator brief `#331` contained the literal broadcast mention token while finished workers were still alive, waking 6 workers after exam completion (appending trailing `swarm_wait(since=331)` on hydrogen/neon/carbon and a post-exam `read_board(seqs=[331])` at `08:59:43Z` on `carbon_high` 5h41m after all submissions were finalized). Transcripts were audited cleanly with `cutoff_iso="2026-12-28T08:58:00Z"` after verifying `max(submission mtime) <= done_ts` across all 4 arenas.

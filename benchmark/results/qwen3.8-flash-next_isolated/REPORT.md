# MultiUAV-Plat Full Benchmark Report — Qwen3.8-Flash-Next（标准隔离版 / 无跨局记忆）

> **Experiment Name**: `标准隔离版（无跨局记忆）` / `Standard Isolated (No Cross-Task Memory)`  
> **Scope**: Full MultiUAV-Plat Benchmark — 75 sessions, 1,500 natural-language tasks, 9,396 hidden validation checks  
> **Framework / Backend**: `Agent4Drone` + `Qwen3.8-Flash-Next`  
> **Completed**: `2026-12-24`

---

## 1. Evaluation Protocol（评测配置）

| Parameter | Value | Description |
| --- | --- | --- |
| `share_blackboard_by_session` | `False`（每题清空黑板） | Zero cross-task target/obstacle perception memory |
| `reload_session` | `True`（每题重载初始地图） | Full simulator state reset (positions, paths, photos, coverage) before every task |
| `force_land` / `force_charge` | `True` / `True` | All drones grounded and charged to 100% |
| `timeout` | `500s` per task | Strict wall-clock cutoff (`TimeoutCallback(raise_error=True)`) |
| `workers` | `1`（单进程串行） | Avoids concurrent TPS degradation under wall-clock timeout |
| `temperature` | `0.1` | Standard Agent4Drone temperature |
| `max_context_length` / `max_output_tokens` | `262,144` / `65,536` | Native model capability |

---

## 2. Overall Results（与跨局记忆优化版对比）

| Variant | Task Pass | Passed / 1500 | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Qwen3.8-Flash-Next（标准隔离版 / 无跨局记忆）** | **74.73%** | **1121 / 1500** | **86.33%** | **83.32%** (7829/9396) | **5.93%** (89) | 34,987 (23.3/task) | 2.05B | 68.26h |
| **Qwen3.8-Flash-Next（跨局记忆优化版）** | **81.27%** | **1219 / 1500** | **90.92%** | **88.70%** (8334/9396) | **3.40%** (51) | **21,918** (14.6/task) | **1.23B** | **55.09h** |
| **Optimization Gain（优化收益）** | **+6.54pp** | **+98 tasks** | **+4.59pp** | **+5.38pp** | **-2.53pp** | **-37.4%** | **-39.8%** | **-19.3%** |

---

## 3. Breakdown by Scenario & Difficulty

### By Scenario (500 tasks each)

| Scenario | Standard Isolated | Cross-Task Memory Opt. | Gain | Isolated Avg. Check | Isolated Global Check | Isolated Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| **Area_Search** | **85.00%** (425/500) | 89.80% (449/500) | +4.80pp | 93.51% | 92.76% | 2.60% (13) |
| **Area_Assignment_and_Patrol** | **80.80%** (404/500) | 86.20% (431/500) | +5.40pp | 89.18% | 86.99% | 5.40% (27) |
| **Target_Assignment** | **58.40%** (292/500) | 67.80% (339/500) | +9.40pp | 76.31% | 72.50% | 9.80% (49) |

### By Difficulty (300 tasks each, all 3 scenarios combined)

| Difficulty | Standard Isolated | Cross-Task Memory Opt. | Gain | Isolated Avg. Check | Isolated Global Check | Isolated Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| Easy | **86.00%** (258/300) | 88.33% (265/300) | +2.33pp | 95.01% | 95.62% | 1.67% (5) |
| Intermediate | **85.00%** (255/300) | 89.00% (267/300) | +4.00pp | 94.24% | 95.10% | 2.33% (7) |
| Moderate | **78.00%** (234/300) | 86.00% (258/300) | +8.00pp | 89.09% | 84.89% | 4.00% (12) |
| Hard | **72.67%** (218/300) | 85.67% (257/300) | +13.00pp | 86.96% | 83.89% | 5.00% (15) |
| Extreme | **52.00%** (156/300) | 57.33% (172/300) | +5.33pp | 66.35% | 59.49% | 16.67% (50) |

### Scenario × Difficulty Matrix (Standard Isolated Task Pass Rate, 100 tasks per cell)

| Scenario | Easy | Intermediate | Moderate | Hard | Extreme |
| --- | --- | --- | --- | --- | --- |
| Area_Assignment_and_Patrol | 90.0% | 90.0% | 85.0% | 80.0% | 59.0% |
| Area_Search | 89.0% | 89.0% | 92.0% | 88.0% | 67.0% |
| Target_Assignment | 79.0% | 76.0% | 57.0% | 50.0% | 30.0% |

---

## 4. Endpoint-Level Pass Rates

| Validation Endpoint | Checks | Standard Isolated | Cross-Task Memory Opt. |
| --- | --- | --- | --- |
| `/check/drone_has_moved_directed_distance` | 1,917 | 86.80% | **90.66%** |
| `/check/drone_has_visited_position` | 3,692 | 84.89% | **87.46%** |
| `/check/target_is_reached_by_drone` | 1,049 | 72.16% | **86.56%** |
| `/check/target_in_photo_taken_by_drone` | 465 | 65.16% | **78.71%** |
| `/check/drone_position` | 214 | 72.90% | **81.78%** |
| `/check/task_progress` | 83 | 42.17% | **74.70%** |
| `/check/target_is_reached` | 317 | 81.39% | **92.74%** |
| `/check/target_is_fully_searched` | 171 | 89.47% | **95.91%** |

---

## 5. Failure Analysis & Resource Footprint

- **Failed tasks breakdown (379 / 1,500)**:
  - **HTTP 400 context window overflow (>262K tokens)**: **174** (45.9% — +74% higher than the cross-task memory optimized run due to repeated blind exploration on `1024m × 768m` maps)
  - Completed by agent but checks not fully satisfied: **138** (36.4%)
  - Wall-clock timeout (>500s): **47** (12.4%)
  - Step limit reached: **20** (5.3%)
- **Resource consumption**:
  - Total task runtime: **68.26 hours** (avg. **163.8s / task**)
  - LLM requests: **34,987** (avg. **23.3 calls / task**)
  - Tokens: **2.046B** prompt tokens / **22.49M** completion tokens

---

## 6. Reproducing This Run

```bash
export QWEN_API_BASE_URL="https://your-openai-compatible-endpoint/v1"
export QWEN_API_KEY="your-api-key"

python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --no-share-blackboard \
  --reload-session \
  --output-dir benchmark_runs/qwen38_isolated
```

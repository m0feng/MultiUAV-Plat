# MultiUAV-Plat Full Benchmark Report — Qwen3.8-Flash-Next（跨局记忆优化版）

> **Experiment Name**: `跨局记忆优化版` / `Cross-Task Session Memory Optimization`  
> **Scope**: Full MultiUAV-Plat Benchmark — 75 sessions, 1,500 natural-language tasks, 9,396 hidden validation checks  
> **Framework / Backend**: `Agent4Drone` + `Qwen3.8-Flash-Next`  
> **Completed**: `2026-12-20`

---

## 1. Optimization Overview & Evaluation Protocol（优化机制与评测配置）

Within each MultiUAV-Plat mission session, 20 tasks share the same `1024m × 768m` environment while each drone has a local perception radius of `50m` (~1% of map area). Enabling **cross-task session memory (`share_blackboard_by_session=True`)** retains locally sensed target and obstacle coordinates on the session's `PerceptionBlackboard` across sequential tasks in the same mission session (while still isolating different sessions and starting every task with a fresh LLM conversation).

| Parameter | Value | Reference |
| --- | --- | --- |
| `share_blackboard_by_session` | `True`（开启同会话跨局记忆优化） | Matches `agent4drone/llm_settings.example.json` |
| `reload_session` | `False`（同会话保留仿真状态） | Matches `controller/check_ui/agent_checker.py` default |
| `force_land` / `force_charge` | `True` / `True` | Matches CheckUI defaults |
| `timeout` | `500s` per task | Matches CheckUI default (`Agent Timeout = 500`) |
| `workers` | `1`（单进程串行） | Prevents concurrent TPS drop under wall-clock timeout |
| `temperature` | `0.1` | Matches `agent4drone/agent_api_service.py` |
| `max_context_length` / `max_output_tokens` | `262,144` / `65,536` | Native model capability |

> **Strict timeout note**: 1 early task (`Area_Assignment_and_Patrol_Extreme_4` T14) passed at `846.8s` prior to adding `raise_error = True` on `TimeoutCallback`. Strictly excluding that task yields **1218 / 1500 (81.20%)**.

---

## 2. Overall Results（跨局记忆优化版 vs 标准隔离版）

| Variant | Task Pass | Passed / 1500 | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Qwen3.8-Flash-Next（标准隔离版 / 无跨局记忆）** | 74.73% | 1121 / 1500 | 86.33% | 83.32% (7829/9396) | 5.93% (89) | 34,987 (23.3/task) | 2.05B | 68.26h |
| **Qwen3.8-Flash-Next（跨局记忆优化版）** | **81.27%** | **1219 / 1500** | **90.92%** | **88.70%** (8334/9396) | **3.40%** (51) | **21,918** (14.6/task) | **1.23B** | **55.09h** |
| **Gain（优化收益）** | **+6.54pp** | **+98 tasks** | **+4.59pp** | **+5.38pp** | **-2.53pp** | **-37.4%** | **-39.8%** | **-19.3%** |

---

## 3. Breakdown by Scenario & Difficulty

### By Scenario (500 tasks each)

| Scenario | Cross-Task Memory Opt. | Standard Isolated | Gain | Avg. Check | Global Check | Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| **Area_Search** | **89.80%** (449/500) | 85.00% (425/500) | **+4.80pp** | 96.31% | 95.11% | 1.20% (6) |
| **Area_Assignment_and_Patrol** | **86.20%** (431/500) | 80.80% (404/500) | **+5.40pp** | 93.11% | 92.71% | 2.40% (12) |
| **Target_Assignment** | **67.80%** (339/500) | 58.40% (292/500) | **+9.40pp** | 83.34% | 80.13% | 6.60% (33) |

### By Difficulty (300 tasks each, all 3 scenarios combined)

| Difficulty | Cross-Task Memory Opt. | Standard Isolated | Gain | Avg. Check | Global Check | Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| Easy | **88.33%** (265/300) | 86.00% (258/300) | +2.33pp | 96.22% | 95.56% | 1.00% (3) |
| Intermediate | **89.00%** (267/300) | 85.00% (255/300) | +4.00pp | 96.06% | 96.42% | 1.67% (5) |
| Moderate | **86.00%** (258/300) | 78.00% (234/300) | +8.00pp | 95.23% | 91.39% | 0.67% (2) |
| Hard | **85.67%** (257/300) | 72.67% (218/300) | **+13.00pp** | 94.43% | 92.17% | 1.67% (5) |
| Extreme | **57.33%** (172/300) | 52.00% (156/300) | +5.33pp | 72.68% | 69.73% | 12.00% (36) |

### Scenario × Difficulty Matrix (Cross-Task Memory Opt., 100 tasks per cell)

| Scenario | Easy | Intermediate | Moderate | Hard | Extreme |
| --- | --- | --- | --- | --- | --- |
| Area_Assignment_and_Patrol | 93.0% | 95.0% | 91.0% | 90.0% | 62.0% |
| Area_Search | 94.0% | 90.0% | 93.0% | 95.0% | 77.0% |
| Target_Assignment | 78.0% | 82.0% | 74.0% | 72.0% | 33.0% |

---

## 4. Endpoint-Level Pass Rates

| Validation Endpoint | Checks | Standard Isolated | Cross-Task Memory Opt. | Gain |
| --- | --- | --- | --- | --- |
| `/check/drone_has_moved_directed_distance` | 1,917 | 86.80% | **90.66%** | +3.86pp |
| `/check/drone_has_visited_position` | 3,692 | 84.89% | **87.46%** | +2.57pp |
| `/check/target_is_reached_by_drone` | 1,049 | 72.16% | **86.56%** | +14.40pp |
| `/check/target_in_photo_taken_by_drone` | 465 | 65.16% | **78.71%** | +13.55pp |
| `/check/drone_position` | 214 | 72.90% | **81.78%** | +8.88pp |
| `/check/task_progress` | 83 | 42.17% | **74.70%** | +32.53pp |
| `/check/target_is_reached` | 317 | 81.39% | **92.74%** | +11.35pp |
| `/check/target_is_fully_searched` | 171 | 89.47% | **95.91%** | +6.44pp |

---

## 5. Failure Analysis & Resource Efficiency

- **Failed tasks breakdown (281 / 1,500 vs. 379 / 1,500 in Standard Isolated)**:
  - Completed by agent but checks not fully satisfied: **129** (vs. 138)
  - **HTTP 400 context window overflow (>262K tokens)**: **100** (vs. 174 — **-42.5%** reduction!)
  - Wall-clock timeout (>500s): **49** (vs. 47)
  - Missing `[TASK DONE]` / step limit: **3** (vs. 20)
- **Resource consumption**:
  - Total task runtime: **55.09 hours** (avg. **132.2s / task**, vs. 68.26h)
  - LLM requests: **21,918** (avg. **14.6 calls / task**, **-37.4%** vs. 34,987)
  - Tokens: **1.231B** prompt tokens (**-39.8%**) / **18.96M** completion tokens

---

## 6. Reproducing the Benchmark

```bash
export QWEN_API_BASE_URL="https://your-openai-compatible-endpoint/v1"
export QWEN_API_KEY="your-api-key"

# Cross-task session memory optimized version (跨局记忆优化版)
python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --output-dir benchmark_runs/qwen38_cross_task_memory

# Standard isolated version (标准隔离版 / 无跨局记忆)
python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --no-share-blackboard \
  --reload-session \
  --output-dir benchmark_runs/qwen38_isolated
```

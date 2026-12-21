# MultiUAV-Plat Full Benchmark Report — Qwen3.8-Flash-Next（含跨局记忆）

> **Experiment Name**: `含跨局记忆` (`With Cross-Task Session Memory`)  
> **Scope**: Full MultiUAV-Plat Benchmark — 75 sessions, 1,500 natural-language tasks, 9,396 hidden validation checks  
> **Framework / Backend**: `Agent4Drone` + `Qwen3.8-Flash-Next`  
> **Completed**: `2026-12-20`

---

## 1. Evaluation Protocol（评测配置）

| Parameter | Value | Reference |
| --- | --- | --- |
| `share_blackboard_by_session` | `True`（含跨局/同会话黑板共享） | Matches `agent4drone/llm_settings.example.json` |
| `reload_session` | `False`（同会话内不重置场景） | Matches `controller/check_ui/agent_checker.py` default |
| `force_land` / `force_charge` | `True` / `True` | Matches CheckUI defaults |
| `timeout` | `500s` per task | Matches CheckUI default (`Agent Timeout = 500`) |
| `workers` | `1`（单进程串行） | Prevents concurrent TPS drop under wall-clock timeout |
| `temperature` | `0.1` | Matches `agent4drone/agent_api_service.py` |
| `max_context_length` / `max_output_tokens` | `262,144` / `65,536` | Native model capability |

> **Note on cross-task memory (`含跨局记忆`)**: Across the 75 sessions, sessions are 100% isolated from each other and each task starts with a fresh LLM conversation. Within the same session (20 tasks sharing one `1024m × 768m` map with `50m` drone perception radius), `share_blackboard_by_session=True` retains locally sensed target/obstacle coordinates on the perception blackboard across tasks, and `reload_session=False` preserves simulator state (matching CheckUI defaults).  
> **Strict timeout note**: 1 early task (`Area_Assignment_and_Patrol_Extreme_4` T14) passed at `846.8s` prior to adding `raise_error = True` on `TimeoutCallback`. Strictly excluding that task yields **1218 / 1500 (81.20%)**.

---

## 2. Overall Results vs. Paper Leaderboard (arXiv:2606.31073)

| Method + Backend | Task Pass | Passed / 1500 | Avg. Check | Global Check | Fully Failed | API Calls |
| --- | --- | --- | --- | --- | --- | --- |
| **Agent4Drone + Qwen3.8-Flash-Next（含跨局记忆）** | **81.27%** | **1219 / 1500** | **90.92%** | **88.70%** (8334/9396) | **3.40%** (51) | **21,918** |
| Agent4Drone + DeepSeek V4 Pro (Paper #1) | 70.27% | 1054 / 1500 | 84.86% | 82.82% | 6.20% (93) | >35,000 |
| Agent4Drone + DeepSeek V4 Flash (Paper #2) | 69.60% | 1044 / 1500 | 83.40% | 80.76% | 6.80% (102) | — |
| ReAct + DeepSeek V4 Pro (Paper #3) | 63.60% | 954 / 1500 | 79.72% | 73.09% | 7.87% (118) | — |
| Agent4Drone + doubao-2-pro (Paper #4) | 57.93% | 869 / 1500 | 74.58% | 71.96% | 12.93% (194) | — |
| ReAct + qwen3.5 (Paper #5) | 41.93% | 629 / 1500 | 59.42% | 56.29% | 22.20% (333) | — |

---

## 3. Breakdown by Scenario & Difficulty

### By Scenario (500 tasks each)

| Scenario | Qwen3.8 Task Pass | Paper DeepSeek V4 Pro | Delta | Avg. Check | Global Check | Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| **Area_Search** | **89.80%** (449/500) | 79.80% | **+10.00pp** | 96.31% | 95.11% | 1.20% (6) |
| **Area_Assignment_and_Patrol** | **86.20%** (431/500) | 75.00% | **+11.20pp** | 93.11% | 92.71% | 2.40% (12) |
| **Target_Assignment** | **67.80%** (339/500) | 56.00% | **+11.80pp** | 83.34% | 80.13% | 6.60% (33) |

### By Difficulty (300 tasks each, all 3 scenarios combined)

| Difficulty | Task Pass | Avg. Check | Global Check | Fully Failed |
| --- | --- | --- | --- | --- |
| Easy | **88.33%** (265/300) | 96.22% | 95.56% | 1.00% (3) |
| Intermediate | **89.00%** (267/300) | 96.06% | 96.42% | 1.67% (5) |
| Moderate | **86.00%** (258/300) | 95.23% | 91.39% | 0.67% (2) |
| Hard | **85.67%** (257/300) | 94.43% | 92.17% | 1.67% (5) |
| Extreme | **57.33%** (172/300) | 72.68% | 69.73% | 12.00% (36) |

### Scenario × Difficulty Matrix (Task Pass Rate, 100 tasks per cell)

| Scenario | Easy | Intermediate | Moderate | Hard | Extreme |
| --- | --- | --- | --- | --- | --- |
| Area_Assignment_and_Patrol | 93.0% | 95.0% | 91.0% | 90.0% | 62.0% |
| Area_Search | 94.0% | 90.0% | 93.0% | 95.0% | 77.0% |
| Target_Assignment | 78.0% | 82.0% | 74.0% | 72.0% | 33.0% |

---

## 4. Endpoint-Level Pass Rates (Paper Table 6 Comparison)

| Validation Endpoint | Checks | Qwen3.8（含跨局记忆） | Paper DeepSeek V4 Pro |
| --- | --- | --- | --- |
| `/check/drone_has_moved_directed_distance` | 1,917 | 90.66% | **98.85%** |
| `/check/drone_has_visited_position` | 3,692 | **87.46%** | 80.55% |
| `/check/target_is_reached_by_drone` | 1,049 | **86.56%** | 65.40% |
| `/check/target_in_photo_taken_by_drone` | 465 | **78.71%** | 51.61% |
| `/check/drone_position` | 214 | **81.78%** | 69.63% |
| `/check/task_progress` | 83 | **74.70%** | 50.60% |
| `/check/target_is_reached` | 317 | **92.74%** | 84.54% |
| `/check/target_is_fully_searched` | 171 | **95.91%** | 80.12% |

---

## 5. Failure Analysis & Resource Footprint

- **Failed tasks breakdown (281 / 1,500)**:
  - Completed by agent but checks not fully satisfied: **129** (45.9%)
  - **HTTP 400 context window overflow (>262K tokens)**: **100** (35.6%, concentrated in `Extreme` multi-drone/multi-target tasks)
  - Wall-clock timeout (>500s): **49** (17.4%)
  - Missing `[TASK DONE]` / step limit: **3** (2 + 1)
- **Resource consumption**:
  - Total task runtime: **55.09 hours** (avg. **132.2s / task**)
  - LLM requests: **21,918** (avg. **14.6 calls / task**, vs. >35,000 for DeepSeek V4 Pro)
  - Tokens: **1.231B** prompt tokens / **18.96M** completion tokens

---

## 6. Reproducing the Benchmark

```bash
export QWEN_API_BASE_URL="https://your-openai-compatible-endpoint/v1"
export QWEN_API_KEY="your-api-key"

# With cross-task session memory (含跨局记忆, default)
python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --output-dir benchmark_runs/qwen38_cross_task_memory

# Strict per-task isolated ablation (不含跨局记忆)
python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --no-share-blackboard \
  --reload-session \
  --output-dir benchmark_runs/qwen38_isolated
```

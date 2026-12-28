# MultiUAV-Plat Full Benchmark Report — Qwen3.8-Flash-Next（跨局记忆 + 上下文压缩双优化版）

> **Experiment Name**: `跨局记忆 + 上下文压缩双优化版` / `Cross-Task Memory + Context Compaction Optimization`  
> **Scope**: Full MultiUAV-Plat Benchmark — 75 sessions, 1,500 natural-language tasks, 9,396 hidden validation checks  
> **Framework / Backend**: `Agent4Drone` + `Qwen3.8-Flash-Next`  
> **Completed**: `2026-12-27`

---

## 1. Optimization Overview & Protocol（双优化机制与评测配置）

Building on **Cross-Task Session Memory (`share_blackboard_by_session=True`)**, this run adds our **Blackboard-Aware Context Compaction Middleware (`UAVContextCompactionMiddleware`)**:

- **Layer 0 (Intra-Turn Parallel Blackboard Deduplication)**: deduplicates identical `blackboard` JSON snapshots across parallel tool calls within the same turn while preserving KV-cache stability.
- **Layer 1 (Soft Observation Folding @ 45% context)**: folds stale `blackboard`/`nearby`/`waypoints`/`obstacles` fields and strips outdated `reasoning_content` beyond the recent 6-turn window, keeping only the latest full blackboard snapshot.
- **Layer 2 (Hard Atomic Pruning @ 72%) + Emergency Overflow Retry**: guarantees atomic `(AIMessage, ToolMessage...)` pairing and injects a live `PerceptionBlackboard` recap if ever needed.

Across all **1,500 tasks**, Layer 0 + Layer 1 triggered on **693 tasks** (**6,715** compaction events, **101,427** redundant tool observations folded, **~737M** estimated tokens saved) with **0 dropped turns**, **0 emergency retries**, and **0 HTTP 400 context-window overflows** (down from 174 in Standard Isolated and 100 in Cross-Task Memory Opt).

| Parameter | Value |
| --- | --- |
| `share_blackboard_by_session` | `True` |
| `reload_session` | `False` |
| `enable_context_compaction` | `True` (`soft_ratio=0.45`, `hard_ratio=0.72`, `keep_recent_turns=6`) |
| `force_land` / `force_charge` | `True` / `True` |
| `timeout` / `workers` / `temperature` | `500s` / `1` / `0.1` |

---

## 2. Three-Stage Optimization Progression（三阶段递进对比）

| Stage | Task Pass | Passed / 1500 | Avg. Check | Global Check | Fully Failed | HTTP 400 | Prompt Tokens | API Calls |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **1. Standard Isolated (Baseline)** | 74.73% | 1121 / 1500 | 86.33% | 83.32% | 5.93% (89) | 174 | 2.05B | 34,987 |
| **2. + Cross-Task Memory Opt.** | 81.27% (`+6.54pp`) | 1219 / 1500 | 90.92% | 88.70% | 3.40% (51) | 100 | 1.23B (`-39.8%`) | 21,918 |
| **3. + Memory + Context Compaction** | **82.40%** (`+7.67pp`) | **1236 / 1500** | **91.40%** | 88.24% (8291/9396) | **3.00%** (45) | **0 (-100%)** | **0.80B (`-61.0%`)** | 22,729 |

- **Incremental gain over Cross-Task Memory Opt.**: **+1.13pp** (`+17` net tasks: `+88` recovered incl. **37** directly recovered from HTTP 400, `-71` regressed), **-35.1%** prompt tokens (`1.23B → 0.80B`), **-100%** HTTP 400 overflows (`100 → 0`).
- **Cumulative gain over Standard Isolated**: **+7.67pp** (`+115` net tasks: `+163` recovered incl. **77** from HTTP 400, `-48` regressed), **-49.4%** fully failed tasks (`89 → 45`), **-61.0%** prompt tokens (`2.05B → 0.80B`).

---

## 3. Breakdown by Scenario & Difficulty

### By Scenario (500 tasks each)

| Scenario | Isolated | Memory Opt. | **Memory + Compaction** | Cumulative Gain | Avg. Check | Global Check | Fully Failed |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Area_Search** | 85.00% | 89.80% | **91.20%** (456/500) | **+6.20pp** | 96.82% | 97.01% | 1.40% (7) |
| **Area_Assignment_and_Patrol** | 80.80% | 86.20% | **86.40%** (432/500) | **+5.60pp** | 93.36% | 90.01% | 2.00% (10) |
| **Target_Assignment** | 58.40% | 67.80% | **69.60%** (348/500) | **+11.20pp** | 84.01% | 79.46% | 5.60% (28) |

### By Difficulty (300 tasks each, all 3 scenarios combined)

| Difficulty | Isolated | Memory Opt. | **Memory + Compaction** | vs. Memory Opt. | vs. Isolated | Fully Failed |
| --- | --- | --- | --- | --- | --- | --- |
| Easy | 86.00% | 88.33% | **91.33%** (274/300) | +3.00pp | +5.33pp | 0.33% (1) |
| Intermediate | 85.00% | 89.00% | **89.00%** (267/300) | +0.00pp | +4.00pp | 0.67% (2) |
| Moderate | 78.00% | 86.00% | **86.33%** (259/300) | +0.33pp | +8.33pp | 1.33% (4) |
| Hard | 72.67% | 85.67% | **83.00%** (249/300) | -2.67pp | +10.33pp | 3.00% (9) |
| **Extreme** | 52.00% | 57.33% | **62.33%** (187/300) | **+5.00pp** | **+10.33pp** | 9.67% (29) |

### Scenario × Difficulty Matrix (Memory + Compaction, 100 tasks per cell)

| Scenario | Easy | Intermediate | Moderate | Hard | Extreme |
| --- | --- | --- | --- | --- | --- |
| Area_Assignment_and_Patrol | 97.0% | 95.0% | 88.0% | 85.0% | 67.0% |
| Area_Search | 93.0% | 91.0% | 96.0% | 94.0% | 82.0% |
| Target_Assignment | 84.0% | 81.0% | 75.0% | 70.0% | 38.0% |

---

## 4. Endpoint-Level Pass Rates

| Validation Endpoint | Checks | Isolated | Memory Opt. | **Memory + Compaction** |
| --- | --- | --- | --- | --- |
| `/check/drone_has_moved_directed_distance` | 1,917 | 86.80% | 90.66% | **90.61%** |
| `/check/drone_has_visited_position` | 3,692 | 84.89% | 87.46% | 85.92% |
| `/check/target_is_reached_by_drone` | 1,049 | 72.16% | 86.56% | **86.46%** |
| `/check/target_in_photo_taken_by_drone` | 465 | 65.16% | 78.71% | **81.29%** |
| `/check/drone_position` | 214 | 72.90% | 81.78% | 78.50% |
| `/check/task_progress` | 83 | 42.17% | 74.70% | **80.72%** |
| `/check/target_is_reached` | 317 | 81.39% | 92.74% | **92.43%** |
| `/check/target_is_fully_searched` | 171 | 89.47% | 95.91% | 94.15% |

---

## 5. Failure Analysis & Resource Footprint

- **Failed tasks breakdown (264 / 1,500)**:
  - **HTTP 400 context window overflow (>262K tokens)**: **0** (down from 174 isolated / 100 memory-opt)
  - Wall-clock timeout (>500s): **146** (long multi-drone tasks that previously crashed early with HTTP 400 now run cleanly up to the 500s budget)
  - Completed by agent but checks not fully satisfied: **116**
  - Step limit reached: **2**
- **Resource consumption**:
  - Total task runtime: **62.10 hours** (avg. **149.0s / task**)
  - LLM requests: **22,729** (avg. **15.2 calls / task**)
  - Tokens: **798.7M** prompt tokens (**-35.1%** vs. Memory Opt., **-61.0%** vs. Isolated) / **21.35M** completion tokens

---

## 6. Reproducing This Run

```bash
export QWEN_API_BASE_URL="https://your-openai-compatible-endpoint/v1"
export QWEN_API_KEY="your-api-key"

python benchmark/run_headless_benchmark.py \
  --model Qwen3.8-Flash-Next \
  --workers 1 \
  --timeout 500 \
  --share-blackboard \
  --no-reload-session \
  --context-compaction \
  --output-dir benchmark_runs/qwen38_mem_compact
```

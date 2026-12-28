# MultiUAV-Plat Benchmark Analysis & Paired Comparison Report

## 1. Overall Summary

| Run | Task Pass | Passed / Total | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Cross-Task Memory** | **81.27%** | 1219 / 1500 | 90.92% | 88.70% (8334/9396) | 3.40% (51) | 21,918 (14.6/task) | 1.23B | 55.09h |
| **Memory + Compaction** | **82.40%** | 1236 / 1500 | 91.40% | 88.24% (8291/9396) | 3.00% (45) | 22,729 (15.2/task) | 0.80B | 62.10h |

## 2. Breakdown by Scenario

| Scenario | Cross-Task Memory Task Pass | Memory + Compaction Task Pass | Delta |
| --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 86.20% (431/500) | 86.40% (432/500) | **+0.20pp** |
| **Area_Search** | 89.80% (449/500) | 91.20% (456/500) | **+1.40pp** |
| **Target_Assignment** | 67.80% (339/500) | 69.60% (348/500) | **+1.80pp** |

![Scenario Comparison](charts_mem_vs_compact/scenario_comparison.png)

## 3. Breakdown by Difficulty

| Difficulty | Cross-Task Memory Task Pass | Memory + Compaction Task Pass | Delta |
| --- | --- | --- | --- |
| **Easy** | 88.33% (265/300) | 91.33% (274/300) | **+3.00pp** |
| **Intermediate** | 89.00% (267/300) | 89.00% (267/300) | **+0.00pp** |
| **Moderate** | 86.00% (258/300) | 86.33% (259/300) | **+0.33pp** |
| **Hard** | 85.67% (257/300) | 83.00% (249/300) | **-2.67pp** |
| **Extreme** | 57.33% (172/300) | 62.33% (187/300) | **+5.00pp** |

![Difficulty Curves](charts_mem_vs_compact/difficulty_curves.png)

## 4. Failure Root-Cause & Near-Miss Breakdown

| Failure Category | Cross-Task Memory | Memory + Compaction |
| --- | --- | --- |
| Completed (Checks Unmet) | 129 | 116 |
| HTTP 400 (Context Overflow) | 100 | 0 |
| Timeout (>500s) | 49 | 146 |
| Step Limit Reached | 1 | 2 |
| Missing [TASK DONE] | 2 | 0 |
| *Near-Miss (Only 1 Check Failed)* | 85 (all failed: 123) | 79 (all failed: 110) |

![Failure Breakdown](charts_mem_vs_compact/failure_breakdown.png)

## 5. Paired Task Transition Analysis (Cross-Task Memory → Memory + Compaction)

Across **1500** paired tasks: **1148** both pass, **88** recovered (`Fail → Pass`), **71** regressed (`Pass → Fail`), **193** both fail — **Net Gain: `+17` tasks (+1.13pp)**.

| Scenario | Both Pass | Fail → Pass (Recovered) | Pass → Fail (Regressed) | Both Fail | Net Gain |
| --- | --- | --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 409 | +23 | -22 | 46 | **+1** |
| **Area_Search** | 430 | +26 | -19 | 25 | **+7** |
| **Target_Assignment** | 309 | +39 | -30 | 122 | **+9** |

**Recovered tasks by original failure mode in baseline**:

- Completed (Checks Unmet): **41** tasks recovered
- HTTP 400 (Context Overflow): **37** tasks recovered
- Timeout (>500s): **10** tasks recovered

![Paired Transitions](charts_mem_vs_compact/paired_transitions.png)

## 6. Key Validation Endpoint Pass Rates

| Endpoint | Checks | Cross-Task Memory | Memory + Compaction | Delta |
| --- | --- | --- | --- | --- |
| `/check/drone_has_visited_position` | 3,692 | 87.46% | 85.92% | **-1.54pp** |
| `/check/drone_has_moved_directed_distance` | 1,917 | 90.66% | 90.61% | **-0.05pp** |
| `/check/target_is_reached_by_drone` | 1,049 | 86.56% | 86.46% | **-0.10pp** |
| `/check/target_in_photo_taken_by_drone` | 465 | 78.71% | 81.29% | **+2.58pp** |
| `/check/drone_hovering` | 431 | 99.07% | 100.00% | **+0.93pp** |
| `/check/target_is_reached` | 317 | 92.74% | 92.43% | **-0.31pp** |
| `/check/drone_has_taken_photo` | 278 | 90.65% | 93.88% | **+3.23pp** |
| `/check/drone_on_ground` | 271 | 88.56% | 84.87% | **-3.69pp** |
| `/check/drone_position` | 214 | 81.78% | 78.50% | **-3.28pp** |
| `/check/target_is_fully_searched` | 171 | 95.91% | 94.15% | **-1.76pp** |

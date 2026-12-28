# MultiUAV-Plat Benchmark Analysis & Paired Comparison Report

## 1. Overall Summary

| Run | Task Pass | Passed / Total | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Standard Isolated** | **74.73%** | 1121 / 1500 | 86.33% | 83.32% (7829/9396) | 5.93% (89) | 34,987 (23.3/task) | 2.05B | 68.26h |
| **Cross-Task Memory** | **81.27%** | 1219 / 1500 | 90.92% | 88.70% (8334/9396) | 3.40% (51) | 21,918 (14.6/task) | 1.23B | 55.09h |
| **Memory + Compaction** | **82.40%** | 1236 / 1500 | 91.40% | 88.24% (8291/9396) | 3.00% (45) | 22,729 (15.2/task) | 0.80B | 62.10h |

## 2. Breakdown by Scenario

| Scenario | Standard Isolated Task Pass | Cross-Task Memory Task Pass | Memory + Compaction Task Pass |
| --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 80.80% (404/500) | 86.20% (431/500) | 86.40% (432/500) |
| **Area_Search** | 85.00% (425/500) | 89.80% (449/500) | 91.20% (456/500) |
| **Target_Assignment** | 58.40% (292/500) | 67.80% (339/500) | 69.60% (348/500) |

![Scenario Comparison](charts_3stage/scenario_comparison.png)

## 3. Breakdown by Difficulty

| Difficulty | Standard Isolated Task Pass | Cross-Task Memory Task Pass | Memory + Compaction Task Pass |
| --- | --- | --- | --- |
| **Easy** | 86.00% (258/300) | 88.33% (265/300) | 91.33% (274/300) |
| **Intermediate** | 85.00% (255/300) | 89.00% (267/300) | 89.00% (267/300) |
| **Moderate** | 78.00% (234/300) | 86.00% (258/300) | 86.33% (259/300) |
| **Hard** | 72.67% (218/300) | 85.67% (257/300) | 83.00% (249/300) |
| **Extreme** | 52.00% (156/300) | 57.33% (172/300) | 62.33% (187/300) |

![Difficulty Curves](charts_3stage/difficulty_curves.png)

## 4. Failure Root-Cause & Near-Miss Breakdown

| Failure Category | Standard Isolated | Cross-Task Memory | Memory + Compaction |
| --- | --- | --- | --- |
| Completed (Checks Unmet) | 138 | 129 | 116 |
| HTTP 400 (Context Overflow) | 174 | 100 | 0 |
| Timeout (>500s) | 47 | 49 | 146 |
| Step Limit Reached | 20 | 1 | 2 |
| Missing [TASK DONE] | 0 | 2 | 0 |
| *Near-Miss (Only 1 Check Failed)* | 95 (all failed: 148) | 85 (all failed: 123) | 79 (all failed: 110) |

![Failure Breakdown](charts_3stage/failure_breakdown.png)

## 5. Paired Task Transition Analysis (Standard Isolated → Memory + Compaction)

Across **1500** paired tasks: **1073** both pass, **163** recovered (`Fail → Pass`), **48** regressed (`Pass → Fail`), **216** both fail — **Net Gain: `+115` tasks (+7.67pp)**.

| Scenario | Both Pass | Fail → Pass (Recovered) | Pass → Fail (Regressed) | Both Fail | Net Gain |
| --- | --- | --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 386 | +46 | -18 | 50 | **+28** |
| **Area_Search** | 413 | +43 | -12 | 32 | **+31** |
| **Target_Assignment** | 274 | +74 | -18 | 134 | **+56** |

**Recovered tasks by original failure mode in baseline**:

- HTTP 400 (Context Overflow): **77** tasks recovered
- Completed (Checks Unmet): **62** tasks recovered
- Timeout (>500s): **18** tasks recovered
- Step Limit Reached: **6** tasks recovered

![Paired Transitions](charts_3stage/paired_transitions.png)

## 6. Key Validation Endpoint Pass Rates

| Endpoint | Checks | Standard Isolated | Cross-Task Memory | Memory + Compaction |
| --- | --- | --- | --- | --- |
| `/check/drone_has_visited_position` | 3,692 | 84.89% | 87.46% | 85.92% |
| `/check/drone_has_moved_directed_distance` | 1,917 | 86.80% | 90.66% | 90.61% |
| `/check/target_is_reached_by_drone` | 1,049 | 72.16% | 86.56% | 86.46% |
| `/check/target_in_photo_taken_by_drone` | 465 | 65.16% | 78.71% | 81.29% |
| `/check/drone_hovering` | 431 | 100.00% | 99.07% | 100.00% |
| `/check/target_is_reached` | 317 | 81.39% | 92.74% | 92.43% |
| `/check/drone_has_taken_photo` | 278 | 88.49% | 90.65% | 93.88% |
| `/check/drone_on_ground` | 271 | 80.81% | 88.56% | 84.87% |
| `/check/drone_position` | 214 | 72.90% | 81.78% | 78.50% |
| `/check/target_is_fully_searched` | 171 | 89.47% | 95.91% | 94.15% |

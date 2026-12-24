# MultiUAV-Plat Benchmark Analysis & Paired Comparison Report

## 1. Overall Summary

| Run | Task Pass | Passed / Total | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Standard Isolated** | **74.73%** | 1121 / 1500 | 86.33% | 83.32% (7829/9396) | 5.93% (89) | 34,987 (23.3/task) | 2.05B | 68.26h |
| **Cross-Task Memory Opt** | **81.27%** | 1219 / 1500 | 90.92% | 88.70% (8334/9396) | 3.40% (51) | 21,918 (14.6/task) | 1.23B | 55.09h |

## 2. Breakdown by Scenario

| Scenario | Standard Isolated Task Pass | Cross-Task Memory Opt Task Pass | Delta |
| --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 80.80% (404/500) | 86.20% (431/500) | **+5.40pp** |
| **Area_Search** | 85.00% (425/500) | 89.80% (449/500) | **+4.80pp** |
| **Target_Assignment** | 58.40% (292/500) | 67.80% (339/500) | **+9.40pp** |

![Scenario Comparison](charts/scenario_comparison.png)

## 3. Breakdown by Difficulty

| Difficulty | Standard Isolated Task Pass | Cross-Task Memory Opt Task Pass | Delta |
| --- | --- | --- | --- |
| **Easy** | 86.00% (258/300) | 88.33% (265/300) | **+2.33pp** |
| **Intermediate** | 85.00% (255/300) | 89.00% (267/300) | **+4.00pp** |
| **Moderate** | 78.00% (234/300) | 86.00% (258/300) | **+8.00pp** |
| **Hard** | 72.67% (218/300) | 85.67% (257/300) | **+13.00pp** |
| **Extreme** | 52.00% (156/300) | 57.33% (172/300) | **+5.33pp** |

![Difficulty Curves](charts/difficulty_curves.png)

## 4. Failure Root-Cause & Near-Miss Breakdown

| Failure Category | Standard Isolated | Cross-Task Memory Opt |
| --- | --- | --- |
| Completed (Checks Unmet) | 138 | 129 |
| HTTP 400 (Context Overflow) | 174 | 100 |
| Timeout (>500s) | 47 | 49 |
| Step Limit Reached | 20 | 1 |
| Missing [TASK DONE] | 0 | 2 |
| *Near-Miss (Only 1 Check Failed)* | 95 (all failed: 148) | 85 (all failed: 123) |

![Failure Breakdown](charts/failure_breakdown.png)

## 5. Paired Task Transition Analysis (Standard Isolated → Cross-Task Memory Opt)

Across **1500** paired tasks: **1056** both pass, **163** recovered (`Fail → Pass`), **65** regressed (`Pass → Fail`), **216** both fail — **Net Gain: `+98` tasks (+6.53pp)**.

| Scenario | Both Pass | Fail → Pass (Recovered) | Pass → Fail (Regressed) | Both Fail | Net Gain |
| --- | --- | --- | --- | --- | --- |
| **Area_Assignment_and_Patrol** | 387 | +44 | -17 | 52 | **+27** |
| **Area_Search** | 409 | +40 | -16 | 35 | **+24** |
| **Target_Assignment** | 260 | +79 | -32 | 129 | **+47** |

**Recovered tasks by original failure mode in baseline**:

- HTTP 400 (Context Overflow): **73** tasks recovered
- Completed (Checks Unmet): **66** tasks recovered
- Timeout (>500s): **14** tasks recovered
- Step Limit Reached: **10** tasks recovered

![Paired Transitions](charts/paired_transitions.png)

## 6. Key Validation Endpoint Pass Rates

| Endpoint | Checks | Standard Isolated | Cross-Task Memory Opt | Delta |
| --- | --- | --- | --- | --- |
| `/check/drone_has_visited_position` | 3,692 | 84.89% | 87.46% | **+2.57pp** |
| `/check/drone_has_moved_directed_distance` | 1,917 | 86.80% | 90.66% | **+3.86pp** |
| `/check/target_is_reached_by_drone` | 1,049 | 72.16% | 86.56% | **+14.40pp** |
| `/check/target_in_photo_taken_by_drone` | 465 | 65.16% | 78.71% | **+13.55pp** |
| `/check/drone_hovering` | 431 | 100.00% | 99.07% | **-0.93pp** |
| `/check/target_is_reached` | 317 | 81.39% | 92.74% | **+11.35pp** |
| `/check/drone_has_taken_photo` | 278 | 88.49% | 90.65% | **+2.16pp** |
| `/check/drone_on_ground` | 271 | 80.81% | 88.56% | **+7.75pp** |
| `/check/drone_position` | 214 | 72.90% | 81.78% | **+8.88pp** |
| `/check/target_is_fully_searched` | 171 | 89.47% | 95.91% | **+6.44pp** |

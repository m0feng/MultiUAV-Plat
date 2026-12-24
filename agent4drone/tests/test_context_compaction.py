import json
from pathlib import Path
import sys
from typing import Any, List, Optional

from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from blackboard import PerceptionBlackboard
from context_compaction import (
    UAVContextCompactionMiddleware,
    compact_messages,
    estimate_messages_tokens,
    is_context_overflow_error,
    split_into_atomic_groups,
)


def _large_blackboard(num_obstacles: int = 30, num_targets: int = 15) -> dict:
    return {
        "targets": [
            {"id": f"tgt-{i}", "name": f"Target {i}", "position": {"x": i * 25.0, "y": i * 15.0, "z": 0.0}}
            for i in range(num_targets)
        ],
        "obstacles": [
            {
                "id": f"obs-{i}",
                "name": f"Obstacle {i}",
                "position": {"x": i * 20.0, "y": i * 30.0, "z": 10.0},
                "radius": 15.0,
                "height": 40.0,
            }
            for i in range(num_obstacles)
        ],
        "drones": [
            {"id": f"d-{i}", "name": f"Drone {i}", "position": {"x": i * 10.0, "y": 20.0, "z": 15.0}}
            for i in range(8)
        ],
    }


def _make_turn(turn_idx: int, parallel_calls: int = 1, include_reasoning: bool = False) -> List[BaseMessage]:
    bb = _large_blackboard()
    tool_calls = [
        {"id": f"tc-{turn_idx}-{j}", "name": "move_to_and_sense", "args": {"input_json": f'{{"drone_id":"d-{j}"}}'}}
        for j in range(parallel_calls)
    ]
    additional_kwargs = {}
    if include_reasoning:
        additional_kwargs["reasoning_content"] = f"Long chain of thought for turn {turn_idx}: " + ("thinking " * 250)
    ai = AIMessage(
        content=f"Executing turn {turn_idx} " + ("detail " * 80),
        tool_calls=tool_calls,
        additional_kwargs=additional_kwargs,
    )
    msgs: List[BaseMessage] = [ai]
    for j in range(parallel_calls):
        payload = {
            "move_result": {
                "status": "success",
                "drone_id": f"d-{j}",
                "position": {"x": 100.0 + turn_idx, "y": 200.0 + j, "z": 20.0},
                "message": "Moved successfully",
            },
            "nearby": {"targets": bb["targets"][:3], "obstacles": bb["obstacles"][:5], "drones": bb["drones"][:2]},
            "changes": {"new_targets": [], "new_obstacles": []},
            "blackboard": bb,
        }
        msgs.append(
            ToolMessage(
                content=json.dumps(payload),
                tool_call_id=f"tc-{turn_idx}-{j}",
                name="move_to_and_sense",
            )
        )
    return msgs


def _assert_valid_tool_pairing(messages: List[BaseMessage]) -> None:
    expected_ids: List[str] = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            assert expected_ids == [], f"Previous AIMessage had unanswered tool_call_ids: {expected_ids}"
            expected_ids = [tc["id"] for tc in (msg.tool_calls or [])]
        elif isinstance(msg, ToolMessage):
            assert msg.tool_call_id in expected_ids, f"Orphaned ToolMessage: {msg.tool_call_id}"
            expected_ids.remove(msg.tool_call_id)
        else:
            assert expected_ids == [], f"Non-tool message appeared before tool responses finished: {expected_ids}"
    assert expected_ids == [], f"Trailing unanswered tool_call_ids: {expected_ids}"


def test_intra_turn_blackboard_deduplication_keeps_only_last_snapshot():
    messages: List[BaseMessage] = [HumanMessage(content="Inspect targets with 4 drones.")]
    messages.extend(_make_turn(0, parallel_calls=4))

    compacted, info = compact_messages(
        messages,
        max_context_length=262144,
        overhead_tokens=5000,
    )

    _assert_valid_tool_pairing(compacted)
    assert info["compacted"] is True
    assert info["layer"] == "intra_turn_dedup"
    assert info["tool_messages_folded"] == 3
    assert info["tokens_saved"] > 2000

    tool_msgs = [m for m in compacted if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 4
    for earlier in tool_msgs[:-1]:
        data = json.loads(earlier.content)
        assert data["blackboard"]["compacted"] is True
        assert data["blackboard"]["counts"]["obstacles"] == 30
        assert data["move_result"]["status"] == "success"
    last_data = json.loads(tool_msgs[-1].content)
    assert "compacted" not in last_data["blackboard"]
    assert len(last_data["blackboard"]["obstacles"]) == 30


def test_soft_compaction_folds_old_observations_and_strips_old_reasoning():
    messages: List[BaseMessage] = [HumanMessage(content="Sweep the extreme map.")]
    for t in range(12):
        messages.extend(_make_turn(t, parallel_calls=2, include_reasoning=True))

    compacted, info = compact_messages(
        messages,
        max_context_length=60000,
        overhead_tokens=5000,
        soft_threshold_ratio=0.40,
        hard_threshold_ratio=0.95,
        keep_recent_turns=4,
    )

    _assert_valid_tool_pairing(compacted)
    assert info["compacted"] is True
    assert info["layer"] == "soft_fold"
    assert info["turns_dropped"] == 0
    assert info["after_tokens"] < info["before_tokens"] * 0.45

    _, groups = split_into_atomic_groups(compacted)
    assert len(groups) == 12
    # Old turn AI reasoning should be stripped; recent turn AI reasoning should remain intact
    assert "reasoning_content" not in groups[0][0].additional_kwargs
    assert "reasoning_content" in groups[-1][0].additional_kwargs
    # Latest tool message still has the full live blackboard
    latest_payload = json.loads(groups[-1][-1].content)
    assert len(latest_payload["blackboard"]["targets"]) == 15


def test_hard_pruning_drops_complete_turn_groups_and_injects_live_blackboard_recap():
    bb = PerceptionBlackboard(session_id="sess-extreme")
    bb.ingest_nearby(
        "d-1",
        {
            "targets": [{"id": "t-99", "name": "Hidden Target 99", "position": {"x": 512.0, "y": 384.0, "z": 0.0}}],
            "obstacles": [{"id": "o-1", "name": "Tower 1", "position": {"x": 200.0, "y": 200.0, "z": 0.0}}],
            "drones": [],
        },
        observation_step=1,
    )

    messages: List[BaseMessage] = [HumanMessage(content="Find Hidden Target 99 and photograph it.")]
    for t in range(18):
        messages.extend(_make_turn(t, parallel_calls=3, include_reasoning=True))

    compacted, info = compact_messages(
        messages,
        max_context_length=25000,
        overhead_tokens=4000,
        soft_threshold_ratio=0.35,
        hard_threshold_ratio=0.55,
        target_ratio=0.45,
        keep_recent_turns=4,
        min_recent_turns=3,
        blackboard_snapshot=bb.summary(),
    )

    _assert_valid_tool_pairing(compacted)
    assert info["layer"] == "hard_prune"
    assert info["turns_dropped"] > 0
    # Original mission command stays pinned first
    assert compacted[0].content == "Find Hidden Target 99 and photograph it."
    # Recap message injected right after mission command includes live blackboard target
    assert isinstance(compacted[1], HumanMessage)
    assert "[Context Compaction Summary]" in compacted[1].content
    assert "Hidden Target 99" in compacted[1].content
    assert "512.0" in compacted[1].content


def test_middleware_emergency_retry_recovers_from_context_overflow_400():
    bb = PerceptionBlackboard(session_id="sess-retry")
    bb.ingest_nearby(
        "d-1",
        {"targets": [{"id": "t-1", "name": "Target Alpha", "position": {"x": 100.0, "y": 150.0, "z": 0.0}}], "obstacles": [], "drones": []},
        observation_step=1,
    )

    middleware = UAVContextCompactionMiddleware(
        max_context_length=262144,
        blackboard_provider=bb.summary and (lambda: bb),
    )

    messages: List[BaseMessage] = [HumanMessage(content="Complete the marathon mission.")]
    for t in range(10):
        messages.extend(_make_turn(t, parallel_calls=2, include_reasoning=True))

    seen_calls: List[List[BaseMessage]] = []

    def fake_handler(req: ModelRequest) -> AIMessage:
        seen_calls.append(list(req.messages))
        if len(seen_calls) == 1:
            raise RuntimeError("Error code: 400 - request exceeds the context window: prompt (270000 tokens)")
        return AIMessage(content="Recovered cleanly [TASK DONE]")

    request = ModelRequest(model=None, messages=messages, system_message=SystemMessage(content="System"), tools=[])  # type: ignore[arg-type]
    response = middleware.wrap_model_call(request, fake_handler)

    assert response.content == "Recovered cleanly [TASK DONE]"
    assert len(seen_calls) == 2
    _assert_valid_tool_pairing(seen_calls[1])
    assert estimate_messages_tokens(seen_calls[1], overhead_tokens=1000) < estimate_messages_tokens(seen_calls[0], overhead_tokens=1000)
    assert any("Target Alpha" in str(m.content) for m in seen_calls[1])
    stats = middleware.get_stats()
    assert stats["emergency_retries"] == 1
    assert stats["turns_dropped"] > 0


def test_middleware_re_raises_non_overflow_errors():
    middleware = UAVContextCompactionMiddleware(max_context_length=262144)
    request = ModelRequest(model=None, messages=[HumanMessage(content="hi")], tools=[])  # type: ignore[arg-type]

    def fail_auth(_req: ModelRequest):
        raise RuntimeError("Error code: 401 - invalid api key")

    assert is_context_overflow_error(RuntimeError("Error code: 401 - invalid api key")) is False
    try:
        middleware.wrap_model_call(request, fail_auth)
        assert False, "Expected non-overflow error to propagate"
    except RuntimeError as exc:
        assert "401" in str(exc)


class _SequencedFakeChatModel(BaseChatModel):
    responses: List[AIMessage]
    seen_prompts: List[List[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "sequenced-fake-chat"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_SequencedFakeChatModel":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_prompts.append(list(messages))
        idx = len(self.seen_prompts) - 1
        msg = self.responses[min(idx, len(self.responses) - 1)]
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_end_to_end_create_agent_with_compaction_middleware_preserves_graph_history():
    bb = PerceptionBlackboard(session_id="sess-e2e")
    large_payload = json.dumps({"status": "ok", "blackboard": _large_blackboard(25, 10)})

    @tool
    def mock_move_and_sense(drone_id: str) -> str:
        """Mock UAV move and sense returning a large blackboard snapshot."""
        return large_payload

    fake_llm = _SequencedFakeChatModel(
        responses=[
            AIMessage(
                content="Moving 3 drones in parallel.",
                tool_calls=[
                    {"id": "c1", "name": "mock_move_and_sense", "args": {"drone_id": "d-1"}},
                    {"id": "c2", "name": "mock_move_and_sense", "args": {"drone_id": "d-2"}},
                    {"id": "c3", "name": "mock_move_and_sense", "args": {"drone_id": "d-3"}},
                ],
            ),
            AIMessage(content="All drones moved [TASK DONE]"),
        ],
        seen_prompts=[],
    )
    middleware = UAVContextCompactionMiddleware(
        max_context_length=262144,
        blackboard_provider=lambda: bb,
    )
    agent = create_agent(
        model=fake_llm,
        tools=[mock_move_and_sense],
        system_prompt="You are a UAV planner.",
        middleware=[middleware],
    )

    result = agent.invoke({"messages": [{"role": "user", "content": "Move 3 drones."}]})

    # Second LLM call should see intra-turn deduplicated blackboards (2 folded, 1 full)
    assert len(fake_llm.seen_prompts) == 2
    second_prompt_tools = [m for m in fake_llm.seen_prompts[1] if isinstance(m, ToolMessage)]
    assert len(second_prompt_tools) == 3
    assert json.loads(second_prompt_tools[0].content)["blackboard"]["compacted"] is True
    assert json.loads(second_prompt_tools[1].content)["blackboard"]["compacted"] is True
    assert "compacted" not in json.loads(second_prompt_tools[2].content)["blackboard"]

    # Meanwhile, graph output messages still retain all 3 original tool calls cleanly
    graph_tools = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len(graph_tools) == 3
    assert middleware.get_stats()["tool_messages_folded"] == 2

"""Blackboard-aware context compaction middleware for MultiUAV-Plat UAV agents.

Prevents HTTP 400 context-window overflows on long-horizon multi-UAV missions by:
1. Deduplicating redundant `blackboard` JSON snapshots across parallel tool calls within the same turn
   (immutable once emitted, preserving KV-cache prefix reuse).
2. Folding stale bulky tool observations (`blackboard`, `nearby`, `waypoints`, `obstacles`, `targets`,
   `drones`) and old `reasoning_content` outside the recent turn window once prompt tokens cross a
   soft budget threshold (using a monotonic turn watermark to preserve KV-cache stability).
3. Atomically pruning oldest complete `(AIMessage, ToolMessage...)` turn groups and injecting a
   compact live `PerceptionBlackboard` mission recap if tokens still cross the hard threshold.
4. Catching unexpected provider context-window 400 errors and automatically retrying once with
   emergency compaction.
"""
from __future__ import annotations

from collections import Counter
import copy
import json
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from logging_config import get_logger

logger = get_logger("context_compaction")

DEFAULT_CONTEXT_LENGTH = 128000
DEFAULT_OVERHEAD_TOKENS = 10000
# Conservative chars-per-token divisor calibrated for JSON-heavy UAV tool observations.
CHARS_PER_TOKEN = 2.5

BULKY_JSON_KEYS = (
    "blackboard",
    "nearby",
    "obstacles",
    "targets",
    "drones",
    "waypoints",
    "path",
    "preview_waypoints",
    "segment_waypoints",
)

CONTEXT_OVERFLOW_PATTERNS = (
    "exceeds the context window",
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
    "context window",
    "too many tokens",
)


def is_context_overflow_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(pattern in text for pattern in CONTEXT_OVERFLOW_PATTERNS)


def _message_text_chars(content: Any) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, str):
                total += len(part)
            elif isinstance(part, dict):
                if part.get("type") == "image_url":
                    # Conservative token equivalent for an embedded image block (~1000 tokens)
                    total += int(1000 * CHARS_PER_TOKEN)
                else:
                    total += len(json.dumps(part, ensure_ascii=False, default=str))
            else:
                total += len(str(part))
        return total
    return len(str(content))


def estimate_message_tokens(message: BaseMessage) -> int:
    chars = _message_text_chars(getattr(message, "content", ""))
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls:
        chars += len(json.dumps(tool_calls, ensure_ascii=False, default=str))
    additional_kwargs = getattr(message, "additional_kwargs", None)
    if isinstance(additional_kwargs, dict):
        for key in ("reasoning_content", "reasoning"):
            val = additional_kwargs.get(key)
            if isinstance(val, str):
                chars += len(val)
        if not tool_calls and additional_kwargs.get("tool_calls"):
            chars += len(json.dumps(additional_kwargs["tool_calls"], ensure_ascii=False, default=str))
    # Add small per-message framing overhead
    return int(chars / CHARS_PER_TOKEN) + 12


def estimate_overhead_tokens(
    system_message: Optional[Any] = None,
    tools: Optional[Sequence[Any]] = None,
) -> int:
    chars = 0
    if system_message is not None:
        if isinstance(system_message, BaseMessage):
            chars += _message_text_chars(system_message.content)
        else:
            chars += len(str(system_message))
    if tools:
        for tool in tools:
            if isinstance(tool, dict):
                chars += len(json.dumps(tool, ensure_ascii=False, default=str))
            else:
                chars += len(str(getattr(tool, "name", "")))
                chars += len(str(getattr(tool, "description", "")))
                args_schema = getattr(tool, "args_schema", None)
                if args_schema is not None:
                    chars += 300
    if chars == 0:
        return DEFAULT_OVERHEAD_TOKENS
    return max(1000, int(chars / CHARS_PER_TOKEN) + 500)


def estimate_messages_tokens(
    messages: Sequence[BaseMessage],
    overhead_tokens: int = DEFAULT_OVERHEAD_TOKENS,
) -> int:
    return overhead_tokens + sum(estimate_message_tokens(msg) for msg in messages)


def _last_reported_input_tokens(messages: Sequence[BaseMessage]) -> Tuple[int, int]:
    """Return (last_ai_index, input_tokens) from provider usage_metadata if present."""
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, AIMessage):
            usage = getattr(msg, "usage_metadata", None)
            if isinstance(usage, dict):
                inp = usage.get("input_tokens")
                if isinstance(inp, int) and inp > 0:
                    return idx, inp
    return -1, 0


def _blackboard_counts(bb_obj: Any) -> Dict[str, int]:
    if not isinstance(bb_obj, dict):
        return {}
    counts: Dict[str, int] = {}
    for key in ("targets", "obstacles", "drones"):
        val = bb_obj.get(key)
        if isinstance(val, (list, dict)):
            counts[key] = len(val)
    return counts


def _clone_tool_message(msg: ToolMessage, new_content: str) -> ToolMessage:
    return ToolMessage(
        content=new_content,
        tool_call_id=msg.tool_call_id,
        name=getattr(msg, "name", None),
        id=getattr(msg, "id", None),
        status=getattr(msg, "status", "success"),
        additional_kwargs=dict(getattr(msg, "additional_kwargs", None) or {}),
    )


def _deduplicate_blackboard_in_tool_message(msg: ToolMessage, note: str) -> Tuple[ToolMessage, bool]:
    if not isinstance(msg.content, str) or '"blackboard"' not in msg.content:
        return msg, False
    try:
        data = json.loads(msg.content)
    except Exception:
        return msg, False
    if not isinstance(data, dict) or "blackboard" not in data:
        return msg, False
    bb = data.get("blackboard")
    if isinstance(bb, dict) and bb.get("compacted"):
        return msg, False
    new_data = dict(data)
    new_data["blackboard"] = {
        "compacted": True,
        "counts": _blackboard_counts(bb),
        "note": note,
    }
    new_text = json.dumps(new_data, ensure_ascii=False, separators=(",", ":"))
    if len(new_text) >= len(msg.content):
        return msg, False
    return _clone_tool_message(msg, new_text), True


def _fold_old_tool_message(msg: ToolMessage, max_chars: int = 500) -> Tuple[ToolMessage, bool]:
    if not isinstance(msg.content, str):
        return msg, False
    raw = msg.content
    if len(raw) <= max_chars and '"blackboard"' not in raw and '"nearby"' not in raw:
        return msg, False

    try:
        data = json.loads(raw)
    except Exception:
        if len(raw) <= max_chars:
            return msg, False
        head = raw[: max(120, max_chars - 60)]
        compacted = f"{head}\n...[compacted {len(raw) - len(head)} chars from earlier tool output]"
        return _clone_tool_message(msg, compacted), True

    if isinstance(data, dict):
        compact: Dict[str, Any] = {"compacted": True}
        for key, val in data.items():
            if key == "blackboard":
                compact["blackboard"] = {"compacted": True, "counts": _blackboard_counts(val)}
            elif key in BULKY_JSON_KEYS:
                if isinstance(val, list):
                    compact[f"{key}_count"] = len(val)
                elif isinstance(val, dict):
                    sub_counts = {
                        k: len(v) for k, v in val.items() if isinstance(v, (list, dict))
                    }
                    compact[f"{key}_summary"] = sub_counts or f"{len(val)} fields"
                else:
                    compact[key] = val
            elif isinstance(val, str) and len(val) > 220:
                compact[key] = val[:200] + "..."
            elif isinstance(val, list) and len(val) > 8:
                compact[f"{key}_count"] = len(val)
            elif isinstance(val, dict) and len(json.dumps(val, ensure_ascii=False, default=str)) > 260:
                # Keep essential scalar subfields (e.g., move_result status/position/message)
                sub_compact: Dict[str, Any] = {}
                for sk in (
                    "status",
                    "success",
                    "drone_id",
                    "name",
                    "message",
                    "error",
                    "position",
                    "final_position",
                    "battery_level",
                    "plan_id",
                    "coverage_plan_id",
                    "waypoint_count",
                    "reached",
                    "blocked",
                    "new_targets",
                    "new_obstacles",
                ):
                    if sk in val:
                        sv = val[sk]
                        if isinstance(sv, str) and len(sv) > 140:
                            sub_compact[sk] = sv[:130] + "..."
                        else:
                            sub_compact[sk] = sv
                compact[key] = sub_compact if sub_compact else f"<dict:{len(val)} keys>"
            else:
                compact[key] = val

        new_text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
        if len(new_text) > max_chars:
            new_text = new_text[: max(160, max_chars - 45)] + "...\"}"
        if len(new_text) < len(raw):
            return _clone_tool_message(msg, new_text), True
        return msg, False

    if isinstance(data, list) and len(raw) > max_chars:
        compact_list = {
            "compacted": True,
            "tool": getattr(msg, "name", None),
            "item_count": len(data),
            "note": "Earlier list observation compacted; re-query tool if current full list is needed.",
        }
        new_text = json.dumps(compact_list, ensure_ascii=False, separators=(",", ":"))
        if len(new_text) < len(raw):
            return _clone_tool_message(msg, new_text), True

    return msg, False


def _strip_stale_ai_reasoning(msg: AIMessage, max_text_chars: int = 400) -> Tuple[AIMessage, bool]:
    changed = False
    additional_kwargs = dict(getattr(msg, "additional_kwargs", None) or {})
    for key in ("reasoning_content", "reasoning"):
        if key in additional_kwargs and additional_kwargs[key]:
            additional_kwargs.pop(key, None)
            changed = True

    content = msg.content
    if isinstance(content, str) and len(content) > max_text_chars and getattr(msg, "tool_calls", None):
        content = content[: max_text_chars - 30] + "...[earlier reasoning compacted]"
        changed = True

    if not changed:
        return msg, False

    cloned = AIMessage(
        content=content,
        tool_calls=copy.deepcopy(getattr(msg, "tool_calls", [])),
        additional_kwargs=additional_kwargs,
        response_metadata=dict(getattr(msg, "response_metadata", None) or {}),
        id=getattr(msg, "id", None),
        name=getattr(msg, "name", None),
        usage_metadata=getattr(msg, "usage_metadata", None),
    )
    return cloned, True


def split_into_atomic_groups(
    messages: Sequence[BaseMessage],
) -> Tuple[List[BaseMessage], List[List[BaseMessage]]]:
    """Split messages into (pinned_prefix, atomic_turn_groups).

    Pinned prefix preserves leading SystemMessage(s) and the initial mission HumanMessage.
    Every AIMessage + its immediately following ToolMessage(s) stay together in one atomic group
    so tool_call_id pairing is never broken.
    """
    prefix: List[BaseMessage] = []
    idx = 0
    n = len(messages)
    while idx < n and isinstance(messages[idx], SystemMessage):
        prefix.append(messages[idx])
        idx += 1
    if idx < n and isinstance(messages[idx], HumanMessage):
        prefix.append(messages[idx])
        idx += 1

    groups: List[List[BaseMessage]] = []
    while idx < n:
        msg = messages[idx]
        if isinstance(msg, AIMessage):
            group = [msg]
            idx += 1
            while idx < n and isinstance(messages[idx], ToolMessage):
                group.append(messages[idx])
                idx += 1
            groups.append(group)
        else:
            groups.append([msg])
            idx += 1

    return prefix, groups


def _dedup_intra_turn_blackboards(group: List[BaseMessage]) -> Tuple[List[BaseMessage], int]:
    """Within one parallel assistant turn, keep full `blackboard` only in the LAST ToolMessage that has it."""
    bb_indices = [
        i
        for i, m in enumerate(group)
        if isinstance(m, ToolMessage) and isinstance(m.content, str) and '"blackboard"' in m.content
    ]
    if len(bb_indices) <= 1:
        return list(group), 0

    new_group = list(group)
    folded = 0
    for i in bb_indices[:-1]:
        tool_msg = new_group[i]
        assert isinstance(tool_msg, ToolMessage)
        new_msg, did_fold = _deduplicate_blackboard_in_tool_message(
            tool_msg,
            note="Superseded by later tool result in the same turn.",
        )
        if did_fold:
            new_group[i] = new_msg
            folded += 1
    return new_group, folded


def _build_pruned_recap_message(
    dropped_groups: Sequence[Sequence[BaseMessage]],
    blackboard_snapshot: Optional[Dict[str, Any]] = None,
    max_blackboard_chars: int = 14000,
) -> HumanMessage:
    tool_counts: Counter[str] = Counter()
    for grp in dropped_groups:
        for m in grp:
            if isinstance(m, ToolMessage):
                tool_counts[str(getattr(m, "name", None) or "tool")] += 1
            elif isinstance(m, AIMessage):
                for tc in getattr(m, "tool_calls", None) or []:
                    name = tc.get("name") if isinstance(tc, dict) else None
                    if name and not any(isinstance(x, ToolMessage) for x in grp):
                        tool_counts[str(name)] += 1

    top_tools = ", ".join(f"{name}x{cnt}" for name, cnt in tool_counts.most_common(12)) or "none"
    parts = [
        f"[Context Compaction Summary] Pruned {len(dropped_groups)} earlier turn group(s) to stay within the context window.",
        f"Earlier executed tools: {top_tools}.",
        "Do not repeat already-completed flights/actions unless current state verification shows they are still needed.",
    ]

    if isinstance(blackboard_snapshot, dict):
        counts = _blackboard_counts(blackboard_snapshot)
        bb_json = json.dumps(blackboard_snapshot, ensure_ascii=False, separators=(",", ":"))
        if len(bb_json) > max_blackboard_chars:
            # Trim obstacles first (usually the largest array), keeping targets and drones intact
            trimmed = {
                "targets": blackboard_snapshot.get("targets", []),
                "drones": blackboard_snapshot.get("drones", []),
                "obstacles_count": len(blackboard_snapshot.get("obstacles", [])),
                "note": "Obstacles list truncated in compaction recap; sense locally or navigate_to_and_sense uses full live blackboard automatically.",
            }
            bb_json = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))
            if len(bb_json) > max_blackboard_chars:
                bb_json = bb_json[:max_blackboard_chars] + "...(truncated)"
        parts.append(f"Current live perception blackboard (counts={counts}):\n{bb_json}")

    return HumanMessage(content="\n".join(parts))


def compact_messages(
    messages: Sequence[BaseMessage],
    *,
    max_context_length: int,
    overhead_tokens: int = DEFAULT_OVERHEAD_TOKENS,
    soft_threshold_ratio: float = 0.45,
    hard_threshold_ratio: float = 0.72,
    target_ratio: float = 0.55,
    keep_recent_turns: int = 6,
    min_recent_turns: int = 3,
    soft_watermark_group: int = 0,
    blackboard_snapshot: Optional[Dict[str, Any]] = None,
    emergency: bool = False,
) -> Tuple[List[BaseMessage], Dict[str, Any]]:
    """Compact conversation messages safely for an LLM call.

    Returns (compacted_messages, info_dict) where info_dict reports:
      compacted, layer, before_tokens, after_tokens, tokens_saved,
      tool_messages_folded, turns_dropped, new_soft_watermark_group.
    """
    prefix, raw_groups = split_into_atomic_groups(messages)
    before_tokens = estimate_messages_tokens(messages, overhead_tokens=overhead_tokens)

    # Calibrate upward if provider usage_metadata already reported a larger prompt on the latest turn
    last_ai_idx, last_real_input = _last_reported_input_tokens(messages)
    calibrated_before = before_tokens
    if last_ai_idx >= 0 and last_real_input > 0:
        tail_delta = sum(estimate_message_tokens(m) for m in messages[last_ai_idx:])
        calibrated_before = max(before_tokens, last_real_input + tail_delta)

    # Layer 0: Always deduplicate duplicate blackboards within each parallel turn (KV-cache friendly)
    groups: List[List[BaseMessage]] = []
    tool_folded = 0
    for grp in raw_groups:
        dedup_grp, cnt = _dedup_intra_turn_blackboards(grp)
        groups.append(dedup_grp)
        tool_folded += cnt

    soft_limit = int(max_context_length * soft_threshold_ratio)
    hard_limit = int(max_context_length * hard_threshold_ratio)
    target_limit = int(max_context_length * target_ratio)

    # Keep previously watermarked groups folded deterministically so prefix stays KV-cache stable
    active_watermark = min(soft_watermark_group, max(0, len(groups) - keep_recent_turns))

    def _flatten(p: List[BaseMessage], grps: Sequence[Sequence[BaseMessage]]) -> List[BaseMessage]:
        out = list(p)
        for g in grps:
            out.extend(g)
        return out

    current_msgs = _flatten(prefix, groups)
    current_tokens = estimate_messages_tokens(current_msgs, overhead_tokens=overhead_tokens)
    # Apply the same calibration ratio if server reported higher token count than chars/2.5
    calibration_scale = calibrated_before / max(1, before_tokens)
    est_calibrated = int(current_tokens * calibration_scale)

    layer = "intra_turn_dedup" if tool_folded > 0 else "none"

    # Layer 1: Soft observation folding on older turns if watermark is active OR budget exceeded
    should_soft_fold = emergency or active_watermark > 0 or est_calibrated > soft_limit
    if should_soft_fold and len(groups) > (min_recent_turns if emergency else keep_recent_turns):
        recent_keep = min_recent_turns if emergency else keep_recent_turns
        if emergency or est_calibrated > soft_limit:
            active_watermark = max(active_watermark, max(0, len(groups) - recent_keep))
        fold_max_chars = 260 if emergency else 500
        for g_idx in range(active_watermark):
            new_grp: List[BaseMessage] = []
            for m in groups[g_idx]:
                if isinstance(m, ToolMessage):
                    folded_msg, did = _fold_old_tool_message(m, max_chars=fold_max_chars)
                    new_grp.append(folded_msg)
                    if did:
                        tool_folded += 1
                elif isinstance(m, AIMessage):
                    stripped_msg, _ = _strip_stale_ai_reasoning(m, max_text_chars=240 if emergency else 400)
                    new_grp.append(stripped_msg)
                else:
                    new_grp.append(m)
            groups[g_idx] = new_grp

        # Also deduplicate stale cross-turn blackboard copies in recent turns, keeping ONLY the very latest one
        all_bb_positions: List[Tuple[int, int]] = []
        for g_idx, grp in enumerate(groups):
            for m_idx, m in enumerate(grp):
                if isinstance(m, ToolMessage) and isinstance(m.content, str) and '"blackboard"' in m.content:
                    try:
                        parsed = json.loads(m.content)
                        if isinstance(parsed, dict) and isinstance(parsed.get("blackboard"), dict) and not parsed["blackboard"].get("compacted"):
                            all_bb_positions.append((g_idx, m_idx))
                    except Exception:
                        pass
        for g_idx, m_idx in all_bb_positions[:-1]:
            tm = groups[g_idx][m_idx]
            assert isinstance(tm, ToolMessage)
            deduped, did = _deduplicate_blackboard_in_tool_message(
                tm,
                note="Superseded by latest blackboard snapshot in recent turn.",
            )
            if did:
                groups[g_idx][m_idx] = deduped
                tool_folded += 1

        current_msgs = _flatten(prefix, groups)
        current_tokens = estimate_messages_tokens(current_msgs, overhead_tokens=overhead_tokens)
        est_calibrated = int(current_tokens * calibration_scale)
        if tool_folded > 0:
            layer = "soft_fold"

    # Layer 2: Hard atomic turn-group pruning + live blackboard recap
    turns_dropped = 0
    if emergency or est_calibrated > hard_limit:
        effective_min_recent = 2 if emergency else min_recent_turns
        effective_target = int(max_context_length * (0.40 if emergency else target_ratio))
        max_bb_chars = 8000 if emergency else 14000
        dropped: List[List[BaseMessage]] = []

        while len(groups) > effective_min_recent:
            recap = _build_pruned_recap_message(
                dropped,
                blackboard_snapshot=blackboard_snapshot,
                max_blackboard_chars=max_bb_chars,
            ) if dropped else None
            candidate_msgs = list(prefix) + ([recap] if recap is not None else []) + _flatten([], groups)
            cand_tokens = int(estimate_messages_tokens(candidate_msgs, overhead_tokens=overhead_tokens) * calibration_scale)
            if not emergency and cand_tokens <= effective_target:
                break
            if emergency and dropped and cand_tokens <= effective_target:
                break
            dropped.append(groups.pop(0))

        # In emergency mode, also fold tool messages inside remaining turns except the very last turn
        if emergency and len(groups) > 1:
            for g_idx in range(len(groups) - 1):
                new_grp = []
                for m in groups[g_idx]:
                    if isinstance(m, ToolMessage):
                        fm, did = _fold_old_tool_message(m, max_chars=220)
                        new_grp.append(fm)
                        if did:
                            tool_folded += 1
                    elif isinstance(m, AIMessage):
                        sm, _ = _strip_stale_ai_reasoning(m, max_text_chars=180)
                        new_grp.append(sm)
                    else:
                        new_grp.append(m)
                groups[g_idx] = new_grp

        if dropped:
            turns_dropped = len(dropped)
            recap_msg = _build_pruned_recap_message(
                dropped,
                blackboard_snapshot=blackboard_snapshot,
                max_blackboard_chars=max_bb_chars,
            )
            current_msgs = list(prefix) + [recap_msg] + _flatten([], groups)
            active_watermark = 0
            layer = "emergency_prune" if emergency else "hard_prune"
        else:
            current_msgs = _flatten(prefix, groups)
            if emergency:
                layer = "emergency_fold"

        current_tokens = estimate_messages_tokens(current_msgs, overhead_tokens=overhead_tokens)

    after_tokens = current_tokens
    tokens_saved = max(0, before_tokens - after_tokens)
    compacted = (tokens_saved > 0) or (turns_dropped > 0) or (tool_folded > 0)
    return current_msgs, {
        "compacted": compacted,
        "layer": layer,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "calibrated_before_tokens": calibrated_before,
        "tokens_saved": tokens_saved,
        "tool_messages_folded": tool_folded,
        "turns_dropped": turns_dropped,
        "new_soft_watermark_group": active_watermark,
    }


class UAVContextCompactionMiddleware(AgentMiddleware):
    """LangChain AgentMiddleware that compacts UAV conversation context before model calls."""

    def __init__(
        self,
        *,
        max_context_length: Optional[int] = None,
        blackboard_provider: Optional[Callable[[], Any]] = None,
        soft_threshold_ratio: float = 0.45,
        hard_threshold_ratio: float = 0.72,
        target_ratio: float = 0.55,
        keep_recent_turns: int = 6,
        min_recent_turns: int = 3,
    ) -> None:
        super().__init__()
        self.max_context_length = int(max_context_length or DEFAULT_CONTEXT_LENGTH)
        self.blackboard_provider = blackboard_provider
        self.soft_threshold_ratio = soft_threshold_ratio
        self.hard_threshold_ratio = hard_threshold_ratio
        self.target_ratio = target_ratio
        self.keep_recent_turns = keep_recent_turns
        self.min_recent_turns = min_recent_turns
        self._soft_watermark_group = 0
        self.stats: Dict[str, Any] = {
            "compaction_events": 0,
            "hard_prune_events": 0,
            "emergency_retries": 0,
            "tool_messages_folded": 0,
            "turns_dropped": 0,
            "estimated_tokens_saved": 0,
        }

    def _current_blackboard_snapshot(self) -> Optional[Dict[str, Any]]:
        if not callable(self.blackboard_provider):
            return None
        try:
            bb = self.blackboard_provider()
            if bb is not None and hasattr(bb, "summary"):
                return bb.summary()
        except Exception:
            return None
        return None

    def get_stats(self) -> Dict[str, Any]:
        return dict(self.stats)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        overhead = estimate_overhead_tokens(request.system_message, request.tools)
        bb_snapshot = self._current_blackboard_snapshot()

        compacted_msgs, info = compact_messages(
            request.messages,
            max_context_length=self.max_context_length,
            overhead_tokens=overhead,
            soft_threshold_ratio=self.soft_threshold_ratio,
            hard_threshold_ratio=self.hard_threshold_ratio,
            target_ratio=self.target_ratio,
            keep_recent_turns=self.keep_recent_turns,
            min_recent_turns=self.min_recent_turns,
            soft_watermark_group=self._soft_watermark_group,
            blackboard_snapshot=bb_snapshot,
            emergency=False,
        )
        self._soft_watermark_group = info["new_soft_watermark_group"]

        if info["compacted"]:
            self.stats["compaction_events"] += 1
            if info["layer"] == "hard_prune":
                self.stats["hard_prune_events"] += 1
            self.stats["tool_messages_folded"] += info["tool_messages_folded"]
            self.stats["turns_dropped"] += info["turns_dropped"]
            self.stats["estimated_tokens_saved"] += info["tokens_saved"]
            logger.info(
                "Context compacted layer=%s before_est=%d after_est=%d saved=%d folded_tools=%d dropped_turns=%d max_ctx=%d",
                info["layer"],
                info["before_tokens"],
                info["after_tokens"],
                info["tokens_saved"],
                info["tool_messages_folded"],
                info["turns_dropped"],
                self.max_context_length,
            )

        active_request = request.override(messages=compacted_msgs) if info["compacted"] else request
        try:
            return handler(active_request)
        except Exception as exc:
            if not is_context_overflow_error(exc):
                raise
            logger.warning(
                "Provider reported context overflow (%s); retrying once with emergency compaction.",
                str(exc)[:200],
            )
            emergency_msgs, em_info = compact_messages(
                request.messages,
                max_context_length=self.max_context_length,
                overhead_tokens=overhead,
                soft_threshold_ratio=self.soft_threshold_ratio,
                hard_threshold_ratio=self.hard_threshold_ratio,
                target_ratio=0.40,
                keep_recent_turns=2,
                min_recent_turns=2,
                soft_watermark_group=0,
                blackboard_snapshot=self._current_blackboard_snapshot(),
                emergency=True,
            )
            self._soft_watermark_group = 0
            self.stats["emergency_retries"] += 1
            self.stats["compaction_events"] += 1
            self.stats["tool_messages_folded"] += em_info["tool_messages_folded"]
            self.stats["turns_dropped"] += em_info["turns_dropped"]
            self.stats["estimated_tokens_saved"] += em_info["tokens_saved"]
            return handler(request.override(messages=emergency_msgs))

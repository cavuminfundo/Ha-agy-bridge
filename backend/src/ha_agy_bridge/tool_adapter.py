from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

# ponytail: prompt-delimited <tool_call> tags keep 100% warm-pool hit rate without CLI --json-schema mismatch; upgrade-trigger: native agy OpenAI tool_calls flag

_OPEN_TAG = "<tool_call>"
_CLOSE_TAG = "</tool_call>"
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class ParsedToolCall(BaseModel):
    id: str
    index: int
    name: str
    arguments_json: str


def _extract_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content)


def _format_tool_call_entry(call: dict[str, Any]) -> str:
    func = call.get("function")
    if isinstance(func, dict):
        name = func.get("name", "")
        raw_args = func.get("arguments", {})
    else:
        name = call.get("name", "")
        raw_args = call.get("arguments", {})
    if isinstance(raw_args, str):
        try:
            parsed_args: Any = json.loads(raw_args)
        except json.JSONDecodeError:
            parsed_args = raw_args
    else:
        parsed_args = raw_args
    payload: dict[str, Any] = {"name": name, "arguments": parsed_args}
    if call.get("id"):
        payload["id"] = call["id"]
    return f"{_OPEN_TAG}{json.dumps(payload, ensure_ascii=False)}{_CLOSE_TAG}"


def _format_message(message: dict[str, Any]) -> str:
    role = str(message.get("role", "user"))
    text = _extract_text(message.get("content"))
    if role == "assistant":
        lines = [f"assistant: {text}"] if text else ["assistant:"]
        for call in message.get("tool_calls") or []:
            if isinstance(call, dict):
                lines.append(_format_tool_call_entry(call))
        return "\n".join(lines)
    if role == "tool":
        call_id = message.get("tool_call_id", "")
        name = message.get("name", "")
        meta = ", ".join(part for part in (f"tool_call_id={call_id}" if call_id else "", f"name={name}" if name else "") if part)
        prefix = f"tool ({meta})" if meta else "tool"
        return f"{prefix}: {text}"
    return f"{role}: {text}"


def format_messages_to_prompt(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> str:
    system_parts: list[str] = []
    non_system: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "system":
            text = _extract_text(msg.get("content"))
            if text:
                system_parts.append(text)
        else:
            non_system.append(msg)

    sections: list[str] = []
    if system_parts:
        sections.append("<system>\n" + "\n\n".join(system_parts) + "\n</system>")

    if tools:
        serialized_tools = json.dumps(tools, ensure_ascii=False)
        sections.append(
            "<tools>\n"
            f"{serialized_tools}\n"
            "When invoking a tool, emit one or more blocks using exactly:\n"
            '<tool_call>{"name": "<tool_name>", "arguments": {<json_arguments>}}</tool_call>\n'
            "Use only declared tool names and valid JSON arguments.\n"
            "</tools>"
        )

    history = non_system[:-1] if non_system else []
    current = non_system[-1] if non_system else None
    if history:
        rendered_history = "\n".join(_format_message(m) for m in history)
        sections.append(f"<conversation_history>\n{rendered_history}\n</conversation_history>")
    if current is not None:
        sections.append(f"<current_turn>\n{_format_message(current)}\n</current_turn>")

    return "\n\n".join(sections)


def _longest_open_tag_prefix(text: str) -> int:
    max_len = min(len(text), len(_OPEN_TAG) - 1)
    for length in range(max_len, 0, -1):
        if text.endswith(_OPEN_TAG[:length]):
            return length
    return 0


class ToolStreamParser:
    def __init__(self, declared_tool_names: set[str]) -> None:
        self._declared_tool_names = set(declared_tool_names)
        self._buf: str = ""
        self._in_tag: bool = False
        self._tool_calls: list[ParsedToolCall] = []

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        output: list[str] = []

        while self._buf:
            if not self._in_tag:
                open_idx = self._buf.find(_OPEN_TAG)
                if open_idx != -1:
                    if open_idx > 0:
                        output.append(self._buf[:open_idx])
                    self._buf = self._buf[open_idx + len(_OPEN_TAG):]
                    self._in_tag = True
                    continue
                keep = _longest_open_tag_prefix(self._buf)
                safe_len = len(self._buf) - keep
                if safe_len > 0:
                    output.append(self._buf[:safe_len])
                    self._buf = self._buf[safe_len:]
                break

            close_idx = self._buf.find(_CLOSE_TAG)
            if close_idx == -1:
                break
            raw_block = self._buf[:close_idx]
            self._buf = self._buf[close_idx + len(_CLOSE_TAG):]
            self._in_tag = False
            parsed = self._parse_tool_block(raw_block)
            if parsed is not None:
                self._tool_calls.append(parsed)

        return output

    def finalize(self) -> tuple[list[str], list[ParsedToolCall]]:
        trailing: list[str] = []
        # Hold back unclosed <tool_call> buffers so raw JSON never leaks to the caller.
        if not self._in_tag and self._buf:
            trailing.append(self._buf)
        self._buf = ""
        self._in_tag = False
        return trailing, list(self._tool_calls)

    def _parse_tool_block(self, raw_block: str) -> ParsedToolCall | None:
        candidate = raw_block.strip()
        fence_match = _CODE_FENCE_RE.match(candidate)
        if fence_match:
            candidate = fence_match.group(1).strip()
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        name = payload.get("name")
        if not isinstance(name, str) or name not in self._declared_tool_names:
            return None
        raw_args = payload.get("arguments")
        if raw_args is None:
            raw_args = {}
        elif isinstance(raw_args, str):
            raw_args = raw_args.strip()
            if not raw_args:
                raw_args = {}
            else:
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    return None
        if not isinstance(raw_args, dict):
            return None
        try:
            arguments_json = json.dumps(raw_args, ensure_ascii=False)
        except (TypeError, ValueError):
            return None
        return ParsedToolCall(
            id=f"call_{uuid4().hex[:12]}",
            index=len(self._tool_calls),
            name=name,
            arguments_json=arguments_json,
        )

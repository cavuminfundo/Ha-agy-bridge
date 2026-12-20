from __future__ import annotations

import json

from ha_agy_bridge.tool_adapter import ToolStreamParser, format_messages_to_prompt


def test_multiturn_round_trip_formatting() -> None:
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Turn on kitchen light"},
        {
            "role": "assistant",
            "content": "Checking.",
            "tool_calls": [
                {
                    "id": "call_abc",
                    "type": "function",
                    "function": {"name": "turn_on", "arguments": '{"entity": "light.kitchen"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_abc", "name": "turn_on", "content": '{"ok": true}'},
        {"role": "user", "content": "Confirm status"},
    ]
    tools = [{"type": "function", "function": {"name": "turn_on", "parameters": {"type": "object"}}}]
    prompt = format_messages_to_prompt(messages, tools)

    assert "<system>\nBe concise.\n</system>" in prompt
    assert "<tools>" in prompt
    assert "turn_on" in prompt
    assert "<conversation_history>" in prompt
    assert "tool_call_id=call_abc" in prompt
    assert '<tool_call>{"name": "turn_on", "arguments": {"entity": "light.kitchen"}, "id": "call_abc"}</tool_call>' in prompt
    assert "<current_turn>\nuser: Confirm status\n</current_turn>" in prompt


def test_single_tool_call_char_by_char_no_json_leak() -> None:
    parser = ToolStreamParser({"get_state"})
    raw = 'Sure. <tool_call>{"name": "get_state", "arguments": {"entity": "sensor.temp"}}</tool_call> Done.'
    emitted: list[str] = []
    for ch in raw:
        emitted.extend(parser.feed(ch))
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    full_text = "".join(emitted)
    assert full_text == "Sure.  Done."
    assert "<tool_call>" not in full_text
    assert "sensor.temp" not in full_text
    assert len(calls) == 1
    assert calls[0].id.startswith("call_")
    assert calls[0].index == 0
    assert calls[0].name == "get_state"
    assert json.loads(calls[0].arguments_json) == {"entity": "sensor.temp"}


def test_multi_tool_call_and_code_fence() -> None:
    parser = ToolStreamParser({"turn_on", "set_temp"})
    raw = (
        '<tool_call>\n```json\n{"name": "turn_on", "arguments": {"entity": "light.a"}}\n```\n</tool_call>'
        " middle "
        '<tool_call>{"name": "set_temp", "arguments": {"value": 21}}</tool_call>'
    )
    emitted = parser.feed(raw)
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    assert "".join(emitted) == " middle "
    assert [(c.index, c.name, json.loads(c.arguments_json)) for c in calls] == [
        (0, "turn_on", {"entity": "light.a"}),
        (1, "set_temp", {"value": 21}),
    ]


def test_unknown_tool_and_invalid_json_discarded_without_leak() -> None:
    parser = ToolStreamParser({"allowed"})
    raw = (
        'A<tool_call>{"name": "forbidden", "arguments": {"x": 1}}</tool_call>'
        'B<tool_call>{bad json}</tool_call>C'
    )
    emitted = parser.feed(raw)
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    assert "".join(emitted) == "ABC"
    assert calls == []


def test_unclosed_tool_call_never_leaks_raw_json() -> None:
    parser = ToolStreamParser({"allowed"})
    emitted = parser.feed('Before <tool_call>{"name": "allowed", "arguments": {"secret": 1')
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    full_text = "".join(emitted)
    assert full_text == "Before "
    assert "{" not in full_text
    assert "<tool_call>" not in full_text
    assert calls == []


def test_harmless_less_than_prefix_flushed_on_finalize() -> None:
    parser = ToolStreamParser({"allowed"})
    emitted = parser.feed("2 < 5 and <to")
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    assert "".join(emitted) == "2 < 5 and <to"
    assert calls == []


def test_tool_parser_normalizes_empty_whitespace_and_none_arguments() -> None:
    parser = ToolStreamParser({"ping"})
    raw = (
        '<tool_call>{"name": "ping", "arguments": null}</tool_call>'
        '<tool_call>{"name": "ping", "arguments": ""}</tool_call>'
        '<tool_call>{"name": "ping", "arguments": "   "}</tool_call>'
        '<tool_call>{"name": "ping"}</tool_call>'
    )
    emitted = parser.feed(raw)
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    assert "".join(emitted) == ""
    assert len(calls) == 4
    assert [c.arguments_json for c in calls] == ["{}", "{}", "{}", "{}"]


def test_tool_parser_rejects_non_dict_arguments() -> None:
    parser = ToolStreamParser({"ping"})
    raw = (
        'A<tool_call>{"name": "ping", "arguments": [1, 2]}</tool_call>'
        'B<tool_call>{"name": "ping", "arguments": 42}</tool_call>'
        'C<tool_call>{"name": "ping", "arguments": true}</tool_call>'
        'D<tool_call>{"name": "ping", "arguments": "[1, 2]"}</tool_call>E'
    )
    emitted = parser.feed(raw)
    trailing, calls = parser.finalize()
    emitted.extend(trailing)

    assert "".join(emitted) == "ABCDE"
    assert calls == []

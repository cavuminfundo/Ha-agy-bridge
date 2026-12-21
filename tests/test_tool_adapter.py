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


def _b64_data_uri(mime: str, raw: bytes) -> str:
    import base64

    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def test_extract_attachments_accepts_valid_formats_and_injects_guardrails() -> None:
    from ha_agy_bridge.tool_adapter import extract_messages_and_attachments

    png = b"\x89PNG\r\n\x1a\n" + b"png-body"
    jpg = b"\xff\xd8\xff\xe0" + b"jpg-body"
    webp = b"RIFF\x10\x00\x00\x00WEBP" + b"webp-body"
    gif = b"GIF89a" + b"gif-body"

    messages = [
        {"role": "system", "content": "Answer concisely."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Inspect these:"},
                {"type": "image_url", "image_url": {"url": _b64_data_uri("image/png", png), "filename": "../../evil.png"}},
                {"type": "image_url", "image_url": {"url": _b64_data_uri("image/jpg", jpg)}},
                {"type": "image_url", "image_url": {"url": _b64_data_uri("image/webp", webp)}},
                {"type": "image_url", "image_url": {"url": _b64_data_uri("image/gif", gif)}},
            ],
        },
    ]

    prompt, attachments = extract_messages_and_attachments(messages)

    assert [(a.filename, a.mime_type, a.data) for a in attachments] == [
        ("img_01.png", "image/png", png),
        ("img_02.jpg", "image/jpeg", jpg),
        ("img_03.webp", "image/webp", webp),
        ("img_04.gif", "image/gif", gif),
    ]
    assert "[Attached image: attachments/img_01.png (image/png)]" in prompt
    assert "[Attached image: attachments/img_02.jpg (image/jpeg)]" in prompt
    assert "[Attached image: attachments/img_03.webp (image/webp)]" in prompt
    assert "[Attached image: attachments/img_04.gif (image/gif)]" in prompt
    assert "<attachments>" in prompt
    assert "read_file" in prompt
    assert "SEC-01" in prompt
    assert "SEC-11" in prompt
    assert "evil.png" not in prompt


def test_extract_attachments_text_only_has_no_attachments_section() -> None:
    from ha_agy_bridge.tool_adapter import extract_messages_and_attachments

    messages = [
        {"role": "system", "content": "System."},
        {"role": "user", "content": [{"type": "text", "text": "Hello "}, {"type": "text", "text": "world"}]},
    ]
    prompt, attachments = extract_messages_and_attachments(messages)

    assert attachments == []
    assert "<attachments>" not in prompt
    assert prompt == format_messages_to_prompt(messages)


def test_extract_attachments_rejects_ssrf_and_disallowed_mimes() -> None:
    import pytest

    from ha_agy_bridge.tool_adapter import InvalidAttachmentError, extract_messages_and_attachments

    bad_urls = [
        "http://example.com/cam.jpg",
        "https://example.com/cam.png",
        "file:///etc/passwd",
        _b64_data_uri("image/svg+xml", b"<svg/>"),
        _b64_data_uri("text/plain", b"hello"),
    ]
    for url in bad_urls:
        with pytest.raises(InvalidAttachmentError):
            extract_messages_and_attachments(
                [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]
            )


def test_extract_attachments_rejects_magic_mismatch_and_empty_payload() -> None:
    import pytest

    from ha_agy_bridge.tool_adapter import InvalidAttachmentError, extract_messages_and_attachments

    png = b"\x89PNG\r\n\x1a\n" + b"body"
    cases = [
        _b64_data_uri("image/jpeg", png),
        _b64_data_uri("image/png", b"not-a-png"),
        _b64_data_uri("image/gif", b"GIF80a1234"),
        _b64_data_uri("image/webp", b"RIFF\x10\x00\x00\x00WAVE"),
        "data:image/png;base64,",
    ]
    for url in cases:
        with pytest.raises(InvalidAttachmentError):
            extract_messages_and_attachments(
                [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]
            )


def test_extract_attachments_rejects_malformed_image_url_blocks() -> None:
    import pytest

    from ha_agy_bridge.tool_adapter import InvalidAttachmentError, extract_messages_and_attachments

    malformed_blocks: list[object] = [
        {"type": "image_url"},
        {"type": "image_url", "image_url": 123},
        {"type": "image_url", "image_url": {}},
        {"type": "image_url", "image_url": {"url": 42}},
        {"type": "image_url", "image_url": {"url": "data:image/png,notbase64"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,!!!invalid!!!"}},
    ]
    for block in malformed_blocks:
        with pytest.raises(InvalidAttachmentError):
            extract_messages_and_attachments([{"role": "user", "content": [block]}])


def test_extract_attachments_rejects_image_url_in_non_user_roles() -> None:
    import pytest

    from ha_agy_bridge.tool_adapter import InvalidAttachmentError, extract_messages_and_attachments

    png_uri = _b64_data_uri("image/png", b"\x89PNG\r\n\x1a\n" + b"body")
    for role in ("system", "assistant", "tool"):
        with pytest.raises(InvalidAttachmentError):
            extract_messages_and_attachments(
                [{"role": role, "content": [{"type": "image_url", "image_url": {"url": png_uri}}]}]
            )


def test_extract_attachments_enforces_limits_and_predecode_check(monkeypatch: object) -> None:
    import base64

    import pytest

    from ha_agy_bridge.tool_adapter import InvalidAttachmentError, extract_messages_and_attachments

    png_small = b"\x89PNG\r\n\x1a\n" + b"a" * 16
    uri_small = _b64_data_uri("image/png", png_small)

    with pytest.raises(InvalidAttachmentError):
        extract_messages_and_attachments(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": uri_small}},
                        {"type": "image_url", "image_url": {"url": uri_small}},
                    ],
                }
            ],
            max_attachments=1,
        )

    with pytest.raises(InvalidAttachmentError):
        extract_messages_and_attachments(
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri_small}}]}],
            max_attachment_bytes=10,
        )

    with pytest.raises(InvalidAttachmentError):
        extract_messages_and_attachments(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": uri_small}},
                        {"type": "image_url", "image_url": {"url": uri_small}},
                    ],
                }
            ],
            max_attachment_bytes=64,
            max_total_bytes=32,
        )

    decode_called = False

    def fail_decode(*args: object, **kwargs: object) -> bytes:
        nonlocal decode_called
        decode_called = True
        raise AssertionError("b64decode must not be called when pre-check fails")

    monkeypatch.setattr(base64, "b64decode", fail_decode)  # type: ignore[attr-defined]
    oversized_b64 = "A" * 100
    with pytest.raises(InvalidAttachmentError):
        extract_messages_and_attachments(
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{oversized_b64}"}}]}],
            max_attachment_bytes=16,
        )
    assert decode_called is False


def test_extract_attachments_strips_base64_whitespace() -> None:
    import base64

    from ha_agy_bridge.tool_adapter import extract_messages_and_attachments

    png = b"\x89PNG\r\n\x1a\n" + b"payload-with-whitespace"
    encoded = base64.b64encode(png).decode("ascii")
    spaced = "\n".join(encoded[i : i + 8] for i in range(0, len(encoded), 8))
    prompt, attachments = extract_messages_and_attachments(
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{spaced}"}}]}]
    )
    assert len(attachments) == 1
    assert attachments[0].data == png
    assert "attachments/img_01.png" in prompt

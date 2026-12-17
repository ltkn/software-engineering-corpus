#!/usr/bin/env python3
"""test_prep_seeds.py — seed tags, tool and response_format parsing, and the
structured-output helpers of prep_calibration.py (no model, no server, seconds).

    python3 scripts/testing/test_prep_seeds.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import prep_calibration as prep  # noqa: E402


def main() -> int:
    # Seeds: [tools], [schema] and [lang] tags load of every list, apart from the text.
    # Every seed group loads its own file; [tools], [schema], [chat], [reasoning] are parsed.
    all_seeds = {g: prep.load_seeds(g) for g in prep.SEED_GROUPS}
    tools = all_seeds["tools"]
    generic = all_seeds["generic"]
    assert any(s["tools"] for s in tools) and any(s["schema"] for s in tools)
    assert any(s["tools"] and s["schema"] for s in tools), "a combined tools + schema seed"
    assert not any(s["tools"] or s["schema"] for s in generic), "tool seeds live in tools.txt"
    assert any(s["schema"] and s["lang"] == "fr" for s in all_seeds["legal"])
    assert any(s["tools"] and s["lang"] == "fr" for s in all_seeds["legal"])
    assert any(s["chat"] for s in all_seeds["chat"])
    assert any(s["reasoning"] for s in all_seeds["reasoning"])
    assert all_seeds["general"] and not any(
        s["tools"] or s["chat"] or s["reasoning"] for s in all_seeds["general"])
    assert prep.seed_effort({"reasoning": True}) == "max"
    assert prep.seed_effort({"chat": True}) == "medium"
    assert prep.seed_effort({"tools": True}) is None
    # The profile mix has a weight for every group it draws from.
    mix = prep.parse_mix(prep.DEFAULT_MIX, "profile")
    assert set(mix) == set(prep.PROFILES["profile"]), mix
    assert all(g in mix for g in ("tools", "chat", "reasoning", "general"))
    assert abs(sum(mix.values()) - 1.0) < 1e-9, mix
    assert set(prep.parse_mix(prep.DEFAULT_MIX, "generic")) == set(prep.PROFILES["generic"])
    assert abs(prep.agent_share(prep.DEFAULT_MIX, "profile") - 0.21) < 1e-9
    ids = [s["id"] for g in all_seeds.values() for s in g]
    assert len(ids) == len(set(ids)), "seed ids repeat"
    for g, seeds in all_seeds.items():
        for s in seeds:
            assert s["desc"] and "[" not in s["desc"], s
    print("ok   [tools], [schema], [chat], [reasoning] and [lang] seeds load; mix has all groups")

    # response_format: normalized to the OpenAI structured outputs shape.
    rf = prep._normalize_response_format({"type": "json_schema", "json_schema": {
        "name": "invoice", "schema": {"type": "object"}, "strict": True}})
    assert rf == {"type": "json_schema", "json_schema": {
        "name": "invoice", "description": "", "schema": {"type": "object"}, "strict": True}}, rf
    flat = prep._normalize_response_format({"type": "json_schema", "name": "ticket",
                                            "schema": {"type": "object"}})
    assert flat["json_schema"]["name"] == "ticket" and flat["json_schema"]["strict"] is True
    assert prep._normalize_response_format({"type": "json_object"}) == {"type": "json_object"}
    for bad in ({"type": "text"}, {"type": "json_schema", "json_schema": {"name": "x"}},
                {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}},
                {"type": "json_schema", "json_schema": {"name": "a b", "schema": {}}},
                {"type": "jsobject"}, "json", None):
        assert prep._normalize_response_format(bad) is None, bad
    print("ok   response_format normalizes; a schema without a name or schema is refused")

    # json_answer_problem: valid JSON, then the schema subset structured outputs use.
    schema = {"type": "object", "properties": {
        "path": {"type": "string"},
        "size": {"type": "integer"},
        "kind": {"enum": ["a", "b"]},
        "tags": {"type": "array", "items": {"type": "string"}},
        "meta": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                 "required": ["ok"], "additionalProperties": False}},
        "required": ["path", "size"], "additionalProperties": False}
    rf = {"type": "json_schema", "json_schema": {"name": "f", "schema": schema, "strict": True}}
    good = {"path": "a.py", "size": 3, "kind": "a", "tags": ["x"], "meta": {"ok": True}}
    assert prep.json_answer_problem(json.dumps(good), rf) is None
    assert prep.json_answer_problem('```json\n{"path":"a.py","size":3}\n```', rf) is None
    assert prep.json_answer_problem("not json at all", rf) == "not JSON"
    assert prep.json_answer_problem("", rf) == "not JSON"
    assert "missing 'size'" in prep.json_answer_problem(json.dumps({"path": "a.py"}), rf)
    assert "unexpected 'extra'" in prep.json_answer_problem(json.dumps({**good, "extra": 1}), rf)
    assert "str is not ['integer']" in prep.json_answer_problem(json.dumps({**good, "size": "3"}), rf)
    assert "enum" in prep.json_answer_problem(json.dumps({**good, "kind": "c"}), rf)
    assert "$.meta" in prep.json_answer_problem(json.dumps({**good, "meta": {}}), rf)
    assert "tags[0]" in prep.json_answer_problem(json.dumps({**good, "tags": [1]}), rf)
    assert prep.json_answer_problem(json.dumps([1, 2]), rf) is not None, "a list is not the object"
    assert prep.json_answer_problem(json.dumps({"a": 1}), {"type": "json_object"}) is None
    assert prep.json_answer_problem("nope", {"type": "json_object"}) == "not JSON"
    # booleans are not integers, unions accept either branch, const is exact
    u = {"type": "object", "properties": {"n": {"type": ["integer", "null"]},
                                          "v": {"const": 3}}, "required": ["v"]}
    assert prep._schema_problem(u, {"n": None, "v": 3}) is None
    assert prep._schema_problem(u, {"n": True, "v": 3}) is not None
    assert prep._schema_problem(u, {"v": 3}) is None and prep._schema_problem(u, {"v": 4}) is not None
    assert prep._schema_problem({"anyOf": [{"type": "string"}, {"type": "null"}]}, None) is None
    assert prep._schema_problem({"oneOf": [{"type": "number"}, {"type": "integer"}]}, 1) is not None
    print("ok   structured answers are checked against their schema")

    # verdict: a malformed structured answer is dropped; a tool-call turn is not the answer.
    rf_obj = {"type": "json_object"}
    assert prep.verdict("{}", "thinking", "stop", response_format=rf_obj) == (True, "ok")
    assert prep.verdict("this is prose", "thinking", "stop",
                        response_format=rf_obj) == (False, "not JSON")
    call = [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]
    assert prep.verdict('{"path":"a.py","size":3}', "thinking", "stop",
                        response_format=rf, tool_calls=call) == (True, "ok")
    assert prep.verdict("", "thinking", "stop", response_format=rf, tool_calls=call) == (True, "ok")
    assert prep.verdict("prose", "thinking", "stop", response_format=rf,
                        tool_calls=call) == (True, "ok")
    print("ok   verdict keeps valid JSON and drops non-JSON for response_format")

    # json_system_prompt: oMLX's own wording (build_json_system_prompt) and injection.
    assert prep.json_system_prompt({"type": "text"}) is None
    assert prep.json_system_prompt({"type": "json_object"}) == (
        "You must respond with valid JSON only. "
        "Do not include any explanation or text outside the JSON object.")
    tools_suffix = ("\nYou may call available tools as needed before your final answer. "
                    "The JSON format requirement applies only to the final answer, "
                    "not to tool calls or tool results.")
    assert prep.json_system_prompt({"type": "json_object"}, tools_available=True) == (
        "Your final answer must be valid JSON only. "
        "Do not include Markdown or text outside the final JSON object.") + tools_suffix
    p = prep.json_system_prompt(rf)
    assert p.startswith("You must respond with valid JSON matching the 'f' schema."), p
    assert "\n\nJSON Schema:\n```json\n" in p and '"properties"' in p
    assert p.endswith("Respond with only the JSON object, no additional text or explanation.")
    tp = prep.json_system_prompt({"type": "json_schema", "json_schema": {
        "name": "f", "description": "one line", "schema": {"type": "object"}}}, tools_available=True)
    assert tp.startswith("Your final answer must be valid JSON matching the 'f' schema. one line")
    assert tp.endswith("The JSON format requirement applies only to the final answer, "
                       "not to tool calls or tool results.")
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    got = prep.inject_json_instruction(messages, p)
    assert got[0]["content"] == "sys\n\n" + p and messages[0]["content"] == "sys", got
    got = prep.inject_json_instruction([{"role": "user", "content": "hi"}], p)
    assert got[0] == {"role": "system", "content": p} and len(got) == 2, got
    got = prep.inject_json_instruction([{"role": "user", "content": "a"},
                                        {"role": "system", "content": "b"}], p)
    assert got[0] == {"role": "system", "content": p} and got[1]["role"] == "user", got
    assert got[2] == {"role": "system", "content": "b"}, got
    print("ok   oMLX's JSON instruction is mirrored and injected on the leading system message")

    # tool_result_content: a deterministic result shaped from the tool's schema.
    tools = [{"type": "function", "function": {
        "name": "search_docs", "description": "search",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"},
            "tags": {"type": "array", "items": {"type": "string"}}},
            "required": ["query", "limit"], "additionalProperties": False}}}]
    call = {"id": "c1", "type": "function", "function": {
        "name": "search_docs", "arguments": json.dumps({"query": "wasm"})}}
    result = json.loads(prep.tool_result_content(tools, call))
    assert result == {"query": "wasm", "limit": 1}, result
    assert prep.tool_result_content(tools, {"function": {"name": "none", "arguments": "{}"}}) == '{"ok": true}'
    print("ok   a tool result is filled deterministically from the tool schema")

    # generate_one: a tool call gets a synthetic tool result and one more turn.
    old_raw, old_unit = prep.chat_raw, prep._unit
    calls = []

    def fake_raw(server, key, payload, timeout):
        calls.append(payload)
        if len(calls) == 1:
            return {"choices": [{"finish_reason": "tool_calls", "message": {
                "content": "", "tool_calls": [{**call}]}}],
                "usage": {"completion_tokens": 12}}
        return {"choices": [{"finish_reason": "stop", "message": {
            "content": "Found one page on wasm.", "reasoning_content": "ok"}}],
            "usage": {"completion_tokens": 20}}

    try:
        prep.chat_raw, prep._unit = fake_raw, lambda *parts: 0.5
        with tempfile.TemporaryDirectory() as td:
            prompt = {"id": "seed-generic:a#00", "file": "seed-generic", "sha": "s1",
                      "messages": [{"role": "user", "content": "search docs for wasm"}],
                      "tools": tools, "response_format": None}
            args = types.SimpleNamespace(model="m", server="s", api_key=None, timeout=1,
                                         max_tokens=100, seed=0)
            prof = {"sampling": {"temperature": 1.0}, "thinking_on": {"enable_thinking": True},
                    "effort": {"max": "xhigh", "medium": "medium", "low": "low"}}
            item = {"prompt": prompt, "sample": 0, "effort": "max"}
            rec = prep.generate_one(item, args, prof, Path(td))
            assert rec["keep"] and rec["content"] == "Found one page on wasm.", rec
            assert [m["role"] for m in rec["messages"]] == ["user", "assistant", "tool"], rec
            assert rec["messages"][1]["tool_calls"][0]["id"] == "c1"
            assert json.loads(rec["messages"][2]["content"]) == {"query": "wasm", "limit": 1}
            assert rec["tool_results"][0]["tool_call_id"] == "c1"
            assert rec["tokens"] == 32 and len(calls) == 2, rec
            assert calls[1]["messages"][-1]["role"] == "tool"
            assert calls[1].get("tools") == tools
    finally:
        prep.chat_raw, prep._unit = old_raw, old_unit
    print("ok   generate_one follows a tool call with a tool result and a final turn")

    # The seed system prompt asks for the schema shape and strict schemas.
    system = prep.SEED_SYSTEM.format(n=8) + prep.SEED_TOOLS.format() + prep.SEED_SCHEMA.format()
    assert '"tools"' in system and '"response_format"' in system and '"json_schema"' in system
    assert "additionalProperties" in system and "strict" in system
    print("ok   the seed system prompt asks for strict tool and schema definitions")

    # seed_one writes tools and response_format into the prompt record (stubbed reply).
    reply = json.dumps([{
        "prompt": "Find the open issues about the cache bug and return the summary JSON.",
        "tools": [{"type": "function", "function": {
            "name": "github_search_issues", "description": "search issues",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}},
                           "required": ["q"], "additionalProperties": False}}}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "issue_summary",
            "schema": {"type": "object", "properties": {"count": {"type": "integer"}},
                       "required": ["count"], "additionalProperties": False},
            "strict": True}},
    }])
    seen = {}
    old_chat = prep.chat

    def fake_chat(server, key, payload, timeout):
        seen["payload"] = payload
        return reply

    try:
        prep.chat = fake_chat
        with tempfile.TemporaryDirectory() as td:
            args = types.SimpleNamespace(model="m", server="s", api_key=None, timeout=1,
                                         prompts_per_seed=8)
            seed = {"id": "t", "desc": "x", "tools": True, "schema": True, "lang": None,
                    "group": "generic"}
            rec = prep.seed_one(seed, args, {"thinking_off": {"enable_thinking": False}}, Path(td))
            assert rec["prompts"] and len(rec["prompts"][0]["tools"]) == 1, rec
            assert rec["prompts"][0]["response_format"]["json_schema"]["name"] == "issue_summary"
            assert "response_format" in seen["payload"]["messages"][0]["content"]
            assert prep.SEED_CHAT not in seen["payload"]["messages"][0]["content"]

            # a [chat] seed asks for long-form writing, a [reasoning] seed for a multi-step problem
            seed = {"id": "c", "desc": "x", "tools": False, "schema": False, "chat": True,
                    "reasoning": False, "lang": None, "group": "broad"}
            reply = json.dumps([{"prompt": "Rewrite the attached draft email."}])
            prep.chat = fake_chat
            rec = prep.seed_one(seed, args, {"thinking_off": {"enable_thinking": False}},
                                Path(td))
            assert rec["prompts"] and rec["prompts"][0]["prompt"] == "Rewrite the attached draft email."
            assert prep.SEED_CHAT in seen["payload"]["messages"][0]["content"]
            assert prep.SEED_REASONING not in seen["payload"]["messages"][0]["content"]
            seed = {"id": "r", "desc": "x", "tools": False, "schema": False, "chat": False,
                    "reasoning": True, "lang": None, "group": "broad"}
            reply = json.dumps([{"prompt": "How many boxes fit in the truck?"}])
            rec = prep.seed_one(seed, args, {"thinking_off": {"enable_thinking": False}},
                                Path(td))
            assert rec["prompts"], rec
            assert prep.SEED_REASONING in seen["payload"]["messages"][0]["content"]
            assert prep.SEED_CHAT not in seen["payload"]["messages"][0]["content"]
    finally:
        prep.chat = old_chat
    print("ok   seed_one writes tools, response_format and chat/reasoning prompts")

    # do_render: the instruction is rendered before the JSON answer (stubbed
    # renderer and tokenizer, so no transformers is needed).
    class FakeTok:
        all_special_tokens = []
        added_tokens_decoder = {}

        def __call__(self, text, add_special_tokens=False):
            return {"input_ids": list(text.encode("utf-8"))}

        def encode(self, text, add_special_tokens=False):
            return list(text.encode("utf-8"))

    def fake_make_renderer(source, prof):
        def render(messages, tools):
            parts = []
            for m in messages:
                parts.append(f"<|{m['role']}|>\n{m.get('content', '')}")
                for tc in m.get("tool_calls") or []:
                    parts.append(f"<call>{tc['function']['name']}</call>")
            return "\n".join(parts)

        return FakeTok(), render

    fake_tf = types.ModuleType("transformers")
    had_tf, old_make = sys.modules.get("transformers"), prep.make_renderer
    sys.modules["transformers"] = fake_tf
    prep.make_renderer = fake_make_renderer
    try:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            adir = out / "answers" / "Qwen3.8-Flash-Next-oQ6e"
            adir.mkdir(parents=True)
            rows = [
                {"key": "k1", "id": "seed-generic:a#00", "file": "seed-generic", "sha": "s1",
                 "sample": 0, "effort": "max",
                 "messages": [{"role": "user", "content": "answer in JSON"}],
                 "tools": None, "reasoning": "", "content": '{"ok": true}',
                 "response_format": {"type": "json_object"}},
                {"key": "k2", "id": "seed-generic:a#01", "file": "seed-generic", "sha": "s2",
                 "sample": 0, "effort": "max",
                 "messages": [{"role": "user", "content": "hi"}],
                 "tools": None, "reasoning": "think", "content": "hello"},
            ]
            (adir / "answers-generic.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            args = types.SimpleNamespace(
                profile="generic", source="src", model="Qwen3.8-Flash-Next-oQ6e",
                model_profile=None, mix=prep.DEFAULT_MIX, holdout_share=0.0, seed=0,
                no_agent=True, long_len=200, long_bundle=None, heldout_dir=None,
                bundle=None)
            assert prep.do_render(out, args) == 0
            summary = json.loads((adir / "render-generic.json").read_text())
            assert summary["with_response_format"] == 1, summary
            assert summary["json_instructions_missing_after_render"] == 0, summary
            bundle = (adir / "bundle-generic.txt").read_text()
            assert "You must respond with valid JSON only." in bundle, bundle
            assert "Do not include any explanation or text outside the JSON object." in bundle
            assert bundle.index("You must respond with valid JSON only.") < bundle.index(
                '{"ok": true}')
    finally:
        prep.make_renderer = old_make
        if had_tf is None:
            del sys.modules["transformers"]
        else:
            sys.modules["transformers"] = had_tf
    print("ok   render writes oMLX's JSON instruction before the answer")
    print("all prep seed and structured-output checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

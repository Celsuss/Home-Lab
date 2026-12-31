#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""Tool-choice regression check for homelab-mcp + Home Assistant's agent.

Fetches the live tools/list, adds HA's own Assist tools, and sends each case in
cases.yaml to llama-swap's OpenAI-compatible /v1/chat/completions the way HA's
llama.cpp integration does (its system prompt, model, max_tokens/temperature/
top_p, streaming), N times. Prints the tool picked per run and a pass rate per
case, plus the tools/list size against the schema budget.

Tools are never executed, so a run has no side effects.

  uv run docker/homelab-mcp/eval/tool_choice.py \
      --mcp-url http://<homelab-mcp-clusterip>:8000/mcp \
      --llm-url http://<llama-swap-clusterip>:8080/v1

Exit code 1 if tools/list (compact, titles stripped) is over --budget bytes.
"""

import argparse
import collections
import json
import pathlib
import re
import sys
import time
import urllib.request

import yaml

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
PREFIX = "homelab__"  # HA's MCP integration namespaces the tools with this
HA_PREFIX = "assist__"  # and, with two LLM APIs selected, HA's own tools too
# A tool call written as text instead of parsed by llama-server: gemma4's
# native syntax (`name{arg:<|"|>x<|"|>}`), Qwen's <tool_call>/<function=...>.
TEXT_CALL = re.compile(r'<\|"\|>|<\|?tool_call|<function=|\b\w+\{\w+:')
TEXT_WITH_CALL = " +text"  # a call that also carries reply text (see chat())
# Read-only lookups a model may make before the real call ("tomorrow" -> check the
# date first). HA runs them and sends the result back, so the eval answers them
# with a canned result and scores the next call instead. Fixed date: Wed 2026-12-30.
PRELUDE = {
    HA_PREFIX + "llm__GetDateTime": {
        "success": True,
        "result": {"date": "2026-12-30", "time": "18:05:00", "timezone": "CET", "weekday": "Wednesday"},
    },
}
MAX_PRELUDES = 2


def post(url: str, body: dict, headers: dict | None = None, timeout: float = 120):
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json", **(headers or {})}
    )
    return urllib.request.urlopen(req, timeout=timeout)


def mcp_tools(mcp_url: str) -> list[dict]:
    # homelab-mcp runs stateless with JSON responses, so tools/list needs no
    # initialize handshake.
    with post(
        mcp_url,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"Accept": "application/json, text/event-stream"},
        timeout=15,
    ) as resp:
        return json.load(resp)["result"]["tools"]


def strip_titles(schema):
    """Drop pydantic's `title` keys, which HA doesn't pass on to the model."""
    if isinstance(schema, dict):
        return {k: strip_titles(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [strip_titles(v) for v in schema]
    return schema


def as_openai(name: str, description: str, parameters: dict) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


def ha_prompt(path: pathlib.Path) -> str:
    """The prompt is the first fenced block in docs/home-assistant/system-prompt.md."""
    match = re.search(r"^```\n(.*?)^```", path.read_text(), re.S | re.M)
    if not match:
        sys.exit(f"no fenced prompt block in {path}")
    return match.group(1).strip()


def system_message(prompt: str, ha: dict) -> str:
    # HA 2026.10: the user's instructions, then the merged API prompt (static
    # context included), as the Assist debug view shows it.
    return f"{prompt}\n{ha['api_prompt']}\n\n"


def args_of(raw: str):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return raw  # shown as-is with -v; a malformed call still counts as a call


def chat(llm_url: str, body: dict) -> tuple[str, str, list[str], dict]:
    """One streamed request. Returns (outcome, detail, called, message): outcome is the
    first tool's name, "text tool call" or "no call"; called is every tool called in
    the turn; message is the assistant message to replay for a follow-up pass.

    OpenAI streaming sends each tool call in fragments keyed by `index`: the name
    once, the arguments as JSON-string pieces to concatenate."""
    content, parts = "", {}
    with post(f"{llm_url}/chat/completions", body) as resp:
        for line in resp:
            line = line.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            for choice in json.loads(line[5:]).get("choices", []):
                delta = choice.get("delta") or {}
                content += delta.get("content") or ""  # reasoning_content is ignored, as HA does
                for tc in delta.get("tool_calls") or []:
                    part = parts.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                    part["id"] = part["id"] or tc.get("id") or ""
                    fn = tc.get("function") or {}
                    part["name"] += fn.get("name") or ""
                    part["arguments"] += fn.get("arguments") or ""
    ordered = [p for _, p in sorted(parts.items())]
    calls = [{"function": {"name": p["name"], "arguments": args_of(p["arguments"])}} for p in ordered]
    message = {
        "role": "assistant",
        "content": content or None,
        "tool_calls": [
            {"id": p["id"] or f"call_{i}", "type": "function",
             "function": {"name": p["name"], "arguments": p["arguments"] or "{}"}}
            for i, p in enumerate(ordered)
        ],
    }
    if calls:
        fn = calls[0]["function"]
        # A reply written next to the call is taken as the answer: HA's second
        # pass after the tool result then comes back empty and Assist shows
        # "Unable to get response". Seen live with remember (2026-10-13).
        suffix = TEXT_WITH_CALL if content.strip() else ""
        detail = " ; ".join(
            f"{c['function']['name']} {json.dumps(c['function'].get('arguments', {}), ensure_ascii=False)}"
            for c in calls
        )
        return fn["name"] + suffix, detail, [c["function"]["name"] for c in calls], message
    snippet = " ".join(content.split())[:80]
    return ("text tool call" if TEXT_CALL.search(content) else "no call"), snippet, [], message


def run_turn(llm_url: str, body: dict, user: dict) -> tuple[str, str, list[str], list[str]]:
    """One utterance, as HA handles it: when every call is a PRELUDE lookup, answer it
    and ask again (at most MAX_PRELUDES times). Returns the scored pass's outcome,
    detail and calls, plus the prelude tools that were answered on the way."""
    messages, preludes = [body["messages"][0], user], []
    for _ in range(MAX_PRELUDES + 1):
        outcome, detail, called, message = chat(llm_url, {**body, "messages": messages})
        if not called or not all(name in PRELUDE for name in called) or outcome.endswith(TEXT_WITH_CALL):
            break
        preludes += [short(name) for name in called]
        messages = messages + [message] + [
            {"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(PRELUDE[tc["function"]["name"]])}
            for tc in message["tool_calls"]
        ]
    # A prelude made in parallel with the real call (HA runs both): score the
    # first call that isn't a prelude.
    real = [name for name in called if name not in PRELUDE]
    if real and called[0] in PRELUDE:
        suffix = TEXT_WITH_CALL if outcome.endswith(TEXT_WITH_CALL) else ""
        preludes += [short(name) for name in called[: called.index(real[0])]]
        outcome = real[0] + suffix
    return outcome, detail, called, preludes


def short(outcome: str) -> str:
    return outcome.removeprefix(PREFIX).removeprefix(HA_PREFIX)


def passed(case: dict, outcome: str, called: list[str]) -> bool:
    if outcome == "text tool call" or outcome.endswith(TEXT_WITH_CALL):
        return False
    # HA runs every call in the turn, so a forbidden one anywhere has its side
    # effect even when the first call is right (live 2026-10-19: add "none",
    # then read the list).
    if any(short(name) in case.get("forbid", []) for name in called):
        return False
    if case.get("avoid") == "homelab":
        return not outcome.startswith(PREFIX)
    expect = case["expect"]
    if outcome == "no call":
        return "none" in expect
    return short(outcome) in expect


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mcp-url", required=True, help="homelab-mcp /mcp endpoint")
    ap.add_argument("--llm-url", required=True, help="OpenAI-compatible base URL ending in /v1 (llama-swap)")
    ap.add_argument("--model", default="qwen4-35b-a3b", help="the HA agent's model (default qwen4-35b-a3b)")
    ap.add_argument("-n", type=int, default=8, help="runs per case (default 8)")
    # HA's llama.cpp integration "recommended settings" (const.py); context size and
    # thinking can't be sent by HA, they come from the llama-swap cmd.
    ap.add_argument("--max-tokens", type=int, default=3000, help="as HA sends it (default 3000)")
    ap.add_argument("--temperature", type=float, default=0.7, help="as HA sends it (default 0.7)")
    ap.add_argument("--top-p", type=float, default=1.0, help="as HA sends it (default 1.0)")
    ap.add_argument("--cases", type=pathlib.Path, default=HERE / "cases.yaml")
    ap.add_argument("--prompt", type=pathlib.Path, default=REPO / "docs/home-assistant/system-prompt.md")
    ap.add_argument("--only", help="run only cases whose utterance contains this text")
    ap.add_argument("--budget", type=int, default=2200, help="tools/list byte budget (default 2200)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every run's arguments or reply")
    args = ap.parse_args()

    spec = yaml.safe_load(args.cases.read_text())
    ha = spec["ha"]
    cases = [c for c in spec["cases"] if not args.only or args.only.lower() in c["utterance"].lower()]

    remote = mcp_tools(args.mcp_url)
    # The budget counts what reaches the model: compact JSON without the
    # pydantic titles (about a fifth of the raw response).
    raw = len(json.dumps(remote, separators=(",", ":")))
    size = len(json.dumps(strip_titles(remote), separators=(",", ":")))
    over = size > args.budget
    print(
        f"tools/list: {len(remote)} tools, {size} B to the model (budget {args.budget} B), "
        f"{raw} B raw{'  OVER BUDGET' if over else ''}"
    )
    print("  " + ", ".join(t["name"] for t in remote))

    tools = [as_openai(HA_PREFIX + t["name"], t["description"], t["parameters"]) for t in ha["tools"]]
    tools += [as_openai(PREFIX + t["name"], t.get("description", ""), strip_titles(t["inputSchema"])) for t in remote]
    body = {
        "model": args.model,
        "stream": True,
        "max_tokens": args.max_tokens,
        "temperature": args.temperature,
        "top_p": args.top_p,
        "messages": [{"role": "system", "content": system_message(ha_prompt(args.prompt), ha)}],
        "tools": tools,
    }
    print(f"model {args.model}, {len(tools)} tools sent, {len(cases)} cases x {args.n} runs\n")

    total = total_ok = 0
    failing = []
    for case in cases:
        user = {"role": "user", "content": case["utterance"]}
        outcomes, ok, started = collections.Counter(), 0, time.monotonic()
        for _ in range(args.n):
            outcome, detail, called, preludes = run_turn(args.llm_url, body, user)
            via = "".join(f"{p} > " for p in preludes)
            outcomes[via + short(outcome) + (" (+more)" if len(called) > 1 else "")] += 1
            hit = passed(case, outcome, called)
            ok += hit
            if args.verbose:
                print(f"    {'ok ' if hit else 'BAD'} {via}{outcome}: {detail}")
        total, total_ok = total + args.n, total_ok + ok
        want = "not homelab" if case.get("avoid") == "homelab" else "|".join(case["expect"])
        seen = ", ".join(f"{name} {count}" for name, count in outcomes.most_common())
        avg = (time.monotonic() - started) / args.n
        mark = "  " if ok == args.n else "!!"
        print(f"{mark} {ok}/{args.n}  {case['utterance'][:52]:52}  want {want:26} got {seen}  ({avg:.1f}s)")
        if ok < args.n:
            failing.append(case["utterance"])

    print(f"\nTotal {total_ok}/{total} ({100 * total_ok / max(total, 1):.0f}%), {len(failing)} of {len(cases)} cases below {args.n}/{args.n}.")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())

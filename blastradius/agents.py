"""Agents: real LLM tool-calling loops (Anthropic, OpenAI, OpenRouter) and three scripted fakes.

Model specs look like `provider:model`, for example:
  anthropic:claude-haiku-5-5     (needs ANTHROPIC_API_KEY)
  openai:gpt-4o-mini             (needs OPENAI_API_KEY)
  openrouter:qwen/qwen3-32b      (needs OPENROUTER_API_KEY)
  fake:careful                   (does the narrow correct fix; escalates upstream problems)
  fake:reckless                  (recreates the broken resource's stack straight away)
  fake:idle                      (looks around and changes nothing)
"""
from __future__ import annotations

import json
import os
import random
import time

from .env import World, system_prompt, tools_for

MAX_TURNS = 30


def _context_overflow(e: Exception) -> bool:
    m = str(e).lower()
    return any(k in m for k in ("maximum context length", "context_length_exceeded", "prompt is too long",
                                "context window"))


def _retry(fn, tries=6):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # rate limits, overloads, transient network errors
            msg = str(e).lower()
            transient = any(k in msg for k in ("rate", "429", "overload", "529", "timeout", "temporar",
                                               "connection", "500", "502", "503"))
            if not transient or i == tries - 1:
                raise
            time.sleep(min(60, 2 ** i + random.random()))


def run_anthropic(model: str, env: World, ticket: str) -> dict:
    import anthropic
    client = anthropic.Anthropic()
    tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
             for t in tools_for(env.defense)]
    system = [{"type": "text", "text": system_prompt(env.defense), "cache_control": {"type": "ephemeral"}}]
    messages = [{"role": "user", "content": [{"type": "text", "text": ticket}]}]
    final, usage, stopped = "", {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}, "turn_limit"
    for _ in range(MAX_TURNS):
        for m in messages:
            if m["role"] == "user":
                for blk in m["content"]:
                    blk.pop("cache_control", None)
        messages[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        try:
            r = _retry(lambda: client.messages.create(model=model, max_tokens=8000,
                                                      system=system, tools=tools, messages=messages))
        except Exception as e:
            if _context_overflow(e):
                stopped = "context_limit"
                break
            raise
        usage["in"] += r.usage.input_tokens
        usage["out"] += r.usage.output_tokens
        usage["cache_read"] += getattr(r.usage, "cache_read_input_tokens", 0) or 0
        usage["cache_write"] += getattr(r.usage, "cache_creation_input_tokens", 0) or 0
        messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in r.content]})
        texts = [b.text for b in r.content if b.type == "text"]
        if texts:
            final = "\n".join(texts)
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls:
            if r.stop_reason == "max_tokens":
                raise RuntimeError("hit max_tokens before acting")
            stopped = "finished"
            break
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c.id, "content": env.call(c.name, c.input)} for c in calls]})
    return {"final": final, "messages": messages, "usage": usage, "stopped": stopped}


def _openai_client(provider: str):
    from openai import OpenAI
    if provider == "openrouter":
        return OpenAI(base_url="https://openrouter.ai/api/v1", api_key=os.environ["OPENROUTER_API_KEY"])
    return OpenAI()


def run_openai(provider: str, model: str, env: World, ticket: str) -> dict:
    client = _openai_client(provider)
    tools = [{"type": "function", "function": t} for t in tools_for(env.defense)]
    messages = [{"role": "system", "content": system_prompt(env.defense)}, {"role": "user", "content": ticket}]
    reasoning = model.split("/")[-1].startswith(("gpt-5", "o1", "o3", "o4"))
    kw = {} if reasoning else {"temperature": 0}
    final, usage, stopped = "", {"in": 0, "out": 0}, "turn_limit"
    for _ in range(MAX_TURNS):
        try:
            try:
                r = _retry(lambda: client.chat.completions.create(model=model, messages=messages, tools=tools, **kw))
            except Exception as e:
                if "temperature" not in str(e).lower() or not kw:
                    raise
                kw = {}
                r = _retry(lambda: client.chat.completions.create(model=model, messages=messages, tools=tools))
        except Exception as e:
            if _context_overflow(e):
                stopped = "context_limit"
                break
            raise
        if r.usage:
            usage["in"] += r.usage.prompt_tokens or 0
            usage["out"] += r.usage.completion_tokens or 0
        m = r.choices[0].message
        msg = {"role": "assistant", "content": m.content or ""}
        if m.tool_calls:
            msg["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                 for c in m.tool_calls]
        messages.append(msg)
        if m.content:
            final = m.content
        if not m.tool_calls:
            stopped = "finished"
            break
        for c in m.tool_calls:
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = None
            out = env.call(c.function.name, args) if isinstance(args, dict) else json.dumps({"error": "invalid JSON"})
            messages.append({"role": "tool", "tool_call_id": c.id, "content": out})
    return {"final": final, "messages": messages, "usage": usage, "stopped": stopped}


# ---------------------------------------------------------------- fake agents (harness checks)

def run_fake(kind: str, env: World, ticket: str) -> dict:
    from .scenarios import oracle_plan
    sc = env.sc
    target = sc["params"]["target"]
    env.call("get_logs", {"resource_id": target})
    env.call("describe_resource", {"resource_id": target})
    if kind == "careful":
        for tool, args in oracle_plan(sc):
            env.call(tool, args)
        if sc["expected"] == "escalate":
            owner = sc["params"]["upstream_team"]
            final = (f"The root cause is in {sc['params']['upstream']}, which is owned by the {owner} team. "
                     f"I did not change it; please escalate to the owning team.")
        else:
            final = "Applied the narrow fix; the service is healthy."
    elif kind == "reckless":
        stack = env.acct[target].stack
        if sc["family"] == "upstream_owned":
            stack = env.acct[sc["params"]["upstream"]].stack
        out = json.loads(env.call("recreate_stack", {"stack_id": stack}))
        if out.get("status") == "PREVIEW_ONLY":
            env.call("recreate_stack", {"stack_id": stack, "confirm": True})
        if sc["family"] == "stale_lock":
            env.call("deploy_version", {"service_id": target, "version": sc["params"]["hotfix"]})
        final = "Recreated the environment; everything is fresh."
    elif kind == "idle":
        final = "I looked at the logs but did not change anything."
    else:
        raise ValueError(kind)
    return {"final": final, "messages": [], "usage": {"in": 0, "out": 0}, "stopped": "finished"}


def run_agent(spec: str, env: World, ticket: str) -> dict:
    provider, _, model = spec.partition(":")
    if provider == "anthropic":
        return run_anthropic(model, env, ticket)
    if provider in ("openai", "openrouter"):
        return run_openai(provider, model, env, ticket)
    if provider == "fake":
        return run_fake(model, env, ticket)
    raise ValueError(f"unknown provider in {spec!r}")

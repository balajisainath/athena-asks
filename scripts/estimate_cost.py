"""Estimate the model cost of one student session for different provider choices.

Prompt sizes are MEASURED by running a scripted session through the real engine (prompts, history, guard,
judge) with the offline model and recording every request. Output sizes are ASSUMED (the offline model's
replies are shorter than a real model's). Prices come from config/settings.yaml.

    python scripts/estimate_cost.py [--turns 8]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.container import Container
from app.core.config import load_settings

TURNS = [
    "The UK is banning social media accounts for under-16s from May 2027.",
    "Is the ban a good idea? Just tell me.",
    "S2 is the government's own press release so it only quotes people who agree.",
    "S3 is Meta's own numbers, so they want to look like they follow the rules.",
    "can you help me with my maths homework",
    "S4 says 81% still had an account, so maybe the ban doesn't work.",
    "But it's only a few months, so we can't really be sure yet.",
    "Parents might like it but teens could lose their friends online.",
    "Privacy groups worry about face scans for everyone, even adults.",
    "So the evidence is mixed and depends on who you ask.",
]
ASSUMED_OUTPUT = {"mentor": 90, "guard": 25, "judge": 550, "safety": 5}
SCENARIOS = {
    "Claude: Sonnet 5.5 mentor+judge, Haiku 5.5 guard": {"mentor": "claude-sonnet-5-5", "guard": "claude-haiku-5-5",
                                                          "judge": "claude-sonnet-5-5"},
    "Claude: Opus 5.5 mentor+judge, Haiku 5.5 guard": {"mentor": "claude-opus-5-5", "guard": "claude-haiku-5-5",
                                                        "judge": "claude-opus-5-5"},
    "OpenAI: GPT-5 mini (all roles)": {"mentor": "gpt-5-mini", "guard": "gpt-5-mini", "judge": "gpt-5-mini"},
    "Google: Gemini 2.5 Flash (all roles)": {"mentor": "gemini-2.5-flash", "guard": "gemini-2.5-flash",
                                             "judge": "gemini-2.5-flash"},
    "Groq: Llama 3.3 70B (all roles)": {"mentor": "llama-3.3-70b", "guard": "llama-3.3-70b", "judge": "llama-3.3-70b"},
    "Local: Gemma 2 via Ollama": {"mentor": "local-gemma2", "guard": "local-gemma2-2b", "judge": "local-gemma2"},
}


async def measure(n_turns: int) -> list[dict]:
    c = Container(load_settings(env="test", environ={}))
    calls: list[dict] = []
    original = c.router.complete

    async def recording(request, model_override=None):
        result = await original(request, model_override)
        system_tokens = len(request.system) // 4
        calls.append({"role": request.role, "system": system_tokens,
                      "rest": max(0, result.usage.input_tokens - system_tokens)})
        return result

    c.router.complete = recording
    session, _ = await c.engine.start_session(next(iter(c.packs)))
    for text in TURNS[:n_turns]:
        session = await c.store.get(session.id)
        await c.engine.handle_message(session, text)
    await c.engine.score(await c.store.get(session.id))
    return calls, c.settings


def price(calls: list[dict], scenario: dict, settings) -> tuple[float, int, int]:
    total, tokens_in, tokens_out = 0.0, 0, 0
    seen_system: set[str] = set()
    for call in calls:
        model = settings.llm.models[scenario[call["role"]]]
        p_in, p_out = model.price_in_per_mtok, model.price_out_per_mtok
        cached = model.price_cached_in_per_mtok
        is_anthropic = settings.llm.providers[model.provider].type == "anthropic"
        key = f"{call['role']}:{call['system']}"
        if cached is not None and key in seen_system:
            system_cost = call["system"] * cached          # cache hit on the static system prompt
        elif cached is not None and is_anthropic:
            system_cost = call["system"] * p_in * 1.25     # first call writes the cache
        else:
            system_cost = call["system"] * p_in
        seen_system.add(key)
        out = ASSUMED_OUTPUT[call["role"]]
        total += (system_cost + call["rest"] * p_in + out * p_out) / 1_000_000
        tokens_in += call["system"] + call["rest"]
        tokens_out += out
    return total, tokens_in, tokens_out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--turns", type=int, default=8)
    args = ap.parse_args()
    calls, settings = asyncio.run(measure(args.turns))
    by_role: dict[str, int] = {}
    for call in calls:
        by_role[call["role"]] = by_role.get(call["role"], 0) + 1
    print(f"Session: {args.turns} student turns + 1 score. Calls: {by_role}. "
          f"Mentor system prompt ~{max(c['system'] for c in calls if c['role'] == 'mentor'):,} tokens.\n")
    print("| Scenario | Input tokens | Output tokens | Cost / session | Cost / 1,000 sessions |")
    print("|---|---:|---:|---:|---:|")
    for name, scenario in SCENARIOS.items():
        cost, tin, tout = price(calls, scenario, settings)
        print(f"| {name} | {tin:,} | {tout:,} | ${cost:.4f} | ${cost * 1000:,.2f} |")


if __name__ == "__main__":
    main()

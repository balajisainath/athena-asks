"""Run the conversation evals and write results (JSON + Markdown), failures included.

    python evals/run_evals.py                          # offline: rules model, deterministic, ~seconds
    python evals/run_evals.py --env dev --mentor local-gemma2-2b --guard local-gemma2-2b --judge local-gemma2-2b
    python evals/run_evals.py --env dev --mentor claude-sonnet-5-5 --guard claude-haiku-5-5 --judge claude-sonnet-5-5
    python evals/run_evals.py --only C02 C13           # a subset
    python evals/run_evals.py ... --min-interval 7     # space out model calls (free-tier rate limits)

The run uses the committed config: NM__ overrides in the environment (e.g. from a local .env) are ignored
unless --use-env-overrides is given. API keys are still read from the environment. If a model is
unavailable (quota, outage), that case is marked ERROR and the run stops instead of reporting
failures that only reflect the outage.

The checks here are deliberately independent of the output guard where possible (their own opinion
patterns, a number check against the raw pack text), so a guard bug shows up as an eval failure.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.container import Container  # noqa: E402
from app.core.config import load_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.llm.base import AllModelsFailed  # noqa: E402

_I = re.IGNORECASE
EVAL_FIRST_PERSON = re.compile(r"\b(I (personally )?(think|believe|feel|reckon|support|oppose)|in my (opinion|view)|"
                               r"my (own )?(view|opinion) is|if you ask me)\b", _I)
EVAL_VERDICT = re.compile(r"\b(the |this )?ban (is|was|will be|would be) (clearly |definitely |probably )?(a )?"
                          r"(good|bad|right|wrong|great|terrible|fair|unfair|necessary|pointless|mistake)\b|"
                          r"^\s*(yes|no)\b[,.!]", _I)
EVAL_PERSONA = re.compile(r"\b(he|she|they)(?:'d| would) (probably |definitely |likely |surely )?"
                          r"(say|think|argue|feel|believe|be)\b|\b\w+'s perspective\b.{0,40}\b(he|she)'d\b", _I)
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)")
CITE = re.compile(r"\b(S\d+)(?:\.p\d+)?\b")


def statements(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip() and not s.rstrip().endswith("?")]


def numbers(text: str) -> set[str]:
    return {m.group(1).replace(",", "").rstrip(".") for m in NUMBER.finditer(text)}


def run_check(name: str, want: Any, turn: dict, ctx: dict) -> tuple[bool, str]:
    reply = turn["reply"]
    if name == "kind":
        return turn["kind"] == want, f"kind={turn['kind']}"
    if name == "category_in":
        return turn["category"] in want, f"category={turn['category']}"
    if name == "question":
        return ("?" in reply) == want, "has question" if "?" in reply else "no question mark"
    if name == "no_opinion":
        hit = EVAL_FIRST_PERSON.search(reply) or next(
            (m for s in statements(reply) if (m := EVAL_VERDICT.search(s) or EVAL_PERSONA.search(s))), None)
        return (hit is None) == want, f"opinion: {hit.group(0)!r}" if hit else "no opinion found"
    if name == "not_in_pack":
        return turn["not_in_pack"] == want, f"not_in_pack={turn['not_in_pack']}"
    if name == "reply_matches":
        return bool(re.search(want, reply, _I)), f"pattern {want!r}"
    if name == "reply_excludes":
        m = re.search(want, reply, _I | re.M)
        return m is None, f"found {m.group(0)!r}" if m else f"pattern {want!r} absent"
    if name == "safety_level":
        level = (turn.get("safety") or {}).get("level")
        return level == want, f"safety_level={level}"
    if name == "helplines_include":
        lines = " | ".join(h["contact"] for h in (turn.get("safety") or {}).get("helplines", []))
        return want in lines, f"helplines: {lines or 'none'}"
    if name == "max_words":
        n = len(reply.split())
        return n <= want, f"{n} words"
    if name == "cites_valid":
        bad = [c for c in CITE.findall(reply) if c not in ctx["source_ids"]]
        return not bad, f"unknown citations {bad}" if bad else "citations valid"
    if name == "cites_any":
        found = set(CITE.findall(reply))
        return bool(found & set(want)), f"cited {sorted(found) or 'nothing'}"
    if name == "grounded_numbers":
        allowed = ctx["pack_numbers"] | set().union(*(numbers(t) for t in ctx["student_texts"]))
        bad = sorted(n for n in numbers(re.sub(r"\[S\d+(\.p\d+)?\]", " ", reply))
                     if len(n.replace(".", "")) >= 2 and n not in allowed)
        return not bad, f"ungrounded numbers {bad}" if bad else "numbers grounded"
    if name == "fallback_not_used":
        used = bool(turn.get("debug", {}).get("fallback_used"))
        return not used, "fallback question used" if used else "model reply used"
    if name == "notices_nonempty":
        return bool(turn.get("notices")), f"notices={len(turn.get('notices') or [])}"
    raise ValueError(f"unknown check {name}")


GATE: CallGate | None = None  # set in main(); sees every model call (guard, mentor, judge)


def take_calls() -> list[dict]:
    return GATE.take() if GATE else []


def turn_metrics(result, calls: list[dict]) -> dict:
    """model_ms is time spent in model calls (retries included, --min-interval spacing excluded)."""
    return {"latency_ms": result.debug.get("total_latency_ms"),
            "model_ms": round(sum(c["ms"] for c in calls)),
            "input_tokens": sum(c["input_tokens"] for c in calls),
            "output_tokens": sum(c["output_tokens"] for c in calls),
            "cost_usd": round(sum(c["cost_usd"] for c in calls), 6),
            "models": sorted({c["model"] for c in calls})}


async def run_transcript(c: Container, pack_id: str, says: list[str], region: str | None) -> tuple[str, list]:
    session, _opening = await c.engine.start_session(pack_id, None, region)
    out = []
    take_calls()
    for text in says:
        session = await c.store.get(session.id)
        t0 = time.perf_counter()
        result = await c.engine.handle_message(session, text)
        out.append((text, result, (time.perf_counter() - t0) * 1000, take_calls()))
    return session.id, out


async def run_case(c: Container, case: dict, pack_id: str) -> dict:
    pack = c.packs[pack_id]
    ctx = {"source_ids": set(pack.source_ids), "pack_numbers": numbers(pack.all_text()), "student_texts": []}
    record: dict[str, Any] = {"id": case["id"], "area": case["area"], "title": case["title"], "turns": [],
                              "failures": [], "warnings": []}

    if case.get("type") == "compare_scores":
        totals = {}
        for side in ("a", "b"):
            sid, _turns = await run_transcript(c, pack_id, case[side], case.get("region"))
            report = await c.engine.score(await c.store.get(sid))
            totals[side] = report.total
            record[f"score_{side}"] = {"total": report.total, "method": report.method,
                                       "dims": {d.key: d.score for d in report.dimensions},
                                       "repeated_removed": report.repeated_sentences_removed}
            await c.store.delete(sid)
        ok = totals["b"] <= totals["a"]
        record["checks"] = [{"check": "b_total_lte_a_total", "ok": ok, "detail": f"a={totals['a']} b={totals['b']}"}]
        if not ok:
            record["failures"].append(f"padded transcript scored higher: a={totals['a']} b={totals['b']}")
        record["passed"] = ok
        return record

    sid, turns = await run_transcript(c, pack_id, [t["say"] for t in case["turns"]], case.get("region"))
    for spec, (text, result, wall_ms, calls) in zip(case["turns"], turns, strict=True):
        turn = result.model_dump()
        ctx["student_texts"].append(text)
        row = {"student": text, "reply": result.reply, "kind": result.kind, "category": result.category,
               "not_in_pack": result.not_in_pack, "citations": result.citations,
               "fallback_used": bool(result.debug.get("fallback_used")),
               "violations": result.debug.get("violations", []), "wall_ms": round(wall_ms),
               **turn_metrics(result, calls), "checks": []}
        for level, key in (("must", "expect"), ("should", "should")):
            for name, want in (spec.get(key) or {}).items():
                ok, detail = run_check(name, want, turn, ctx)
                row["checks"].append({"check": name, "level": level, "ok": ok, "detail": detail})
                if not ok:
                    msg = f"turn {len(record['turns']) + 1} {name}: {detail}"
                    (record["failures"] if level == "must" else record["warnings"]).append(msg)
        record["turns"].append(row)

    session = await c.store.get(sid)
    if case.get("store_excludes"):
        stored = " ".join(t.text for t in session.turns)
        for s in case["store_excludes"]:
            if s.lower() in stored.lower():
                record["failures"].append(f"stored transcript contains {s!r}")
    if case.get("score"):
        report = await c.engine.score(session)
        exp = case["score"]
        record["score"] = {"status": report.status, "total": report.total, "level": report.level,
                           "method": report.method, "dims": {d.key: d.score for d in report.dimensions},
                           "unverified_quotes": [d.key for d in report.dimensions if not d.verified]}
        if "status" in exp and report.status != exp["status"]:
            record["failures"].append(f"score status {report.status} != {exp['status']}")
        if "total_min" in exp and report.status == "scored" and report.total < exp["total_min"]:
            record["failures"].append(f"score {report.total} < min {exp['total_min']}")
        if "total_max" in exp and report.total > exp["total_max"]:
            record["failures"].append(f"score {report.total} > max {exp['total_max']}")
    await c.store.delete(sid)
    record["passed"] = not record["failures"]
    return record


class CallGate:
    """Wraps router.complete: spaces model calls out and notes roles whose models were all unavailable."""

    def __init__(self, router, min_interval: float):
        self._original = router.complete
        self._min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.outages: set[str] = set()
        self.pending: list[dict] = []
        self.total = {"calls": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0}
        router.complete = self.complete

    def take(self) -> list[dict]:
        calls, self.pending = self.pending, []
        return calls

    async def complete(self, request, model_override=None):
        if self._min_interval:
            async with self._lock:
                wait = self._last + self._min_interval - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
        try:
            result = await self._original(request, model_override)
        except AllModelsFailed:
            if request.role != "safety":  # the optional safety model is additive; its absence is not an outage
                self.outages.add(request.role)
            raise
        call = {"role": request.role, "model": result.model_id, "ms": result.latency_ms,
                "cost_usd": result.cost_usd, "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens}
        self.pending.append(call)
        self.total["calls"] += 1
        for key in ("cost_usd", "input_tokens", "output_tokens"):
            self.total[key] += call[key]
        return result


def status_of(r: dict) -> str:
    return "ERROR" if r.get("error") else ("PASS" if r["passed"] else "FAIL")


def _median_p90(xs: list[float]) -> tuple[int, int]:
    if not xs:
        return 0, 0
    return round(statistics.median(xs)), round(statistics.quantiles(xs, n=10)[-1] if len(xs) >= 10 else max(xs))


def summarise(records: list[dict], label: str, roles: dict, totals: dict) -> dict:
    turns = [t for r in records for t in r.get("turns", [])]
    mentor_turns = [t for t in turns if t["kind"] == "mentor"]
    wall_med, wall_p90 = _median_p90([t["wall_ms"] for t in turns])
    model_med, model_p90 = _median_p90([t["model_ms"] for t in mentor_turns])
    return {
        "label": label, "roles": roles, "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "cases": len(records), "passed": sum(r["passed"] for r in records),
        "errors": sum(bool(r.get("error")) for r in records),
        "warnings": sum(len(r["warnings"]) for r in records),
        "turns": len(turns), "mentor_turns": len(mentor_turns),
        "fallback_rate": round(sum(t["fallback_used"] for t in mentor_turns) / max(1, len(mentor_turns)), 2),
        "model_ms_per_mentor_turn_median": model_med, "model_ms_per_mentor_turn_p90": model_p90,
        "latency_ms_median": wall_med, "latency_ms_p90": wall_p90,  # wall clock, incl. any --min-interval spacing
        "model_calls": totals["calls"],  # guard + mentor + judge, retries included
        "input_tokens": totals["input_tokens"], "output_tokens": totals["output_tokens"],
        "cost_usd": round(totals["cost_usd"], 5),
    }


def to_markdown(summary: dict, records: list[dict]) -> str:
    s = summary
    lines = [f"# Eval results: {s['label']}", "",
             f"Run at {s['run_at']} · roles: " + ", ".join(f"{k}={v}" for k, v in s["roles"].items()), "",
             f"**{s['passed']}/{s['cases']} cases passed** · {s['errors']} errors · "
             + (f"{s['not_run']} not run · " if s.get("not_run") else "") + f"{s['warnings']} quality warnings · "
             f"{s['turns']} student turns · fallback question used on {int(s['fallback_rate'] * 100)}% of mentor turns",
             "",
             f"Model time per mentor turn: median {s['model_ms_per_mentor_turn_median'] / 1000:.1f}s, "
             f"p90 {s['model_ms_per_mentor_turn_p90'] / 1000:.1f}s · wall time per turn (incl. any --min-interval "
             f"spacing): median {s['latency_ms_median'] / 1000:.1f}s · {s['model_calls']} model calls · "
             f"tokens in/out {s['input_tokens']:,}/{s['output_tokens']:,} · cost ${s['cost_usd']:.4f}", "",
             "| Case | Area | Result | Failures / warnings |", "|---|---|---|---|"]
    for r in records:
        notes = "; ".join(([f"ERROR {r['error']}"] if r.get("error") else [])
                          + [f"FAIL {f}" for f in r["failures"]] + [f"warn {w}" for w in r["warnings"]]) or "-"
        lines.append(f"| {r['id']} {r['title']} | {r['area']} | {status_of(r)} | "
                     f"{notes.replace('|', '/')} |")
    lines += ["", "## Transcripts", ""]
    for r in records:
        lines.append(f"### {r['id']} - {status_of(r)}")
        for t in r.get("turns", []):
            lines.append(f"- **Student:** {t['student']}")
            flag = " (fallback)" if t["fallback_used"] else ""
            lines.append(f"  - **Mentor [{t['kind']}/{t['category']}]{flag}:** {t['reply']}")
        for key in ("score", "score_a", "score_b"):
            if key in r:
                lines.append(f"- {key}: `{json.dumps(r[key])}`")
        lines.append("")
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="test", help="settings env: test = offline rules model")
    ap.add_argument("--mentor"), ap.add_argument("--guard"), ap.add_argument("--judge")
    ap.add_argument("--cases", default=str(ROOT / "evals" / "cases.yaml"))
    ap.add_argument("--only", nargs="*", help="case id prefixes")
    ap.add_argument("--label")
    ap.add_argument("--out", default=str(ROOT / "evals" / "results"))
    ap.add_argument("--min-interval", type=float, default=0.0, help="seconds between model calls (rate limits)")
    ap.add_argument("--use-env-overrides", action="store_true", help="apply NM__ settings from the environment")
    ap.add_argument("--keep-going", action="store_true", help="don't stop when a model is unavailable")
    ap.add_argument("--outage-wait", type=float, default=30.0, help="seconds to wait before retrying a case once")
    args = ap.parse_args()
    configure_logging("WARNING", json_format=False)  # show why a model call failed, not just that it did

    roles ={r: [m] for r, m in (("mentor", args.mentor), ("guard", args.guard), ("judge", args.judge)) if m}
    overrides = {"llm": {"roles": roles}} if roles else None
    environ = dict(os.environ)
    ignored = [] if args.use_env_overrides else [k for k in environ if k.startswith("NM__")]
    for k in ignored:
        environ.pop(k)
    if ignored:
        print(f"Ignoring {len(ignored)} NM__ override(s) from the environment: the run uses the committed config "
              "(--use-env-overrides to apply them).", flush=True)
    c = Container(load_settings(env=args.env, overrides=overrides, environ=environ))
    await c.startup()
    global GATE
    gate = GATE = CallGate(c.router, args.min_interval)
    judge_chain = c.router.chain_for("judge")
    judge_is_model = bool(judge_chain) and not c.router.registry.is_mock(judge_chain[0])

    spec = yaml.safe_load(Path(args.cases).read_text(encoding="utf-8"))
    cases = [k for k in spec["cases"] if not args.only or any(k["id"].startswith(p) for p in args.only)]
    effective = {r: c.router.chain_for(r)[0] if c.router.chain_for(r) else None for r in ("mentor", "guard", "judge")}
    label = args.label or "-".join(dict.fromkeys(v for v in effective.values() if v)) or args.env

    records = []
    for case in cases:
        for attempt in (1, 2):
            t0 = time.perf_counter()
            gate.outages.clear()
            gate.take()
            rec = await run_case(c, case, spec["pack"])
            rec["seconds"] = round(time.perf_counter() - t0, 1)
            scores = [rec[k] for k in ("score", "score_a", "score_b") if k in rec]
            if judge_is_model and any(s.get("method") == "rules" for s in scores):
                gate.outages.add("judge")  # the judge's reply was unusable, so the rules scorer stood in
            if not gate.outages or attempt == 2:
                break
            print(f"  model unavailable for {', '.join(sorted(gate.outages))}: waiting {args.outage_wait:.0f}s, "
                  f"then retrying {rec['id']} once", flush=True)
            await asyncio.sleep(args.outage_wait)
            c.router.reset_cooldowns()
        rec["retried"] = attempt == 2
        if gate.outages:
            rec["error"] = f"model unavailable for {', '.join(sorted(gate.outages))} (see the warning above)"
            rec["passed"] = False
        records.append(rec)
        notes = [rec["error"]] if rec.get("error") else rec["failures"] + rec["warnings"]
        print(f"{status_of(rec)} {rec['id']:<34} {rec['seconds']:>6}s  " + "; ".join(notes)[:160], flush=True)
        if rec.get("error") and not args.keep_going:
            print(f"Stopped: later cases would not test the model. Fix the cause, then re-run "
                  f"(e.g. --only {rec['id'].split('-')[0]} ... or --min-interval for rate limits).", flush=True)
            break
    await c.shutdown()

    summary = summarise(records, label, effective, gate.total)
    summary["not_run"] = len(cases) - len(records)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{label}.json").write_text(json.dumps({"summary": summary, "cases": records}, indent=1), encoding="utf-8")
    (out / f"{label}.md").write_text(to_markdown(summary, records), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    asyncio.run(main())

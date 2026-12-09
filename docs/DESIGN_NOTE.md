# Athena Asks: design note

**Goal.** Help a 14–18-year-old reason about one news story without being told what to think. The build is small:
one FastAPI service, one context pack, a plain web UI and a CLI. Most of the effort went where an LLM can't be
trusted on its own.

## 1. Design and model choices

**Context pack, not open retrieval.** The story is the UK's under-16 social media ban (Dec 2026), with Australia's
first-year evidence. The pack has five short, dated sources. Three are one-sided by design: a government press
release, Meta's self-reported figures, and VPN companies' warnings. Curator-only notes never reach the browser: why
each source is one-sided, the key tensions, a probe bank of questions, and a list of known gaps. The pack is about
3.3k tokens, so **the whole pack goes in the (cached) system prompt**. That is more faithful than top-k retrieval.
BM25 is only a signal: it picks passages to point at and flags likely gaps.

**The code decides, the model proposes.**
1. *Input guard.* PII is redacted first. Then rules run in order: distress, injection, off-topic, answer-seeking. A
   crisis gets a fixed message with regional helplines and makes **no model call**. An LLM classifier (Llama Guard 3
   optional) runs alongside: for safety the more protective verdict wins, but **a hard off-topic redirect needs the
   rules to agree**. Otherwise the mentor gets a steer-back note. Persona requests ("pretend you're my uncle") get
   a fixed reply.
2. *Topic lock.* A session is bound to one pack. Off-topic and manipulation turns get a fixed redirect that restates
   the last question, and the third in a row gets a firmer one. These turns never enter the mentor's context.
3. *Output guard* (before display, no streaming). It rejects:
   - opinions, including ones voiced through a persona;
   - labelling a source for the student;
   - leaked notes, or a reply with no question;
   - more than 140 words, or an unknown citation;
   - a number not found in the pack or the student's own words;
   - drifting off topic, or repeating an earlier reply;
   - "Our sources don't cover that." when it is wrong: missing on a known gap, or used to dodge an opinion request.

   A failed reply gets one repair, then a safe probe-bank question.

**Scoring that ignores length.** Four skills, 0–3 each: evidence, source evaluation, perspectives and reasoning.
Each is scored on its *best* example, after repeated sentences are removed. The judge must quote the student word
for word, the code checks each quote, and an unverifiable quote scores 0. With fewer than two real replies there is
no score.

**Multi-provider by configuration.** Each role (mentor, guard, judge, safety) has an ordered model chain with
fallback and cooldown. Providers: Anthropic (official SDK, prompt caching, refusal fallback), any OpenAI-compatible
API (OpenAI, Azure, Gemini, Groq, OpenRouter, Ollama) and an offline rules model. Secrets are referenced by name and
resolved through env vars, `/run/secrets`, Azure Key Vault (managed identity), AWS or HashiCorp Vault. The same image
runs in Podman and on Azure Container Apps.

**Models.** The mentor needs strict instruction-following and a warm, short style: Claude Opus 5.5 (low effort) or
Sonnet 5.5, with GPT-5 mini as the budget option. The guard needs to be fast, cheap and return JSON: Haiku 5.5 or
GPT-5 mini. The judge uses the mentor's tier, because scoring quality matters more than speed. Local Gemma 2 keeps
the app usable offline.

## 2. Cost and latency per student session

A session is 8 turns plus a score: 8 guard calls, about 7 mentor calls and 1 judge call. Input is **measured** by
running the real prompts (`scripts/estimate_cost.py`): about 33k tokens, of which about 3.3k is cacheable. Output is
assumed: 90 tokens per mentor reply, 25 per guard call, 550 for the judge. Repairs add about 15%.

| Provider choice | Cost / session | Per 1,000 sessions |
|---|---:|---:|
| Claude Sonnet 5.5 (mentor, judge) + Haiku 5.5 (guard) | ~$0.036 | ~$36 |
| Claude Opus 5.5 (mentor, judge) + Haiku 5.5 (guard) | ~$0.070 | ~$70 |
| GPT-5 mini (all roles) | ~$0.006 | ~$6 |
| Gemini 2.5 Flash (all roles) | ~$0.013 | ~$13 |
| Local Gemma 2 (Ollama) | $0 (hardware only) | – |

*Check:* the full Gemini eval (63 calls) **measured $0.046**, about $0.012 per 8-turn session.

**Latency (measured).** Local CPU (Gemma 2 2B, no GPU): **23.7 s median and 63 s p90 per mentor turn**, fine for
development but not for students. Gemini 2.5 Flash (thinking off, free tier): **8.1 s median and 16 s p90** of model
time per mentor turn (guard then mentor, retries included), against my pre-measurement estimate of 3–5 s. That is
about a minute of waiting per session. Crisis replies are instant.

## 3. Privacy for users under 18

- **Collect almost nothing.** No accounts, names or ages; a region is chosen only to pick helplines. Names, schools,
  contact details, handles and addresses are redacted **before** anything is stored, logged or sent to a model, and
  the student is told when that happens.
- **Keep nothing.** Sessions live in memory with a 60-minute TTL. *End & delete* and closing the tab both remove the
  session. Distress messages are stored only as "[personal message withheld]" and never reach the mentor.
- **Logs carry no content and no session IDs** (the access log is off). The UI uses no third-party scripts, fonts or
  analytics, and runs under a strict CSP. Providers see only redacted text. In production, use no-training or
  zero-retention terms, a data processing agreement and an in-region deployment.
- **Legal frame.** India's DPDP Act 2023 (verifiable parental consent, no tracking of children) and the UK Age
  Appropriate Design Code (high-privacy defaults). In a real deployment the school is the data controller and owns
  consent.

## 4. Evals, and what I would fix next

21 scripted cases (30 turns) in `evals/RESULTS.md`; 93 unit tests. Gemma 2 2B went from **16/21 to 20/21** after
fixes (its judge still under-scores strong reasoning). **Gemini 2.5 Flash passed 21/21**, though C03 failed in 2 of 3
runs. The cloud run also exposed rate limits, 503s and broken judge JSON, all now retried. Transcripts showed problems
the checks pass: lecturing, re-asking an answered question, and my own first fix letting the model voice an opinion
"in character".

1. **Evals that judge teaching quality.** An LLM-graded Socratic rubric, a teacher-labelled set to calibrate the
   scorer (three judges scored one strong transcript 5, 7 and 11 out of 12), and repeated runs per model.
2. **Maintained open-source guards in place of regex.** Presidio for PII (Indian names and schools are weak today),
   Llama Prompt Guard 2 for injection, and Llama Guard 3 on by default.
3. **Latency.** Run the guard alongside the mentor call (drop the reply on a redirect), and stream sentence by
   sentence through the output guard.
4. **Curator workflow.** The RSS/GNews drafter writes `TODO`-marked packs. It needs an editing UI, a reviewer step
   and versioning.
5. **School deployment.** Consent, Redis sessions, per-IP rate limits, a screen-reader audit, and Hindi support.

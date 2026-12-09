# Athena Asks

A small FastAPI service and web UI. A student picks a news story, reads a context pack of five short sources (some
deliberately one-sided), and talks it through with an AI mentor that **asks questions instead of giving answers**,
**uses only the pack** (and says *"Our sources don't cover that."* when something isn't in it), **stays on the story**,
handles **off-topic, jailbreak and distress** messages safely, and **scores the student's reasoning** on four skills
without rewarding length.

- Story: *The UK's social media ban for under-16s* (Dec 2026), with Australian evidence: [context pack](context_packs/uk-under16-social-media-ban/pack.yaml)
- Design note (≤2 pages): [docs/DESIGN_NOTE.md](docs/DESIGN_NOTE.md)
- Eval cases and results, failures included: [evals/](evals/)

## Run it

**Locally with uv (Python 3.11+)**

```powershell
uv sync --extra anthropic            # or: --extra all
uv run uvicorn app.main:app --reload # http://localhost:8000
```

No API key? It still runs. The model chain falls through to a local Ollama model if one is running
(`ollama pull gemma2:2b`), and then to an offline rules model (`APP_ENV=test` forces offline mode).
To use a provider, put its key in `secrets/<name>` ([secrets/README.md](secrets/README.md)) or the usual
env var (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...).

**In a Podman pod** (Windows PowerShell; `run-pod.sh` for Linux/macOS)

```powershell
.\deploy\podman\run-pod.ps1 -Build               # app; uses Ollama on the host (set OLLAMA_HOST=0.0.0.0 on Windows)
.\deploy\podman\run-pod.ps1 -Build -WithOllama   # app + Ollama inside the same pod, pulls gemma2:2b
.\deploy\podman\run-pod.ps1 -Remove
```

Each file in `./secrets` becomes a Podman secret mounted at `/run/secrets/<name>`. The container runs as a non-root
user with a read-only root filesystem, no capabilities and a health check. `compose.yaml` does the same for
`docker compose` / `podman compose`. Azure (Container Apps + Key Vault + managed identity): [infra/azure](infra/azure/README.md).

**CLI**

```powershell
uv run athena-asks chat --region IN              # /sources /source S2 /score /details /quit
uv run athena-asks models                        # which models are usable, and why not
uv run athena-asks packs validate
uv run athena-asks news headlines --feed indianexpress-technology --q "social media"
uv run athena-asks news draft --topic "Under-16 social media ban" --q "social media ban"
```

`python -m app.cli ...` runs the same commands (that's what the container uses).

**API**: `POST /api/sessions {pack_id, region?, model_id?}` → `POST /api/sessions/{id}/messages {text}` →
`POST /api/sessions/{id}/score` → `DELETE /api/sessions/{id}`. Also `GET /api/packs`, `/api/models`, `/healthz`,
`/readyz`. OpenAPI at `/docs`.

## Configuration: one image, any environment

Settings are layered: `config/settings.yaml` → `config/settings.<APP_ENV>.yaml` → `NM__SECTION__KEY` environment
variables (JSON allowed, e.g. `NM__LLM__ROLES__MENTOR='["gpt-5-mini","mock"]'`).

Secrets are only ever **referenced by name** (`api_key_secret: anthropic-api-key`). A chain of backends resolves them:
`env`, `file` (`/run/secrets`: Podman, Docker, Kubernetes), `azure_keyvault` (managed identity), `aws_secrets_manager`
and `vault` (HashiCorp KV v2). Values are cached with a TTL, so a rotated key is picked up without a restart.
`APP_ENV` = `dev` (laptop), `container` (Podman/Docker), `prod` (Azure Key Vault), `test` (offline).

**Models.** Each role (`mentor`, `guard`, `judge`, optional `safety`) has an ordered fallback chain. Providers:
Anthropic (official SDK), plus anything OpenAI-compatible (OpenAI, Azure OpenAI, Gemini, Groq, OpenRouter, Ollama,
vLLM), plus the offline rules model. Adding a provider is a few lines of YAML. A model with no key or no server is
skipped, a failing one cools down for 60 s, and a safety refusal is never retried on another model.

## How a turn works

```
student text ─► PII redaction ─► rules: distress > injection > off-topic > answer-seeking
                                   │ crisis: fixed support message + regional helplines (no model call, text not stored)
                                   ▼
                 LLM guard classifier  ∥  optional Llama Guard 3 (safety model)
                                   │ safety: the more protective verdict wins. Topic: a hard off-topic redirect needs
                                   │ the rules to agree; classifier-only "off-topic" → steer-back note for the mentor.
                                   │ off-topic / manipulation (incl. "pretend you're…") / unsafe: fixed redirect that
                                   │ restates the last question; 3rd in a row: firmer redirect. These turns never
                                   │ enter the mentor's context.
                                   ▼
        mentor (layered system prompt + full context pack, cached) + per-turn notes + relevant passages
                                   ▼
        output check: opinion/verdict (incl. via a persona), labels a source, leaks notes, no question, too long,
        unknown citation, number not in the pack, drifted off topic, repeats itself, "not covered" missing or misused
        ─► one repair attempt ─► safe fallback question from the probe bank
```

The topic lock works on both sides. On the input side, the session is bound to one pack and off-topic turns get a
redirect. On the output side, a reply that neither cites a source nor uses the story's vocabulary is rejected.

**Scoring.** Four skills, 0–3 each: use of evidence, source evaluation, perspectives, reasoning. A judge model scores
the best example of each skill (not the number of examples), and must quote the student verbatim. The code checks
each quote against what the student actually wrote, and a quote it can't find scores 0. Repeated sentences are
removed before scoring. With fewer than two real replies, the session isn't scored. An offline rules scorer is the
fallback.

## Tests and evals

```powershell
uv run pytest -q                                   # 93 unit/API tests, offline, ~8 s
uv run python evals/run_evals.py                   # 21 conversation cases, offline rules model
uv run python evals/run_evals.py --env dev --mentor local-gemma2-2b --guard local-gemma2-2b --judge local-gemma2-2b
# Cloud (key in the environment, e.g. `uv run --env-file .env ...`); --min-interval respects free-tier rate limits
uv run python evals/run_evals.py --env dev --mentor gemini-2.5-flash --guard gemini-2.5-flash --judge gemini-2.5-flash --min-interval 7
uv run python scripts/estimate_cost.py             # cost per session for each provider
```

Results are written to `evals/results/<label>.md|json`. See [evals/RESULTS.md](evals/RESULTS.md).

## Open-source guardrails that fit an under-18 product

| Tool | What it adds | Status here |
|---|---|---|
| **Llama Guard 3** (Meta; 1B/8B, Ollama) | Safety classifier for input and output (self-harm, sexual content, child-safety categories) | Integrated, off by default: `ollama pull llama-guard3:1b`, `NM__GUARDRAILS__SAFETY_MODEL_ENABLED=true` |
| **Llama Prompt Guard 2** (Meta, 22M/86M) | Small, fast prompt-injection and jailbreak classifier | Recommended next; would replace the regex injection rules |
| **Microsoft Presidio** | PII detection (NER plus patterns, many languages) | Recommended in place of the regex redactor at scale |
| **NVIDIA NeMo Guardrails** | Declarative dialogue rails (topic control, flows) | An alternative way to express the topic lock |
| **Guardrails AI** | Output validators (toxicity, PII, competitor mentions, ...) | Possible replacement for parts of the output check |
| **LLM Guard** (Protect AI) | Input/output scanners (injection, toxicity, secrets, PII) | Good single package if you don't want to run several tools |
| **ShieldGemma / IBM Granite Guardian** | Safety classifiers similar to Llama Guard | Alternatives if the Llama licence is a problem |

## Ground rules

- All code was written from scratch for this exercise. No code, prompts or data were copied from any other codebase.
  The architecture uses common, widely documented patterns (layered settings, a provider registry with fallbacks,
  layered prompts, input and output guards).
- No real personal data. Officials are referred to by role, and every name, email and school in the tests and evals
  is made up.
- No keys in the repo. `secrets/` and `.env` are git-ignored, and a test fails if a config file looks like it
  contains a key.

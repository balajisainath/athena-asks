# Local secrets (never committed)

One file per secret. The file name is the secret name, and the content is the value (a trailing newline is fine).
The same names are used everywhere: environment variables, `/run/secrets`, Azure Key Vault, AWS Secrets Manager and
HashiCorp Vault.

| File / secret name   | Used for                         | Env var fallback      |
|----------------------|----------------------------------|-----------------------|
| `anthropic-api-key`  | Claude models                    | `ANTHROPIC_API_KEY`   |
| `openai-api-key`     | OpenAI models                    | `OPENAI_API_KEY`      |
| `azure-openai-api-key` | Azure OpenAI                   | `AZURE_OPENAI_API_KEY`|
| `gemini-api-key`     | Google Gemini (OpenAI-compatible endpoint) | `GEMINI_API_KEY` |
| `groq-api-key`       | Groq                             | `GROQ_API_KEY`        |
| `openrouter-api-key` | OpenRouter                       | `OPENROUTER_API_KEY`  |
| `gnews-api-key`      | GNews headlines (curator tool)   | `GNEWS_API_KEY`       |
| `guardian-api-key`   | Guardian Open Platform (curator tool) | `GUARDIAN_API_KEY` |
| `admin-api-token`    | Enables the `/api/admin/*` curator endpoints | `ADMIN_API_TOKEN` |
| `redis-url`          | Redis session store              | `REDIS_URL`           |

Example (PowerShell): `Set-Content -NoNewline -Encoding ascii secrets\anthropic-api-key "sk-ant-..."`

You only need the keys for providers you list in `config/settings*.yaml` roles. With no keys at all the app still
runs: it uses a local Ollama model if one is running, or the offline rules model in dev.

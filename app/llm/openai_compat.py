"""One adapter for every OpenAI-compatible Chat Completions endpoint.

Covers OpenAI, Azure OpenAI (v1 API), Google Gemini (OpenAI compatibility
layer), Groq, OpenRouter, Mistral, DeepSeek, Together, and local servers
(Ollama, vLLM, LM Studio). Differences between them are configuration:
base URL, auth header, the max-tokens field name and extra body params.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from app.llm.base import LLMError, LLMProvider, LLMRefusal, LLMRequest, LLMResult, ModelSpec, Usage

# Temporary conditions (rate limited, overloaded, gateway hiccups): worth a short retry.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _retry_after(resp: httpx.Response, default: float) -> float:
    try:
        return min(float(resp.headers["retry-after"]), 20.0)
    except (KeyError, ValueError):
        return default


def _error_message(resp: httpx.Response) -> str:
    """One line from an error body: OpenAI-style {"error": {...}} or Gemini's [{"error": {...}}]."""
    try:
        data = resp.json()
        if isinstance(data, list) and data:
            data = data[0]
        err = data.get("error", data) if isinstance(data, dict) else {}
        text = err.get("message") if isinstance(err, dict) else str(err)
    except ValueError:
        text = None
    return " ".join(str(text or resp.text).split())[:200]


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str | None,
        auth_header: str = "Authorization",
        auth_scheme: str | None = "Bearer",
        extra_headers: dict[str, str] | None = None,
        timeout_seconds: float = 40,
        client: httpx.AsyncClient | None = None,
        max_retries: int = 2,
        retry_base_seconds: float = 1.5,
    ):
        self.name = name
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.base_url = base_url.rstrip("/")
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if api_key:
            headers[auth_header] = f"{auth_scheme} {api_key}" if auth_scheme else api_key
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds, headers=headers)
        if client is not None:
            self._client.headers.update(headers)

    async def complete(self, request: LLMRequest, model: ModelSpec) -> LLMResult:
        messages = [{"role": "system", "content": request.system}] if request.system else []
        messages += [{"role": m.role, "content": m.content} for m in request.messages]
        body: dict = {"model": model.model, "messages": messages, model.max_tokens_param: request.max_tokens}
        body.update(model.params)
        if request.json_mode and model.json_mode:
            body["response_format"] = {"type": "json_object"}

        started = time.perf_counter()
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            backoff = self.retry_base_seconds * 2**attempt
            try:
                resp = await self._client.post(f"{self.base_url}/chat/completions", json=body)
            except httpx.HTTPError as exc:
                if last:
                    raise LLMError(f"{self.name}: transport error {type(exc).__name__}") from exc
                await asyncio.sleep(backoff)
                continue
            if resp.status_code in RETRY_STATUS and not last:
                await asyncio.sleep(_retry_after(resp, backoff))
                continue
            break
        if resp.status_code >= 400:
            raise LLMError(f"{self.name}: HTTP {resp.status_code} {_error_message(resp)}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"{self.name}: response had no choices")
        choice = choices[0]
        if choice.get("finish_reason") == "content_filter":
            raise LLMRefusal(f"{self.name}: content filtered")
        text = (choice.get("message") or {}).get("content") or ""
        if not text.strip():
            raise LLMError(f"{self.name}: empty completion (finish_reason={choice.get('finish_reason')})")

        usage = data.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        # OpenAI counts reasoning tokens inside completion_tokens. Other servers (e.g. Gemini)
        # may leave thinking tokens out of it but still bill them; they then show up only in
        # total_tokens. Taking the larger figure never double counts and never under-counts.
        output = max(completion, int(usage.get("total_tokens") or 0) - prompt)
        return LLMResult(
            text=text.strip(),
            provider=self.name,
            usage=Usage(input_tokens=prompt, output_tokens=output, cached_input_tokens=int(cached)),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    async def probe(self) -> tuple[bool, set[str]]:
        """Reachability check for keyless local servers (e.g. Ollama) plus the model names they serve."""
        try:
            resp = await self._client.get(f"{self.base_url}/models", timeout=2.0)
        except httpx.HTTPError:
            return False, set()
        if resp.status_code >= 500:
            return False, set()
        try:
            names = {m.get("id", "") for m in resp.json().get("data", [])}
        except ValueError:
            names = set()
        return True, names

    async def aclose(self) -> None:
        await self._client.aclose()

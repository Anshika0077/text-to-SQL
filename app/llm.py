"""Sends prompts to the LLM over plain HTTP and returns its reply."""

import time
from dataclasses import dataclass

import httpx

from app.config import Settings, get_settings


class LLMError(Exception):
    pass


@dataclass
class LLMResponse:
    text: str
    latency_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None


class OpenAICompatibleClient:
    name = "openai"

    def __init__(self, settings: Settings):
        self.s = settings
        if not settings.llm_api_key:
            raise LLMError("LLM_API_KEY is not set. Add it to your .env file.")
        self.http = httpx.Client(timeout=60)

    def _post(self, url: str, headers: dict, body: dict) -> dict:
        last_error = ""
        for attempt in range(3):
            try:
                r = self.http.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                last_error = f"network error: {exc}"
            else:
                if r.status_code == 200:
                    return r.json()
                last_error = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (408, 429, 500, 502, 503, 504):
                    break                      # e.g. 401 wrong key: retrying won't help
            time.sleep(1.5 * (attempt + 1))    # wait 1.5s, then 3s, then 4.5s
        raise LLMError(f"LLM request failed ({last_error})")

    def complete(self, system: str, messages: list[dict]) -> LLMResponse:
        base = (self.s.llm_base_url or "https://api.openai.com/v1").rstrip("/")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.s.llm_api_key}"}
        body = {
            "model": self.s.llm_model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        start = time.perf_counter()
        data = self._post(f"{base}/chat/completions", headers, body)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise LLMError(f"Unexpected response: {str(data)[:300]}") from exc
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            latency_ms=(time.perf_counter() - start) * 1000,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )


def get_llm_client(settings: Settings | None = None) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(settings or get_settings())
"""One interface, two providers. Gemini (google-genai) default; Ollama (qwen3.x) local fallback.

qwen3.x are 'thinking' models: we disable thinking and strip any <think> block before JSON parse.
"""
import json
import re

import httpx
from loguru import logger

from .config import settings

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _extract_json(text: str) -> dict:
    text = _THINK_RE.sub("", text).strip()
    try:
        return json.loads(text)
    except Exception:
        # salvage the outermost {...}
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


class GeminiProvider:
    def __init__(self) -> None:
        from google import genai

        self.genai = genai
        self.client = genai.Client(api_key=settings.gemini_api_key)
        self.model = settings.gemini_model

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        r = self.client.models.generate_content(
            model=self.model,
            contents=user,
            config={
                "system_instruction": system,
                "response_mime_type": "application/json",
                "response_json_schema": schema,
                "temperature": 0,
            },
        )
        return _extract_json(r.text)


class OllamaProvider:
    def __init__(self) -> None:
        self.url = settings.ollama_url
        self.model = settings.ollama_model

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        body = {
            "model": self.model,
            "stream": False,
            "format": schema,
            "think": False,
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            r = httpx.post(f"{self.url}/api/chat", json=body, timeout=180)
            r.raise_for_status()
        except httpx.HTTPStatusError:
            body.pop("think", None)  # some models reject the think flag
            r = httpx.post(f"{self.url}/api/chat", json=body, timeout=180)
            r.raise_for_status()
        return _extract_json(r.json()["message"]["content"])


def get_provider():
    p = settings.llm_provider.lower()
    logger.info(f"LLM provider={p} model={settings.gemini_model if p == 'gemini' else settings.ollama_model}")
    return GeminiProvider() if p == "gemini" else OllamaProvider()

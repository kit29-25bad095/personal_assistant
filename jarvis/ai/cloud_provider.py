"""Cloud LLM provider implementation for OpenAI, Groq, and compatible endpoints."""

from __future__ import annotations

import logging
import time
from typing import Dict, List, Optional

import requests

from jarvis.ai.base import BaseLLMProvider, LLMResponse

logger = logging.getLogger("jarvis.ai.cloud_provider")


class OpenAICompatibleProvider(BaseLLMProvider):
    """Cloud provider compatible with OpenAI & Groq REST APIs."""

    def __init__(
        self,
        api_key: Optional[str],
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        provider_name: str = "openai",
        timeout_seconds: float = 15.0,
    ) -> None:
        self.api_key = api_key or ""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.provider_name = provider_name
        self.timeout_seconds = timeout_seconds

    def is_available(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def generate(
        self,
        prompt: str,
        system_prompt: str,
        history: List[Dict[str, str]],
        target_language: str = "en",
    ) -> LLMResponse:
        t0 = time.time()
        if not self.is_available():
            return LLMResponse(
                text="",
                provider_name=self.provider_name,
                model_name=self.model,
                success=False,
                error_message="API key not configured.",
                latency_seconds=0.0,
            )

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        messages = [{"role": "system", "content": system_prompt}]
        for item in history[-6:]:
            messages.append({"role": item.get("role", "user"), "content": item.get("content", "")})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.6,
        }

        try:
            url = f"{self.base_url}/chat/completions"
            resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout_seconds)
            if resp.status_code == 200:
                data = resp.json()
                choices = data.get("choices", [])
                if choices:
                    content = choices[0].get("message", {}).get("content", "").strip()
                    return LLMResponse(
                        text=content,
                        provider_name=self.provider_name,
                        model_name=self.model,
                        success=True,
                        latency_seconds=time.time() - t0,
                    )
            return LLMResponse(
                text="",
                provider_name=self.provider_name,
                model_name=self.model,
                success=False,
                error_message=f"HTTP {resp.status_code}: {resp.text}",
                latency_seconds=time.time() - t0,
            )
        except Exception as exc:
            logger.warning(f"Cloud provider {self.provider_name} request failed: {exc}")
            return LLMResponse(
                text="",
                provider_name=self.provider_name,
                model_name=self.model,
                success=False,
                error_message=str(exc),
                latency_seconds=time.time() - t0,
            )

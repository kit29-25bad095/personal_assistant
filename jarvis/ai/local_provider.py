"""Local offline rule-based and Ollama neural reasoning providers."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Dict, List

import requests

from jarvis.ai.base import BaseLLMProvider, LLMResponse
from jarvis.languages.registry import LanguageRegistry

logger = logging.getLogger("jarvis.ai.local_provider")


class LocalRuleBasedProvider(BaseLLMProvider):
    """100% Offline, deterministic reasoning engine with zero API key requirements."""

    GREETINGS: Dict[str, str] = {
        "en": "Good day, Sir. All subroutines online and operational. How may I assist you?",
        "ta": "வணக்கம்! ஜார்விஸ் தயார் நிலையில் உள்ளது. நான் உங்களுக்கு எவ்வாறு உதவட்டும்?",
        "hi": "नमस्ते! जार्विस तैयार है। मैं आपकी क्या सेवा कर सकता हूँ?",
        "te": "నమస్కారం! జార్విஸ் సిద్ధంగా ఉంది. నేను మీకు ఎలా సహాయపడగలను?",
        "ml": "നമസ്കാരം! ജാർവിസ് തയ്യാറാണ്. ഞാൻ എങ്ങനെ സഹായിക്കണം?",
        "kn": "ನಮಸ್ಕಾರ! ಜಾರ್ವಿಸ್ ಸಿದ್ಧವಾಗಿದೆ. ನಾನು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
        "de": "Guten Tag. Alle JARVIS-Subroutinen sind betriebsbereit. Wie kann ich Ihnen helfen?",
        "fr": "Bonjour. Tous les systèmes JARVIS sont opérationnels. Comment puis-je vous aider?",
        "es": "Hola. Todos los sistemas JARVIS están en línea. ¿En qué puedo ayudarte?",
        "ja": "こんにちは。ジャーヴィスの全システムが正常に稼働しています。ご用件をどうぞ。",
    }

    def is_available(self) -> bool:
        return True

    def generate(
        self,
        prompt: str,
        system_prompt: str,
        history: List[Dict[str, str]],
        target_language: str = "en",
    ) -> LLMResponse:
        t0 = time.time()
        lower = prompt.lower().strip()
        lang = target_language if target_language in self.GREETINGS else "en"

        # Check greetings (Latin and native script)
        if any(
            w in lower
            for w in (
                "hello", "hi", "hey", "vanakkam", "namaste", "konnichiwa",
                "guten", "bonjour", "hola",
                "வணக்கம்", "வாழ்க", "வணக்கங்கள்",
                "नमस्ते", "नमस्कार", "प्रणाम",
                "నమస్కారం", "నమస్తే",
                "നമസ്കാരം",
                "ನಮಸ್ಕಾರ",
                "こんにちは", "おはよう", "こんばんは",
            )
        ):
            return LLMResponse(
                text=self.GREETINGS.get(lang, self.GREETINGS["en"]),
                provider_name="rule_based",
                model_name="deterministic_offline",
                success=True,
                latency_seconds=time.time() - t0,
            )

        # Time query
        if any(w in lower for w in ("time", "நேரம்", "समय", "uhrzeit", "temps", "hora", "時間")):
            now = datetime.now().strftime("%I:%M %p")
            if lang == "ta":
                msg = f"தற்போதைய நேரம்: {now}."
            elif lang == "hi":
                msg = f"वर्तमान समय {now} है।"
            elif lang == "ja":
                msg = f"現在の時刻は {now} です。"
            else:
                msg = f"The current time is {now}, Sir."
            return LLMResponse(text=msg, provider_name="rule_based", model_name="time_clock", success=True, latency_seconds=time.time() - t0)

        # Date query
        if any(w in lower for w in ("date", "today", "தேதி", "तारीख", "datum", "fecha", "日付")):
            today = datetime.now().strftime("%A, %B %d, %Y")
            if lang == "ta":
                msg = f"இன்றைய தேதி: {today}."
            elif lang == "hi":
                msg = f"आज की तारीख {today} है।"
            else:
                msg = f"Today is {today}, Sir."
            return LLMResponse(text=msg, provider_name="rule_based", model_name="calendar", success=True, latency_seconds=time.time() - t0)

        # Identity query
        if any(w in lower for w in ("who are you", "who made you", "யார் நீ", "तुम कौन हो", "wer bist du")):
            msg = (
                "I am J.A.R.V.I.S., your multilingual personal AI assistant, "
                "operating directly on your Windows 11 system with local intelligence and persistent memory."
            )
            return LLMResponse(text=msg, provider_name="rule_based", model_name="identity", success=True, latency_seconds=time.time() - t0)

        # Default fallback acknowledgment
        if lang == "ta":
            msg = f"உங்கள் கட்டளை செயலாக்கப்பட்டது: '{prompt}'. கூடுதல் விவரங்களை வழங்கவும்."
        elif lang == "hi":
            msg = f"आपका निर्देश प्राप्त हुआ: '{prompt}'। कृपया कार्य स्पष्ट करें।"
        else:
            msg = f"Understood, Sir. I have processed your input: '{prompt}'. How else may I assist you?"

        return LLMResponse(text=msg, provider_name="rule_based", model_name="fallback", success=True, latency_seconds=time.time() - t0)


class OllamaProvider(BaseLLMProvider):
    """Local offline neural LLM provider using Ollama HTTP daemon."""

    def __init__(self, base_url: str = "http://localhost:11434", model: str = "qwen2.5:0.5b") -> None:
        self.base_url = base_url.rstrip("/")
        self.configured_model = model
        self.active_model = model

    def is_available(self) -> bool:
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=1.5)
            if resp.status_code == 200:
                data = resp.json()
                models = [m.get("name") for m in data.get("models", [])]
                if models:
                    # If configured model is in installed models, use it; otherwise use first installed model
                    if self.configured_model in models or f"{self.configured_model}:latest" in models:
                        self.active_model = self.configured_model
                    else:
                        self.active_model = models[0]
                return True
            return False
        except Exception:
            return False

    def generate(
        self,
        prompt: str,
        system_prompt: str,
        history: List[Dict[str, str]],
        target_language: str = "en",
    ) -> LLMResponse:
        t0 = time.time()
        # Ensure active model is determined
        if not self.is_available():
            return LLMResponse(
                text="",
                provider_name="ollama",
                model_name=self.active_model,
                success=False,
                error_message="Ollama daemon is unreachable.",
                latency_seconds=time.time() - t0,
            )

        messages = [{"role": "system", "content": system_prompt}]
        for item in history[-6:]:
            messages.append({"role": item.get("role", "user"), "content": item.get("content", "")})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.active_model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.5},
        }

        try:
            resp = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=20.0)
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("message", {}).get("content", "").strip()
                return LLMResponse(
                    text=content,
                    provider_name="ollama",
                    model_name=self.active_model,
                    success=True,
                    latency_seconds=time.time() - t0,
                )
            return LLMResponse(
                text="",
                provider_name="ollama",
                model_name=self.active_model,
                success=False,
                error_message=f"HTTP {resp.status_code}: {resp.text}",
                latency_seconds=time.time() - t0,
            )
        except Exception as exc:
            return LLMResponse(
                text="",
                provider_name="ollama",
                model_name=self.active_model,
                success=False,
                error_message=str(exc),
                latency_seconds=time.time() - t0,
            )

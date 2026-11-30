"""Multilingual Text-to-Speech synthesis with prompt interruption and sentence boundary streaming."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from jarvis.languages.registry import LanguageRegistry

logger = logging.getLogger("jarvis.voice.speech_synthesis")


class SpeechSynthesizer:
    """Non-blocking multilingual speech synthesis manager with prompt interruption."""

    def __init__(
        self,
        engine_type: str = "local",
        rate: int = 185,
        volume: float = 1.0,
        on_speaking_start: Optional[Callable[[], None]] = None,
        on_interrupted: Optional[Callable[[], None]] = None,
    ) -> None:
        self.engine_type = engine_type.lower()
        self.rate = rate
        self.volume = volume
        self.on_speaking_start = on_speaking_start
        self.on_interrupted = on_interrupted

        self._lock = threading.Lock()
        self._is_speaking = False
        self._interrupt_event = threading.Event()
        self._current_process: Optional[subprocess.Popen] = None
        self._worker_thread: Optional[threading.Thread] = None

        self._pyttsx3_engine = None
        self._init_local_engine()

    @property
    def is_speaking(self) -> bool:
        return self._is_speaking

    def set_on_interrupted_callback(self, callback: Optional[Callable[[], None]]) -> None:
        """Register callback invoked when speech is stopped prematurely."""
        self.on_interrupted = callback

    def _init_local_engine(self) -> None:
        if self.engine_type == "local":
            try:
                import pyttsx3
                self._pyttsx3_engine = pyttsx3.init()
                self._pyttsx3_engine.setProperty("rate", self.rate)
                self._pyttsx3_engine.setProperty("volume", self.volume)
            except Exception as exc:
                logger.debug(f"pyttsx3 initialization note: {exc}")

    def stop_speaking(self) -> bool:
        """Promptly halt active speech playback without canceling consequential agent tasks."""
        self._interrupt_event.set()
        stopped = False

        with self._lock:
            # 1. Halt pyttsx3
            if self._pyttsx3_engine:
                try:
                    self._pyttsx3_engine.stop()
                    stopped = True
                except Exception:
                    pass

            # 2. Terminate SAPI subprocess if running
            if self._current_process and self._current_process.poll() is None:
                try:
                    self._current_process.terminate()
                    stopped = True
                except Exception:
                    pass
                self._current_process = None

            was_speaking = self._is_speaking
            self._is_speaking = False

        if was_speaking and self.on_interrupted:
            try:
                self.on_interrupted()
            except Exception as cb_exc:
                logger.debug(f"Interrupt callback note: {cb_exc}")

        logger.info("Speech synthesis output interrupted/silenced.")
        return stopped

    def speak(
        self,
        text: str,
        language: str = "en",
        async_mode: bool = True,
        on_finish: Optional[Callable[[], None]] = None,
    ) -> None:
        """Speak response text in target language with interruption safety."""
        clean = (text or "").strip()
        if not clean:
            if on_finish:
                on_finish()
            return

        # Stop any stale speech before beginning new response
        self.stop_speaking()
        self._interrupt_event.clear()

        if async_mode:
            self._worker_thread = threading.Thread(
                target=self._synthesize_worker,
                args=(clean, language, on_finish),
                daemon=True,
            )
            self._worker_thread.start()
        else:
            self._synthesize_worker(clean, language, on_finish)

    @staticmethod
    def split_into_sentences(text: str) -> List[str]:
        """Split text into sentence chunks to support fine-grained prompt interruption."""
        # Split on sentence terminals while keeping punctuation
        raw_parts = re.split(r"(?<=[.!?\n])\s+", text)
        sentences = [p.strip() for p in raw_parts if p.strip()]
        return sentences if sentences else [text]

    def _synthesize_worker(
        self,
        text: str,
        language: str,
        on_finish: Optional[Callable[[], None]] = None,
    ) -> None:
        with self._lock:
            self._is_speaking = True

        if self.on_speaking_start:
            try:
                self.on_speaking_start()
            except Exception:
                pass

        interrupted = False
        try:
            sentences = self.split_into_sentences(text)
            for sentence in sentences:
                if self._interrupt_event.is_set():
                    interrupted = True
                    break

                self._speak_sentence(sentence, language)

                if self._interrupt_event.is_set():
                    interrupted = True
                    break
        except Exception as exc:
            logger.error(f"Speech synthesis error: {exc}")
        finally:
            with self._lock:
                self._is_speaking = False

            if on_finish and not interrupted:
                try:
                    on_finish()
                except Exception as exc:
                    logger.debug(f"TTS on_finish error: {exc}")

    def _speak_sentence(self, sentence: str, language: str) -> None:
        """Speak an individual sentence chunk using local engine or PowerShell fallback."""
        if self._interrupt_event.is_set() or not sentence:
            return

        lang_info = LanguageRegistry.get_or_fallback(language)

        if self._pyttsx3_engine:
            try:
                voices = self._pyttsx3_engine.getProperty("voices") or []
                matched_id = None
                for v in voices:
                    v_name = v.name.lower()
                    if any(kw in v_name for kw in lang_info.local_voice_keywords):
                        matched_id = v.id
                        break
                if matched_id:
                    self._pyttsx3_engine.setProperty("voice", matched_id)

                self._pyttsx3_engine.say(sentence)
                self._pyttsx3_engine.runAndWait()
                return
            except Exception as exc:
                logger.debug(f"pyttsx3 speak chunk note: {exc}")

        # Windows SAPI PowerShell fallback with interruptible subprocess
        if os.name == "nt" and not self._interrupt_event.is_set():
            try:
                escaped = sentence.replace("'", "''").replace('"', '`"')
                cmd = [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Rate = {int((self.rate - 150)/10)}; $s.Speak(\'{escaped}\');',
                ]
                with self._lock:
                    if self._interrupt_event.is_set():
                        return
                    self._current_process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

                self._current_process.wait()
            except Exception as exc:
                logger.debug(f"SAPI speak chunk note: {exc}")
            finally:
                with self._lock:
                    self._current_process = None

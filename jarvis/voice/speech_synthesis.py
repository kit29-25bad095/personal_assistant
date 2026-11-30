"""Multilingual Text-to-Speech synthesis supporting Local and Edge-TTS engines."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
from pathlib import Path
from typing import Callable, Dict, Optional

from jarvis.languages.registry import LanguageRegistry

logger = logging.getLogger("jarvis.voice.speech_synthesis")


class SpeechSynthesizer:
    """Non-blocking multilingual speech synthesis manager with interrupt controls."""

    def __init__(
        self,
        engine_type: str = "local",
        rate: int = 185,
        volume: float = 1.0,
    ) -> None:
        self.engine_type = engine_type.lower()
        self.rate = rate
        self.volume = volume
        self._lock = threading.Lock()
        self._is_speaking = False
        self._interrupt_event = threading.Event()
        self._pyttsx3_engine = None
        self._init_local_engine()

    @property
    def is_speaking(self) -> bool:
        return self._is_speaking

    def _init_local_engine(self) -> None:
        if self.engine_type == "local":
            try:
                import pyttsx3
                self._pyttsx3_engine = pyttsx3.init()
                self._pyttsx3_engine.setProperty("rate", self.rate)
                self._pyttsx3_engine.setProperty("volume", self.volume)
            except Exception as exc:
                logger.debug(f"pyttsx3 initialization note: {exc}")

    def stop_speaking(self) -> None:
        """Interrupt and halt any currently running speech output."""
        self._interrupt_event.set()
        if self._pyttsx3_engine:
            try:
                self._pyttsx3_engine.stop()
            except Exception:
                pass
        self._is_speaking = False

    def speak(
        self,
        text: str,
        language: str = "en",
        async_mode: bool = True,
        on_finish: Optional[Callable[[], None]] = None,
    ) -> None:
        """Speak response text in target language outside the UI thread."""
        if not text or not text.strip():
            if on_finish:
                on_finish()
            return

        self._interrupt_event.clear()

        if async_mode:
            t = threading.Thread(
                target=self._synthesize_worker,
                args=(text.strip(), language, on_finish),
                daemon=True,
            )
            t.start()
        else:
            self._synthesize_worker(text.strip(), language, on_finish)

    def _synthesize_worker(
        self,
        text: str,
        language: str,
        on_finish: Optional[Callable[[], None]] = None,
    ) -> None:
        with self._lock:
            self._is_speaking = True
            try:
                if self._interrupt_event.is_set():
                    return

                if self.engine_type == "edge_tts":
                    success = self._speak_edge_tts(text, language)
                    if not success and not self._interrupt_event.is_set():
                        self._speak_local(text, language)
                else:
                    self._speak_local(text, language)
            except Exception as exc:
                logger.error(f"Speech synthesis error: {exc}")
            finally:
                self._is_speaking = False
                if on_finish and not self._interrupt_event.is_set():
                    try:
                        on_finish()
                    except Exception as exc:
                        logger.debug(f"TTS callback error: {exc}")

    def _speak_local(self, text: str, language: str) -> None:
        """Speak via local pyttsx3 or Windows SAPI."""
        lang_info = LanguageRegistry.get_or_fallback(language)

        if self._pyttsx3_engine:
            try:
                # Attempt to find installed voice matching language
                voices = self._pyttsx3_engine.getProperty("voices") or []
                matched_id = None
                for v in voices:
                    v_name = v.name.lower()
                    if any(kw in v_name for kw in lang_info.local_voice_keywords):
                        matched_id = v.id
                        break
                if matched_id:
                    self._pyttsx3_engine.setProperty("voice", matched_id)

                self._pyttsx3_engine.say(text)
                self._pyttsx3_engine.runAndWait()
                return
            except Exception as exc:
                logger.debug(f"pyttsx3 speak failed: {exc}")

        # Windows SAPI PowerShell fallback
        if os.name == "nt" and not self._interrupt_event.is_set():
            try:
                escaped = text.replace("'", "''").replace('"', '`"')
                single_line = " ".join(escaped.split())[:400]
                ps_cmd = (
                    f"Add-Type -AssemblyName System.Speech; "
                    f"$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$synth.Rate = {min(max(int((self.rate - 150) / 20), -10), 10)}; "
                    f"$synth.Speak('{single_line}')"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
            except Exception as exc:
                logger.debug(f"Windows SAPI speech error: {exc}")

    def _speak_edge_tts(self, text: str, language: str) -> bool:
        """Synthesize neural audio via Microsoft Edge-TTS."""
        try:
            import edge_tts

            lang_info = LanguageRegistry.get_or_fallback(language)
            voice = lang_info.edge_tts_voice or "en-US-ChristopherNeural"

            tmp_dir = Path("data/temp")
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_file = tmp_dir / f"jarvis_tts_{os.getpid()}_{threading.get_ident()}.mp3"

            async def _run() -> None:
                communicate = edge_tts.Communicate(text, voice)
                await communicate.save(str(tmp_file))

            asyncio.run(_run())

            if tmp_file.exists() and not self._interrupt_event.is_set():
                self._play_file(tmp_file)
                try:
                    tmp_file.unlink()
                except OSError:
                    pass
                return True
        except Exception as exc:
            logger.debug(f"Edge-TTS playback error: {exc}")
        return False

    def _play_file(self, path: Path) -> None:
        """Play sound file on Windows."""
        if os.name == "nt":
            try:
                ps_cmd = (
                    f"$player = New-Object System.Media.SoundPlayer('{path}'); "
                    f"$player.PlaySync()"
                )
                subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, timeout=15)
            except Exception:
                pass

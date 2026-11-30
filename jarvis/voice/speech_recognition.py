"""Speech Recognition using Faster-Whisper with CPU/GPU selection and cloud fallback."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from jarvis.voice.language_detection import DetectionResult, LanguageDetectionService

logger = logging.getLogger("jarvis.voice.speech_recognition")


@dataclass
class STTResult:
    """Outcome of audio transcription."""

    text: str
    detected_language: str
    confidence: float
    is_code_switched: bool
    secondary_language: Optional[str]
    latency_seconds: float
    raw_whisper_language: Optional[str] = None
    is_cloud: bool = False
    error: Optional[str] = None


class SpeechRecognizer:
    """Faster-Whisper Multilingual Speech Recognition Engine."""

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cpu",
        compute_type: str = "int8",
        beam_size: int = 5,
        detector: Optional[LanguageDetectionService] = None,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self.detector = detector or LanguageDetectionService()
        self._model = None
        self._lock = threading.Lock()
        self._is_available = self._check_availability()

    @property
    def is_available(self) -> bool:
        return self._is_available

    def _check_availability(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
            return True
        except ImportError:
            return False

    def load_model(self) -> bool:
        """Lazily load Faster-Whisper weights, reusing single instance."""
        if not self._is_available:
            return False

        if self._model is not None:
            return True

        with self._lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                    logger.info(
                        f"Initializing Faster-Whisper [{self.model_size}] on {self.device.upper()} ({self.compute_type})..."
                    )
                    self._model = WhisperModel(
                        self.model_size,
                        device=self.device,
                        compute_type=self.compute_type,
                    )
                    logger.info("Faster-Whisper model ready.")
                    return True
                except Exception as exc:
                    logger.error(f"Failed to load Faster-Whisper model: {exc}")
                    return False
        return True

    def transcribe_file(
        self,
        audio_path: str | Path,
        force_language: Optional[str] = None,
        context_lang: Optional[str] = None,
    ) -> STTResult:
        """Transcribe an audio file and run multilingual language detection."""
        t0 = time.time()
        p = Path(audio_path)

        # Validate file existence and sanity
        if not p.is_file() or p.stat().st_size == 0:
            logger.warning(f"Audio file '{audio_path}' does not exist or is empty.")
            return STTResult(
                text="",
                detected_language="en",
                confidence=0.0,
                is_code_switched=False,
                secondary_language=None,
                latency_seconds=time.time() - t0,
                error="File missing or empty",
            )

        if not self.load_model() or self._model is None:
            return STTResult(
                text="",
                detected_language="en",
                confidence=0.0,
                is_code_switched=False,
                secondary_language=None,
                latency_seconds=time.time() - t0,
                error="Model not loaded",
            )

        try:
            with self._lock:
                segments, info = self._model.transcribe(
                    str(p),
                    language=force_language,
                    beam_size=self.beam_size,
                    vad_filter=True,
                )
                full_text = " ".join([s.text.strip() for s in segments if s.text]).strip()
                raw_lang = info.language or "en"
                raw_prob = float(info.language_probability or 0.0)

            # Route through multi-signal language and code-switching detector
            det: DetectionResult = self.detector.analyze(
                text=full_text,
                whisper_lang=raw_lang,
                whisper_prob=raw_prob,
                context_lang=context_lang,
            )

            return STTResult(
                text=full_text,
                detected_language=det.language_code,
                confidence=det.confidence,
                is_code_switched=det.is_code_switched,
                secondary_language=det.secondary_language,
                latency_seconds=time.time() - t0,
                raw_whisper_language=raw_lang,
                is_cloud=False,
            )
        except Exception as exc:
            logger.error(f"Faster-Whisper transcription failed: {exc}")
            return STTResult(
                text="",
                detected_language="en",
                confidence=0.0,
                is_code_switched=False,
                secondary_language=None,
                latency_seconds=time.time() - t0,
                error=str(exc),
            )

    def transcribe_file_async(
        self,
        audio_path: str | Path,
        on_complete: Callable[[STTResult], None],
        force_language: Optional[str] = None,
        context_lang: Optional[str] = None,
    ) -> None:
        """Non-blocking transcription executed on background thread."""
        def _worker():
            res = self.transcribe_file(audio_path, force_language=force_language, context_lang=context_lang)
            try:
                on_complete(res)
            except Exception as cb_exc:
                logger.error(f"Error in async transcription callback: {cb_exc}")

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def process_text_fallback(self, text: str, context_lang: Optional[str] = None) -> STTResult:
        """Process direct text queries through the same multi-signal detection pipeline."""
        det = self.detector.analyze(text=text, context_lang=context_lang)
        return STTResult(
            text=text,
            detected_language=det.language_code,
            confidence=det.confidence,
            is_code_switched=det.is_code_switched,
            secondary_language=det.secondary_language,
            latency_seconds=0.001,
            raw_whisper_language=None,
            is_cloud=False,
        )

    def process_text_query(self, text: str):
        """Legacy helper for testing text query processing."""
        from jarvis.voice.wake_word import WakeWordService
        wake_detected, cleaned = WakeWordService.check_wake_word(text)
        res = self.process_text_fallback(text)
        from dataclasses import dataclass
        @dataclass
        class _LegacyRes:
            text: str
            detected_language: str
            confidence: float
            is_code_switched: bool
            secondary_language: Optional[str]
            wake_word_detected: bool
            cleaned_query: str
        return _LegacyRes(
            text=text,
            detected_language=res.detected_language,
            confidence=res.confidence,
            is_code_switched=res.is_code_switched,
            secondary_language=res.secondary_language,
            wake_word_detected=wake_detected,
            cleaned_query=cleaned,
        )

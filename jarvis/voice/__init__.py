"""Voice processing, STT, TTS, wake-word, and language detection subsystem."""

from jarvis.voice.audio_input import AudioInputWorker
from jarvis.voice.language_detection import (
    DetectionResult,
    DetectionResult as TranscriptionResult,
    LanguageDetectionService,
    LanguageDetectionService as LanguageDetector,
)
from jarvis.voice.speech_recognition import SpeechRecognizer, STTResult
from jarvis.voice.speech_synthesis import (
    SpeechSynthesizer,
    SpeechSynthesizer as TextToSpeechEngine,
)
from jarvis.voice.state_machine import VoiceState, VoiceStateMachine
from jarvis.voice.wake_word import (
    WakeWordService,
    WakeWordService as WakeWordDetector,
)


class VoiceManager:
    """Consolidated voice coordinator managing input, VAD, STT, and TTS."""

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cpu",
        compute_type: str = "int8",
        tts_engine: str = "local",
        tts_rate: int = 185,
        tts_volume: float = 1.0,
    ) -> None:
        self.state_machine = VoiceStateMachine(VoiceState.IDLE)
        self.recognizer = SpeechRecognizer(
            model_size=model_size, device=device, compute_type=compute_type
        )
        self.tts = SpeechSynthesizer(
            engine_type=tts_engine,
            rate=tts_rate,
            volume=tts_volume,
            on_speaking_start=lambda: self.state_machine.transition_to(VoiceState.SPEAKING),
            on_interrupted=lambda: self.state_machine.transition_to(VoiceState.INTERRUPTED),
        )
        self.audio_worker = AudioInputWorker(
            on_speech_start=lambda: self.state_machine.transition_to(VoiceState.RECORDING),
        )

    def process_input(self, text_or_audio):
        from pathlib import Path
        p = Path(text_or_audio)
        if p.is_file():
            self.state_machine.transition_to(VoiceState.TRANSCRIBING)
            res = self.recognizer.transcribe_file(p)
            self.state_machine.transition_to(VoiceState.PROCESSING)
            return res
        return self.recognizer.process_text_fallback(str(text_or_audio))

    def speak(self, text: str, language: str = "en", async_mode: bool = True, on_finish=None):
        def _wrapped_finish():
            self.state_machine.transition_to(VoiceState.IDLE)
            if on_finish:
                on_finish()

        self.tts.speak(text, language=language, async_mode=async_mode, on_finish=_wrapped_finish)

    def stop_speaking(self) -> bool:
        res = self.tts.stop_speaking()
        self.state_machine.transition_to(VoiceState.IDLE)
        return res


__all__ = [
    "AudioInputWorker",
    "DetectionResult",
    "LanguageDetectionService",
    "LanguageDetector",
    "SpeechRecognizer",
    "SpeechSynthesizer",
    "STTResult",
    "TextToSpeechEngine",
    "TranscriptionResult",
    "VoiceManager",
    "VoiceState",
    "VoiceStateMachine",
    "WakeWordDetector",
    "WakeWordService",
]

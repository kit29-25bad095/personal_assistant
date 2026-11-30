"""Voice processing, STT, TTS, wake-word, and language detection."""

from jarvis.voice.language_detection import (
    LanguageDetectionService,
    LanguageDetectionService as LanguageDetector,
    DetectionResult,
    DetectionResult as TranscriptionResult,
)
from jarvis.voice.speech_recognition import SpeechRecognizer, STTResult
from jarvis.voice.speech_synthesis import (
    SpeechSynthesizer,
    SpeechSynthesizer as TextToSpeechEngine,
)
from jarvis.voice.wake_word import (
    WakeWordService,
    WakeWordService as WakeWordDetector,
)
from jarvis.voice.audio_input import AudioInputWorker

# Aggregate manager
class VoiceManager:
    def __init__(self, model_size="base", device="cpu", compute_type="int8", tts_engine="local", tts_rate=185, tts_volume=1.0):
        self.recognizer = SpeechRecognizer(model_size=model_size, device=device, compute_type=compute_type)
        self.tts = SpeechSynthesizer(engine_type=tts_engine, rate=tts_rate, volume=tts_volume)

    def process_input(self, text_or_audio):
        from pathlib import Path
        p = Path(text_or_audio)
        if p.is_file():
            return self.recognizer.transcribe_file(p)
        return self.recognizer.process_text_fallback(str(text_or_audio))

    def speak(self, text, language="en", async_mode=True, on_finish=None):
        self.tts.speak(text, language=language, async_mode=async_mode, on_finish=on_finish)

__all__ = [
    "LanguageDetectionService",
    "LanguageDetector",
    "DetectionResult",
    "TranscriptionResult",
    "SpeechRecognizer",
    "STTResult",
    "SpeechSynthesizer",
    "TextToSpeechEngine",
    "WakeWordService",
    "WakeWordDetector",
    "AudioInputWorker",
    "VoiceManager",
]

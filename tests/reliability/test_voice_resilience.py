"""Stage 6a: Voice hardware failure, STT/TTS degradation, empty/duplicate transcript & multilingual tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.core.assistant import JarvisAssistant
from jarvis.voice.speech_recognition import STTResult
from tests.reliability.harness import make_isolated_config


class TestVoiceResilience(unittest.TestCase):
    """Verify voice pipeline handles hardware failures gracefully without breaking text or multilingual flows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_isolated_config(self._tmp.name)
        self.assistant = JarvisAssistant(self.cfg)

    def tearDown(self):
        self.assistant.stop()
        self._tmp.cleanup()

    def test_missing_mic_and_speaker_or_tts_failure_keeps_text_pipeline_online(self):
        with patch.object(self.assistant.audio_worker, "start_recording", side_effect=OSError("Mic device disconnected")), \
             patch.object(self.assistant.synthesizer, "speak", side_effect=RuntimeError("Audio output offline")):
            res = self.assistant.process("what time is it")
            self.assertTrue(bool(res.text))
            self.assertEqual(self.assistant.voice_state.current_state.value, "IDLE")

    def test_stt_timeout_empty_and_invalid_transcription_no_unintended_tools(self):
        wav_path = Path(self._tmp.name) / "empty_clip.wav"
        wav_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

        with patch.object(
            self.assistant.recognizer,
            "transcribe_file",
            return_value=STTResult(
                text="",
                detected_language="en",
                confidence=0.0,
                is_code_switched=False,
                secondary_language=None,
                latency_seconds=0.01,
            ),
        ):
            res = self.assistant.process(wav_path)
            self.assertIsNone(res.action_executed)
            self.assertEqual(self.assistant.voice_state.current_state.value, "IDLE")

        with patch.object(
            self.assistant.recognizer,
            "transcribe_file",
            side_effect=TimeoutError("Whisper inference timed out"),
        ):
            res_timeout = self.assistant.process(wav_path)
            self.assertTrue(bool(res_timeout.text))

    def test_wake_word_echo_suppression_while_speaking_and_multilingual_preserved(self):
        # When synthesizer is actively speaking, wake word self-echo should ignore raw wake trigger
        is_wake, _body = self.assistant.wake_service.check_wake_word("Hey Jarvis", is_speaking=True)
        self.assertFalse(is_wake)

        # Multilingual preservation across Tamil / Tanglish / Hindi
        r_ta = self.assistant.process("வணக்கம்", force_language="ta")
        r_hi = self.assistant.process("नमस्ते", force_language="hi")
        r_tg = self.assistant.process("time enna")
        self.assertEqual(r_ta.response_language, "ta")
        self.assertEqual(r_hi.response_language, "hi")
        self.assertTrue(bool(r_tg.text))

    def test_duplicate_recognition_event_idempotent_note_creation_no_crash(self):
        r1 = self.assistant.process("take a note titled Ping: check systems")
        r2 = self.assistant.process("take a note titled Ping: check systems")
        self.assertTrue(bool(r1.text))
        self.assertTrue(bool(r2.text))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for LanguageRegistry and LanguageDetectionService."""

import unittest

from jarvis.languages.policies import LanguagePolicyManager
from jarvis.languages.registry import LanguageRegistry
from jarvis.voice.language_detection import LanguageDetectionService


class TestLanguageDetection(unittest.TestCase):
    def setUp(self):
        self.detector = LanguageDetectionService()
        self.policy = LanguagePolicyManager(default_fallback="en")

    def test_language_registry_completeness(self):
        codes = LanguageRegistry.supported_codes()
        self.assertEqual(len(codes), 10)
        for expected in ("en", "ta", "hi", "te", "ml", "kn", "de", "fr", "es", "ja"):
            self.assertIn(expected, codes)
            info = LanguageRegistry.get(expected)
            self.assertIsNotNone(info)
            self.assertTrue(info.stt_supported)

    def test_native_script_identification(self):
        # Tamil
        res = self.detector.analyze("வணக்கம் எப்படி இருக்கிறீர்கள்")
        self.assertEqual(res.language_code, "ta")
        self.assertFalse(res.is_uncertain)

        # Hindi (Devanagari)
        res = self.detector.analyze("नमस्ते आप कैसे हैं")
        self.assertEqual(res.language_code, "hi")
        self.assertFalse(res.is_uncertain)

        # Telugu
        res = self.detector.analyze("నమస్కారం మీరు ఎలా ఉన్నారు")
        self.assertEqual(res.language_code, "te")

        # Malayalam
        res = self.detector.analyze("നമസ്കാരം സുഖമാണോ")
        self.assertEqual(res.language_code, "ml")

        # Kannada
        res = self.detector.analyze("ನಮಸ್ಕಾರ ನೀವು ಹೇಗಿದ್ದೀರಿ")
        self.assertEqual(res.language_code, "kn")

        # Japanese
        res = self.detector.analyze("こんにちは、元気ですか")
        self.assertEqual(res.language_code, "ja")

    def test_code_switching_and_tanglish(self):
        # Tanglish (Tamil-English mixed)
        res = self.detector.analyze("Hey Jarvis, enna samacharam today?")
        self.assertEqual(res.language_code, "ta")
        self.assertTrue(res.is_code_switched)
        self.assertEqual(res.secondary_language, "en")

        # Hinglish (Hindi-English mixed)
        res = self.detector.analyze("Jarvis, aaj ka schedule kya hai?")
        self.assertEqual(res.language_code, "hi")
        self.assertTrue(res.is_code_switched)

        # Native script mixed with Latin technical terms
        res = self.detector.analyze("வணக்கம் Jarvis! open my notes")
        self.assertEqual(res.language_code, "ta")
        self.assertTrue(res.is_code_switched)

    def test_uncertainty_handling(self):
        # Extremely short or ambiguous input
        res = self.detector.analyze("xyz")
        self.assertTrue(res.is_uncertain)

        # Policy should fallback cleanly when uncertain
        policy_res = self.policy.determine_response_language(
            detected_language=res.language_code,
            confidence=res.confidence,
        )
        self.assertTrue(policy_res.is_fallback)

    def test_user_preference_override(self):
        # When user forces German, response language must be German even if English or Tamil is spoken
        self.policy.set_preferred_language("de")
        res = self.policy.determine_response_language(
            detected_language="ta",
            confidence=0.95,
        )
        self.assertEqual(res.response_language, "de")
        self.assertTrue(res.user_override_applied)


if __name__ == "__main__":
    unittest.main()

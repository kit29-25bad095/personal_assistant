"""Unit tests for JARVIS multilingual speech, language detection, and wake word modules."""

import unittest

from jarvis.voice import (
    LanguageDetector,
    SpeechRecognizer,
    TextToSpeechEngine,
    WakeWordDetector,
)


class TestJarvisVoice(unittest.TestCase):
    def test_wake_word_detection(self):
        # English wake words
        detected, cleaned = WakeWordDetector.check_wake_word("Hey Jarvis what time is it")
        self.assertTrue(detected)
        self.assertEqual(cleaned, "what time is it")

        detected, cleaned = WakeWordDetector.check_wake_word("jarvis open calculator")
        self.assertTrue(detected)
        self.assertEqual(cleaned, "open calculator")

        # Multilingual wake words
        detected_ta, _ = WakeWordDetector.check_wake_word("ஹே ஜார்விஸ் வணக்கம்")
        self.assertTrue(detected_ta)

        detected_hi, _ = WakeWordDetector.check_wake_word("जार्विस आज क्या तारीख है")
        self.assertTrue(detected_hi)

        detected_ja, _ = WakeWordDetector.check_wake_word("ジャーヴィス 今何時？")
        self.assertTrue(detected_ja)

        # Negative wake word
        detected_neg, _ = WakeWordDetector.check_wake_word("Good morning everyone")
        self.assertFalse(detected_neg)

    def test_native_script_language_detection(self):
        # Tamil
        lang, is_cs, _ = LanguageDetector.analyze_text("வணக்கம் எப்படி இருக்கிறீர்கள்")
        self.assertEqual(lang, "ta")

        # Hindi (Devanagari)
        lang, is_cs, _ = LanguageDetector.analyze_text("नमस्ते आप कैसे हैं")
        self.assertEqual(lang, "hi")

        # Telugu
        lang, is_cs, _ = LanguageDetector.analyze_text("నమస్కారం మీరు ఎలా ఉన్నారు")
        self.assertEqual(lang, "te")

        # Malayalam
        lang, is_cs, _ = LanguageDetector.analyze_text("നമസ്കാരം സുഖമാണോ")
        self.assertEqual(lang, "ml")

        # Kannada
        lang, is_cs, _ = LanguageDetector.analyze_text("ನಮಸ್ಕಾರ ನೀವು ಹೇಗಿದ್ದೀರಿ")
        self.assertEqual(lang, "kn")

        # Japanese
        lang, is_cs, _ = LanguageDetector.analyze_text("こんにちは、元気ですか")
        self.assertEqual(lang, "ja")

    def test_code_switching_and_romanized_dialects(self):
        # Tanglish (Tamil-English mixed)
        lang, is_cs, sec_lang = LanguageDetector.analyze_text("Hey Jarvis, enna samacharam today?")
        self.assertEqual(lang, "ta")
        self.assertTrue(is_cs)
        self.assertEqual(sec_lang, "en")

        # Hinglish (Hindi-English mixed)
        lang, is_cs, sec_lang = LanguageDetector.analyze_text("Jarvis, aaj ka schedule kya hai?")
        self.assertEqual(lang, "hi")
        self.assertTrue(is_cs)
        self.assertEqual(sec_lang, "en")

        # Native script mixed with English
        lang, is_cs, sec_lang = LanguageDetector.analyze_text("வணக்கம் Jarvis! open my notes")
        self.assertEqual(lang, "ta")
        self.assertTrue(is_cs)

    def test_speech_recognizer_text_processor(self):
        sr = SpeechRecognizer()
        res = sr.process_text_query("Hey Jarvis what time is it")
        self.assertTrue(res.wake_word_detected)
        self.assertEqual(res.cleaned_query, "what time is it")
        self.assertEqual(res.detected_language, "en")


if __name__ == "__main__":
    unittest.main()

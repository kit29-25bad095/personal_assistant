"""Unit tests for IntentRouter and CommandRegistry."""

import unittest

from jarvis.core.command_registry import CommandRegistry
from jarvis.core.intent_router import IntentRouter


class TestIntentRouter(unittest.TestCase):
    def setUp(self):
        self.router = IntentRouter()

    def test_open_notepad_cross_lingual(self):
        # English
        r_en = self.router.route("open notepad")
        self.assertIsNotNone(r_en)
        self.assertEqual(r_en.name, "open_notepad")

        # Tamil (Tanglish)
        r_ta1 = self.router.route("Notepad open pannu")
        self.assertIsNotNone(r_ta1)
        self.assertEqual(r_ta1.name, "open_notepad")

        # Tamil (Native script)
        r_ta2 = self.router.route("நோட்பேடை திற")
        self.assertIsNotNone(r_ta2)
        self.assertEqual(r_ta2.name, "open_notepad")

        # German
        r_de = self.router.route("Öffne Notepad")
        self.assertIsNotNone(r_de)
        self.assertEqual(r_de.name, "open_notepad")

        # Hindi
        r_hi = self.router.route("नोटपैड खोलो")
        self.assertIsNotNone(r_hi)
        self.assertEqual(r_hi.name, "open_notepad")

    def test_open_calculator_cross_lingual(self):
        r_en = self.router.route("open calculator")
        self.assertEqual(r_en.name, "open_calculator")

        r_ta = self.router.route("கால்குலேட்டரை திற")
        self.assertEqual(r_ta.name, "open_calculator")

        r_de = self.router.route("Öffne Rechner")
        self.assertEqual(r_de.name, "open_calculator")

        r_hi = self.router.route("कैलकुलेटर खोलो")
        self.assertEqual(r_hi.name, "open_calculator")

    def test_time_and_date_queries(self):
        r_time_en = self.router.route("what time is it")
        self.assertEqual(r_time_en.name, "tell_time")

        r_time_ta = self.router.route("தற்போதைய நேரம் என்ன")
        self.assertEqual(r_time_ta.name, "tell_time")

        r_date_de = self.router.route("welches Datum haben wir")
        self.assertEqual(r_date_de.name, "tell_date")

    def test_note_taking_and_retrieval(self):
        r_note = self.router.route("take a note: complete quarterly audit")
        self.assertIsNotNone(r_note)
        self.assertEqual(r_note.name, "save_note")
        self.assertEqual(r_note.parameters["content"], "complete quarterly audit")

        r_list = self.router.route("show notes")
        self.assertEqual(r_list.name, "retrieve_notes")

    def test_translation_intent(self):
        r_trans = self.router.route("translate 'good morning' to Japanese")
        self.assertIsNotNone(r_trans)
        self.assertEqual(r_trans.name, "translate_text")
        self.assertEqual(r_trans.parameters["target_language"], "japanese")

    def test_sensitive_actions_flagged_for_confirmation(self):
        r_shut = self.router.route("shutdown system")
        self.assertIsNotNone(r_shut)
        self.assertEqual(r_shut.name, "system_shutdown")
        self.assertTrue(r_shut.requires_confirmation)
        self.assertTrue(CommandRegistry.is_sensitive("system_shutdown"))

        r_wipe = self.router.route("clear memory")
        self.assertIsNotNone(r_wipe)
        self.assertTrue(r_wipe.requires_confirmation)


if __name__ == "__main__":
    unittest.main()

"""
voice/test_listen.py
---------------------
Tests the text-handling helpers in listen.py (no microphone needed).

    python -m unittest voice.test_listen -v
"""
import unittest

from voice.listen import normalize_spoken_ids, pick_option


class NormalizeIds(unittest.TestCase):
    def check(self, spoken, expected):
        self.assertEqual(normalize_spoken_ids(spoken), expected)

    def test_spelled_out(self):
        self.check("What is the status of C W 4 8 2 1 3?", "What is the status of CW48213?")

    def test_space_before_number(self):
        self.check("status of CW 48213", "status of CW48213")

    def test_hyphen_and_lowercase_keeps_following_word(self):
        self.check("status of cw-48213 please", "status of CW48213 please")

    def test_requisition(self):
        self.check("details for A W 8 2 4 1 4 8", "details for AW824148")

    def test_sourcing_project(self):
        self.check("sourcing project W S 5 7 8 0 6 0 9 9 5 6 details",
                   "sourcing project WS5780609956 details")

    def test_purchase_order(self):
        self.check("purchase order P O 1 2 3 4 5 6 7", "purchase order PO1234567")

    def test_already_compact_unchanged(self):
        self.check("status of WS5780609956", "status of WS5780609956")

    def test_plain_numbers_unchanged(self):
        self.check("it is at 1 2 3 4 Main street", "it is at 1 2 3 4 Main street")
        self.check("show me 2025 2026 spend", "show me 2025 2026 spend")


class PickOption(unittest.TestCase):
    OPTS = ["Start Date", "End Date", "Owner"]

    def test_digit_and_words(self):
        self.assertEqual(pick_option("option 2", self.OPTS), "End Date")
        self.assertEqual(pick_option("two", self.OPTS), "End Date")
        self.assertEqual(pick_option("1", self.OPTS), "Start Date")

    def test_ordinal_beats_the_word_one(self):
        self.assertEqual(pick_option("the third one", self.OPTS), "Owner")
        self.assertEqual(pick_option("the second", self.OPTS), "End Date")

    def test_not_a_pick(self):
        self.assertIsNone(pick_option("status of CW48213", self.OPTS))
        self.assertIsNone(pick_option("option 9", self.OPTS))
        self.assertIsNone(pick_option("two", []))


if __name__ == "__main__":
    unittest.main()

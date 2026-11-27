"""
voice/test_formatter.py
------------------------
Tests the speakable-summary formatter using FAKE payloads shaped like the
real /api/message responses (see backend/main.py). No network, no ERP.

Run from the project root:
    python -m unittest voice.test_formatter -v
"""
import unittest

from voice.formatter import to_speech, spell_ids


class SpellIds(unittest.TestCase):
    def test_cw_id(self):
        self.assertEqual(spell_ids("CW48213"), "C W 4 8 2 1 3")

    def test_long_ws_id(self):
        self.assertEqual(spell_ids("WS5780609956"), "W S 5 7 8 0 6 0 9 9 5 6")

    def test_leaves_normal_words_alone(self):
        self.assertEqual(spell_ids("Active in 2026"), "Active in 2026")


class TextTypes(unittest.TestCase):
    def test_text(self):
        self.assertEqual(to_speech({"type": "text", "text": "No matching record found."}),
                         "No matching record found.")

    def test_dashes_and_markdown_cleaned(self):
        out = to_speech({"type": "text", "text": "**Done** -- try again"})
        self.assertNotIn("*", out)
        self.assertNotIn("--", out)

    def test_pending(self):
        out = to_speech({"type": "pending", "job_id": "x", "text": "Got it -- this can take a few minutes."})
        self.assertIn("few minutes", out)

    def test_error_dict(self):
        self.assertEqual(to_speech({"error": "Empty message."}), "Empty message.")

    def test_non_dict(self):
        self.assertIn("couldn't read", to_speech(None))

    def test_unknown_type_never_reads_json(self):
        out = to_speech({"type": "mystery", "secret": "SHOULD-NOT-BE-SPOKEN"})
        self.assertNotIn("SHOULD-NOT-BE-SPOKEN", out)


class Panels(unittest.TestCase):
    def test_panel_priority_fields_first(self):
        result = {"type": "panel", "title": "Requisition — AW824148", "rows": [
            ["Document ID", "AW824148"], ["Notes", "misc"], ["Status", "Approved"],
            ["Requester", "Priya N"], ["Total", "$1,250.00"]]}
        out = to_speech(result)
        self.assertIn("A W 8 2 4 1 4 8", out)
        self.assertIn("Status is Approved", out)
        self.assertLess(out.index("Status is"), out.index("Requester is"))

    def test_empty_values_skipped(self):
        result = {"type": "panel", "title": "T", "rows": [["Status", ""], ["Owner", "-"], ["Title", "Laptops"]]}
        out = to_speech(result)
        self.assertNotIn("Status is", out)
        self.assertNotIn("Owner is", out)
        self.assertIn("Title is Laptops", out)

    def test_limits_to_five_fields(self):
        rows = [[f"Field{i}", f"v{i}"] for i in range(20)]
        out = to_speech({"type": "panel", "title": "T", "rows": rows})
        self.assertEqual(out.count(" is v"), 5)

    def test_long_value_trimmed(self):
        out = to_speech({"type": "panel", "title": "T", "rows": [["Title", "word " * 100]]})
        self.assertLess(len(out), 220)

    def test_sectioned_panel_with_tasks(self):
        result = {"type": "sectioned_panel", "title": "Contract — CW48213",
                  "sections": [["Overview", [["Status", "Active"], ["Owner", "Priya N"]]],
                               ["Contract Attributes", [["Supplier", "Acme Corp"]]]],
                  "task_rows": [{}, {}, {}], "document_rows": [{}]}
        out = to_speech(result)
        self.assertIn("C W 4 8 2 1 3", out)
        self.assertIn("Status is Active", out)
        self.assertIn("Supplier is Acme Corp", out)
        self.assertIn("3 tasks", out)
        self.assertIn("1 document", out)

    def test_requisition_panel_line_items(self):
        result = {"type": "requisition_panel", "title": "Requisition — AW824148",
                  "sections": [["Overview", [["Status", "Submitted"]]]], "line_items": [1, 2]}
        out = to_speech(result)
        self.assertIn("Status is Submitted", out)
        self.assertIn("2 line items", out)

    def test_po_panel(self):
        result = {"type": "po_panel", "title": "Purchase Order — PO12345",
                  "overview_rows": [["Status", "Ordered"], ["Supplier", "Acme"]], "line_items": [1]}
        out = to_speech(result)
        self.assertIn("P O 1 2 3 4 5", out)
        self.assertIn("1 line item.", out)

    def test_tasks_panel(self):
        self.assertIn("2 tasks", to_speech({"type": "tasks_panel", "title": "Tasks", "rows": [1, 2]}))
        self.assertIn("no tasks", to_speech({"type": "tasks_panel", "title": "Tasks", "rows": []}))


class Lists(unittest.TestCase):
    def test_creator_results_truncated(self):
        result = {"type": "creator_results", "intro": "Found 5 contract(s) created by Priya in 2026.",
                  "options": [f"CW1000{i} — Title {i}" for i in range(5)]}
        out = to_speech(result)
        self.assertIn("Found 5", out)
        self.assertIn("Plus 2 more on screen", out)
        self.assertNotIn("Title 4", out)

    def test_disambiguation_numbered(self):
        result = {"type": "disambiguation", "prompt": "Which field did you mean?",
                  "options": ["Start Date", "End Date"]}
        out = to_speech(result)
        self.assertIn("Option 1: Start Date", out)
        self.assertIn("Option 2: End Date", out)
        self.assertIn("Say the option number", out)


if __name__ == "__main__":
    unittest.main()

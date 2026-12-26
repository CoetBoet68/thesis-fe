import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


class OutputFormatting(unittest.TestCase):
    def test_fragmented_markers(self):
        from pipeline import clean_chunks

        for marker in ["</|", "</|assi", "</|assistant>", "<|im_end|>"]:
            for cut in range(1, len(marker) + 1):
                self.assertEqual("".join(clean_chunks(["Question.", marker[:cut], marker[cut:]])), "Question.")
        for text in ["2 < 3", "Use `</|`", "Text </|x", "Opening </|assistant> and closing", "a </div>"]:
            self.assertEqual("".join(clean_chunks([text])), text)

    def test_history_is_rendered_without_mutating_the_original(self):
        from pipeline import display_messages

        original = [
            {"role": "assistant", "content": "Ready.  \n</|"},
            {"role": "user", "content": "Ready.  \n</|"},
        ]
        rows = list(display_messages(original))
        self.assertEqual(rows[0]["content"], "Ready.")
        self.assertEqual(rows[1], original[1])
        self.assertEqual(original[0]["content"], original[1]["content"])

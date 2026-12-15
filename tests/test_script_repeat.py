"""The script's opening sentence must be spoken once, even when the AI repeats the hook in Scene 1."""

from __future__ import annotations

import unittest

from services.script_agent import format_script_as_text, remove_repeated_opening
from services.tts_providers import extract_spoken_narration, strip_leading_repeat

HOOK = "Brain fog hatane ke liye AI ke saath ek minute spar karo."


class TestRepeatedOpening(unittest.TestCase):
    def test_strip_leading_repeat(self) -> None:
        self.assertEqual(strip_leading_repeat(HOOK, f"{HOOK} Phone uthao."), "Phone uthao.")
        self.assertEqual(strip_leading_repeat(HOOK, "brain fog HATANE ke liye AI ke saath ek minute spar karo! Phone uthao."), "Phone uthao.")
        self.assertEqual(strip_leading_repeat(HOOK, HOOK), "")
        # Only the last sentence of a longer line repeated.
        self.assertEqual(strip_leading_repeat("First idea. Second idea.", "Second idea. Third idea."), "Third idea.")
        # Similar but not the same: kept as written.
        self.assertEqual(strip_leading_repeat(HOOK, "Brain fog is real. Phone uthao."), "Brain fog is real. Phone uthao.")
        self.assertEqual(strip_leading_repeat("", "Phone uthao."), "Phone uthao.")

    def test_new_scripts_drop_the_hook_from_scene_one(self) -> None:
        scenes = [{"scene_number": 1, "narration": f"{HOOK} Phone uthao.", "visuals": "phone"},
                  {"scene_number": 2, "narration": "Ab doosra step.", "visuals": "desk"}]
        cleaned = remove_repeated_opening(HOOK, scenes)
        self.assertEqual([s["narration"] for s in cleaned], ["Phone uthao.", "Ab doosra step."])
        self.assertEqual(cleaned[0]["visuals"], "phone")

    def test_saved_scripts_are_read_aloud_without_the_repeat(self) -> None:
        text = format_script_as_text("T", "Shorts (30-60s)", "45 seconds", HOOK,
                                     [{"scene_number": 1, "narration": f"{HOOK} Phone uthao."},
                                      {"scene_number": 2, "narration": "Ab doosra step."}],
                                     "", "Follow karo.")
        spoken = extract_spoken_narration(text).splitlines()
        self.assertEqual(spoken, [HOOK, "Phone uthao.", "Ab doosra step.", "Follow karo."])


if __name__ == "__main__":
    unittest.main()

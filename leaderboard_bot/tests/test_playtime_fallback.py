import unittest
from unittest.mock import patch
import player_panel as panel
from ocr import OCRFailure, playtime_seconds

class PlaytimeFallbackTests(unittest.TestCase):
    def read(self):
        return panel.agree(None, playtime_seconds, 'Total Playtime',
                           fallback_passes=((75,2),(80,2),(95,1),(105,1)))

    def test_recover_hours(self):
        with patch.object(panel,'readings',side_effect=[
                iter(['04d OGh 33m 15s']),
                iter(['04d 06h 33m 15s','04d O6h 33m 15s'])]):
            self.assertEqual(self.read(),369195)

    def test_conflict_rejected(self):
        with patch.object(panel,'readings',side_effect=[
                iter(['04d 06h 33m 15s']),
                iter(['04d 06h 33m 15s','04d 08h 33m 15s'])]):
            with self.assertRaisesRegex(OCRFailure,'Conflicting'):
                self.read()

    def test_no_extra_pass_when_normal_agrees(self):
        with patch.object(panel,'readings',return_value=iter(
                ['04d 06h 33m 15s']*2)) as read:
            self.assertEqual(self.read(),369195)
            self.assertEqual(read.call_count,1)

    def test_single_read_rejected(self):
        with patch.object(panel,'readings',side_effect=[
                iter([]),iter(['04d 06h 33m 15s'])]):
            with self.assertRaises(OCRFailure):
                self.read()

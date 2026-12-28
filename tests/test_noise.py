"""Noise expander: attenuate quiet blocks without changing speech or timing."""
import base64
import math
from array import array
import unittest

from noise import NoiseFilter


class TestNoise(unittest.TestCase):
    def test_quiet_blocks_attenuated_and_speech_kept(self):
        f = NoiseFilter()
        levels = [.002] * 25 + [.06] * 25
        samples = array("f")
        for level in levels:
            for i in range(320):
                samples.append(level if i % 2 else -level)
        encoded = base64.b64encode(samples.tobytes()).decode()
        out = f.process(encoded, 16000)
        cleaned = array("f")
        cleaned.frombytes(base64.b64decode(out))
        quiet_before = max(abs(x) for x in samples[:320 * 25])
        quiet_after = max(abs(x) for x in cleaned[:320 * 25])
        self.assertLess(quiet_after, quiet_before)
        self.assertEqual(max(abs(x) for x in cleaned[320 * 25:]),
                         max(abs(x) for x in samples[320 * 25:]))
        self.assertEqual(len(cleaned), len(samples))
        self.assertIsInstance(out, str)

    def test_invalid_or_other_audio_is_untouched(self):
        f = NoiseFilter()
        self.assertEqual(f.process("sample", 16000), "sample")
        self.assertEqual(f.process(None, 16000), None)
        self.assertEqual(f.process("AAAA", 8000), "AAAA")

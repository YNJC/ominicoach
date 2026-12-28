"""Adaptive level-domain noise expander for the duplex microphone stream.

It runs *after* the local barge-in gate has inspected the untouched packet,
so speech onset and interruption timing never wait for this module. It also
never delays, resamples, reorders or drops a packet. Only quiet blocks are
attenuated (softly, never muted); blocks louder than the adaptive noise
floor pass through byte-for-byte.
"""
from array import array
import base64
import math
import sys

RATE = 16000
BLOCK = 320  # 20 ms at 16 kHz


class NoiseFilter:
    """Remove steady low-level hiss without touching near speech."""

    def __init__(self):
        self.floor = .003
        self.ceiling = .012  # never learn room sounds louder than this as noise

    def levels(self, samples):
        result = []
        for start in range(0, len(samples), BLOCK):
            block = samples[start:start + BLOCK]
            mean = sum(block) / BLOCK
            power = sum(x * x for x in block) / BLOCK - mean * mean
            if not math.isfinite(power) or power < 0:
                return None
            result.append(math.sqrt(power))
        return result

    def process(self, encoded, rate, protected=()):
        """Return attenuated base64 float32 audio, or the input unchanged."""
        if rate != RATE or not isinstance(encoded, str):
            return encoded
        try:
            samples = array("f")
            samples.frombytes(base64.b64decode(encoded, validate=True))
        except (ValueError, TypeError):
            return encoded
        if sys.byteorder != "little":
            samples.byteswap()
        if len(samples) != RATE:
            return encoded
        levels = self.levels(samples)
        if levels is None:
            return encoded
        # The 5th percentile of a unit is a cheap noise-floor estimate even
        # in the middle of speech. Clamp it so a loud room cannot raise the
        # gate above normal speech.
        quiet = sorted(levels)[4]
        if quiet < self.ceiling:
            self.floor = .8 * self.floor + .2 * quiet
        floor = max(.0015, self.floor)
        high = max(.012, floor * 4.0)
        changed = False
        for i, level in enumerate(levels):
            if level >= high or i in protected:
                continue
            if level <= floor:
                gain = .15
            else:
                gain = .15 + .85 * (level - floor) / (high - floor)
            for j in range(i * BLOCK, (i + 1) * BLOCK):
                samples[j] *= gain
            changed = True
        if not changed:
            return encoded
        raw = samples.tobytes()
        if sys.byteorder != "little":
            copy = array("f")
            copy.frombytes(raw)
            copy.byteswap()
            raw = copy.tobytes()
        return base64.b64encode(raw).decode("ascii")

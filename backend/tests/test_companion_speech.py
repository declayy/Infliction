import io
from pathlib import Path
import sys
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import companion_speech


def wav_bytes(rate=16000, channels=1, frames=1600):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\0" * (frames * channels * 2))
    return buffer.getvalue()


class CompanionSpeechTests(unittest.TestCase):
    def test_valid_pcm(self):
        companion_speech.validate_wav(wav_bytes())

    def test_rejects_wrong_format(self):
        for audio in (b"invalid", wav_bytes(rate=44100), wav_bytes(channels=2), wav_bytes(frames=0)):
            with self.subTest(length=len(audio)):
                with self.assertRaises(ValueError):
                    companion_speech.validate_wav(audio)

    def test_rejects_truncation_and_excess_duration(self):
        for audio in (wav_bytes()[:-2], wav_bytes(frames=16000 * 30 + 1)):
            with self.assertRaises(ValueError):
                companion_speech.validate_wav(audio)


if __name__ == "__main__":
    unittest.main()

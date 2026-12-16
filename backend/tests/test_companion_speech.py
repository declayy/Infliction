import io
import base64
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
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
    def test_timed_speech_validates_and_sorts_visemes(self):
        audio = base64.b64encode(b"RIFFtest").decode()
        data = {"audio": audio, "visemes": [
            {"id": 7, "start": .2, "duration": .1},
            {"id": 2, "start": 0, "duration": .2},
            {"id": 99, "start": 0, "duration": .1},
        ]}
        with patch.object(companion_speech, "synthesize", return_value=json.dumps(data).encode()):
            result = companion_speech.synthesize_timed("Hallo")
        self.assertEqual(result["audio"], audio)
        self.assertEqual([v["id"] for v in result["visemes"]], [2, 7])

    def test_timed_speech_rejects_invalid_audio(self):
        with patch.object(companion_speech, "synthesize", return_value=b'{"audio":"AAAA","visemes":[]}'):
            with self.assertRaises(RuntimeError):
                companion_speech.synthesize_timed("Hallo")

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

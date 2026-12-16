"""Local whisper.cpp transcription for short, explicitly recorded commands."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import wave

MAX_SECONDS = 30
MAX_BYTES = 16_000 * 2 * MAX_SECONDS + 4096
_DEFAULT_ROOT = Path("F:/AIModels/whisper.cpp-v1.7.6")
_BUSY = threading.Lock()


def runtime_paths() -> tuple[Path, Path]:
    return (
        Path(os.environ.get("INFLICTION_WHISPER_CLI", str(_DEFAULT_ROOT / "Release/whisper-cli.exe"))),
        Path(os.environ.get("INFLICTION_WHISPER_MODEL", str(_DEFAULT_ROOT / "ggml-base.bin"))),
    )


def available() -> bool:
    return all(path.is_file() for path in runtime_paths())


def validate_wav(data: bytes) -> None:
    if len(data) > MAX_BYTES:
        raise ValueError("Die Aufnahme ist zu groß.")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("Erwartet wird 16-kHz-Mono-PCM mit 16 Bit.")
            if not 0 < wav.getnframes() <= 16000 * MAX_SECONDS:
                raise ValueError("Die Aufnahme muss höchstens 30 Sekunden lang sein.")
            if len(wav.readframes(wav.getnframes())) != wav.getnframes() * 2:
                raise ValueError("Die WAV-Aufnahme ist unvollständig.")
    except (wave.Error, EOFError) as exc:
        raise ValueError("Ungültige WAV-Aufnahme.") from exc


def transcribe(data: bytes, language: str = "auto") -> str:
    validate_wav(data)
    if language not in {"auto", "de", "en", "fr", "es", "it", "ja"}:
        language = "auto"
    cli, model = runtime_paths()
    if not available():
        raise FileNotFoundError("Lokales Whisper fehlt. INFLICTION_WHISPER_CLI und INFLICTION_WHISPER_MODEL setzen.")
    if not _BUSY.acquire(blocking=False):
        raise RuntimeError("Whisper verarbeitet bereits eine Aufnahme.")
    try:
        with tempfile.TemporaryDirectory(prefix="infliction-speech-") as directory:
            root = Path(directory)
            audio, output = root / "input.wav", root / "result"
            audio.write_bytes(data)
            result = subprocess.run(
                [str(cli), "-m", str(model), "-f", str(audio), "-l", language,
                 "-oj", "-of", str(output), "-np"],
                capture_output=True, timeout=120, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode:
                raise RuntimeError("Whisper konnte die Aufnahme nicht transkribieren.")
            parsed = json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))
            return " ".join(str(item.get("text", "")).strip() for item in parsed.get("transcription", [])).strip()
    finally:
        _BUSY.release()

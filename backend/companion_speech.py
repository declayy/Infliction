"""Local whisper.cpp transcription for short, explicitly recorded commands."""
from __future__ import annotations

import io
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import wave

MAX_SECONDS = 30
MAX_BYTES = 16_000 * 2 * MAX_SECONDS + 4096
_DEFAULT_ROOT = Path("F:/AIModels/whisper.cpp-v1.7.6")
_BUSY = threading.Lock()
_SPEAK_BUSY = threading.Lock()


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


def synthesize(text: str, language: str = "de", *, timed: bool = False) -> bytes:
    """Render plain text using the installed Windows speech synthesizer."""
    if sys.platform != "win32":
        raise FileNotFoundError("Windows-Sprachausgabe ist nicht verfügbar.")
    text = text.strip()
    if not text or len(text) > 1600:
        raise ValueError("Die Sprachausgabe benötigt 1 bis 1600 Zeichen.")
    script = Path(__file__).with_name("companion_tts.ps1").read_text(encoding="utf-8-sig")
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    request = {"text": text, "language": language}
    if timed:
        request.update(includeVisemes=True, visemeSource=Path(__file__).with_name(
            "companion_visemes.cs"
        ).read_text(encoding="utf-8-sig"))
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    if not _SPEAK_BUSY.acquire(blocking=False):
        raise RuntimeError("Die Sprachausgabe ist beschäftigt.")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            input=payload, capture_output=True, timeout=90, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or (not timed and not result.stdout.startswith(b"RIFF")):
            raise RuntimeError("Windows konnte die Sprachausgabe nicht erzeugen.")
        return result.stdout
    finally:
        _SPEAK_BUSY.release()


def synthesize_timed(text: str, language: str = "de") -> dict:
    """Return WAV audio and the synthesizer's audio-relative viseme timestamps."""
    try:
        result = json.loads(synthesize(text, language, timed=True).decode("utf-8-sig"))
        audio = base64.b64decode(result["audio"], validate=True)
        if not audio.startswith(b"RIFF") or not isinstance(result["visemes"], list):
            raise ValueError("Invalid speech data")
        visemes = [
            {"id": item["id"], "start": item["start"], "duration": item["duration"]}
            for item in result["visemes"]
            if isinstance(item, dict) and type(item.get("id")) is int and 0 <= item["id"] <= 21
            and all(type(item.get(k)) in (int, float) and 0 <= item[k] < 3600
                    for k in ("start", "duration"))
        ]
        return {"audio": result["audio"], "visemes": sorted(visemes, key=lambda v: v["start"])}
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Windows lieferte ungültige Sprachzeitmarken.") from exc

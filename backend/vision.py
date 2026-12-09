from __future__ import annotations

import base64
import binascii
import io
import ipaddress
from urllib.parse import urlparse

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BASE64 = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_EDGE = 2048
_SIGNATURES = {
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "image/webp": lambda data: len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP",
}
_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def validate_image(encoded: str, mime_type: str) -> str:
    if mime_type not in _SIGNATURES:
        raise ValueError("Unterstützt werden nur PNG, JPEG und WebP.")
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_IMAGE_BASE64:
        raise ValueError("Bild fehlt oder überschreitet 8 MiB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Bilddaten sind kein gültiges Base64.") from None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Bild fehlt oder überschreitet 8 MiB.")
    if not _SIGNATURES[mime_type](raw):
        raise ValueError("Bildformat stimmt nicht mit dem angegebenen MIME-Typ überein.")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != _FORMATS[mime_type]:
                raise ValueError("Bildformat stimmt nicht mit dem angegebenen MIME-Typ überein.")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Bilder mit mehr als 16 Megapixeln werden nicht verarbeitet.")
            image.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            if mime_type == "image/jpeg" and image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            output = io.BytesIO()
            image.save(output, format=_FORMATS[mime_type], optimize=True, quality=90)
            normalized = output.getvalue()
    except ValueError:
        raise
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise ValueError("Die Bilddatei ist beschädigt oder nicht sicher lesbar.") from None
    if not normalized or len(normalized) > MAX_IMAGE_BYTES:
        raise ValueError("Das aufbereitete Bild überschreitet 8 MiB.")
    return base64.b64encode(normalized).decode("ascii")


def is_local_runtime(base_url: str) -> bool:
    try:
        parsed = urlparse(str(base_url))
        if parsed.scheme != "http" or not parsed.hostname:
            return False
        host = parsed.hostname.casefold()
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def image_mime_from_base64(encoded: str) -> str | None:
    if not isinstance(encoded, str) or len(encoded) > MAX_IMAGE_BASE64:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    for mime_type, matches in _SIGNATURES.items():
        if matches(raw):
            return mime_type
    return None

from __future__ import annotations

import json
import hashlib
import struct
from collections import Counter
from pathlib import Path
from typing import BinaryIO, Any


_SCALARS = {
    0: ("<B", "uint8"), 1: ("<b", "int8"),
    2: ("<H", "uint16"), 3: ("<h", "int16"),
    4: ("<I", "uint32"), 5: ("<i", "int32"),
    6: ("<f", "float32"), 7: ("<B", "bool"),
    10: ("<Q", "uint64"), 11: ("<q", "int64"),
    12: ("<d", "float64"),
}
_TENSOR_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 6: "Q5_0", 7: "Q5_1",
    8: "Q8_0", 9: "Q8_1", 10: "Q2_K", 11: "Q3_K", 12: "Q4_K", 13: "Q5_K",
    14: "Q6_K", 15: "Q8_K", 16: "IQ2_XXS", 17: "IQ2_XS", 18: "IQ3_XXS",
    19: "IQ1_S", 20: "IQ4_NL", 21: "IQ3_S", 22: "IQ2_S", 23: "IQ4_XS",
    24: "I8", 25: "I16", 26: "I32", 27: "I64", 28: "F64", 29: "IQ1_M",
    30: "BF16", 34: "TQ1_0", 35: "TQ2_0", 39: "MXFP4", 40: "NVFP4",
    41: "Q1_0", 42: "Q2_0", 43: "F8_E4M3",
}
_MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024 * 1024
_MAX_METADATA_COUNT = 1_000_000
_MAX_TENSOR_COUNT = 2_000_000
_MAX_STRING_BYTES = 16 * 1024 * 1024
_MAX_ARRAY_ITEMS = 100_000_000


class _Reader:
    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.size = size

    def read(self, length: int) -> bytes:
        if length < 0 or length > self.size - self.stream.tell():
            raise ValueError("GGUF is truncated or contains an out-of-range length")
        value = self.stream.read(length)
        if len(value) != length:
            raise ValueError("GGUF is truncated")
        return value

    def unpack(self, fmt: str) -> Any:
        size = struct.calcsize(fmt)
        return struct.unpack(fmt, self.read(size))[0]

    def skip(self, length: int) -> None:
        if length < 0 or length > self.size - self.stream.tell():
            raise ValueError("GGUF is truncated or contains an out-of-range length")
        self.stream.seek(length, 1)

    def string(self, *, capture: bool = True) -> str | None:
        length = self.unpack("<Q")
        if length > _MAX_STRING_BYTES:
            raise ValueError("GGUF string exceeds the 16 MiB validation limit")
        if not capture:
            self.skip(length)
            return None
        try:
            return self.read(length).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("GGUF contains a non-UTF-8 string") from exc

    def value(self, value_type: int, *, capture: bool = True, depth: int = 0) -> Any:
        if depth > 8:
            raise ValueError("GGUF metadata array nesting exceeds the validation limit")
        if value_type == 8:
            value = self.string(capture=capture)
            return value if capture else None
        if value_type == 9:
            element_type = self.unpack("<I")
            count = self.unpack("<Q")
            if element_type == 9 and count > 1_000_000:
                raise ValueError("GGUF nested metadata array exceeds the validation limit")
            if count > _MAX_ARRAY_ITEMS:
                raise ValueError("GGUF metadata array exceeds the validation limit")
            summary = {"count": count, "element_type": _SCALARS.get(element_type, ("", "string" if element_type == 8 else "array"))[1]}
            if element_type == 8:
                for _ in range(count):
                    self.string(capture=False)
            elif element_type in _SCALARS:
                item_size = struct.calcsize(_SCALARS[element_type][0])
                if element_type == 7:
                    remaining = count
                    while remaining:
                        chunk_size = min(remaining, 1024 * 1024)
                        chunk = self.read(chunk_size)
                        if any(value > 1 for value in chunk):
                            raise ValueError("GGUF metadata array contains an invalid boolean")
                        remaining -= chunk_size
                    return summary
                self.skip(item_size * count)
            elif element_type == 9:
                for _ in range(count):
                    self.value(element_type, capture=False, depth=depth + 1)
            else:
                raise ValueError(f"GGUF metadata uses unknown array value type {element_type}")
            return summary
        if value_type == 7:
            value = self.unpack("<B")
            if value not in (0, 1):
                raise ValueError("GGUF metadata contains an invalid boolean")
            return bool(value) if capture else None
        scalar = _SCALARS.get(value_type)
        if scalar is None:
            raise ValueError(f"GGUF metadata uses unknown value type {value_type}")
        value = self.unpack(scalar[0])
        return value if capture else None


def inspect_gguf(path: str) -> str:
    source = Path(path).expanduser()
    try:
        source = source.resolve(strict=True)
        if not source.is_file():
            raise ValueError("Path is not a regular file")
        size = source.stat().st_size
        if size < 24:
            raise ValueError("GGUF is truncated before the complete header")
        if size > _MAX_FILE_BYTES:
            raise ValueError("GGUF exceeds the 2 TiB metadata-validation limit")
        with source.open("rb") as stream:
            reader = _Reader(stream, size)
            if reader.read(4) != b"GGUF":
                raise ValueError("Invalid GGUF magic")
            version = reader.unpack("<I")
            if version not in (2, 3):
                raise ValueError(f"Unsupported GGUF version {version}; supported versions are 2 and 3")
            tensor_count = reader.unpack("<Q")
            metadata_count = reader.unpack("<Q")
            if tensor_count > _MAX_TENSOR_COUNT or metadata_count > _MAX_METADATA_COUNT:
                raise ValueError("GGUF header counts exceed validation limits")
            if tensor_count > size // 24 or metadata_count > size // 16:
                raise ValueError("GGUF header counts are impossible for this file size")

            metadata: dict[str, Any] = {}
            summaries: dict[str, dict[str, Any]] = {}
            for _ in range(metadata_count):
                key = reader.string()
                if not key or len(key) > 65535 or not key.isascii() or key in metadata or key in summaries:
                    raise ValueError("GGUF has an invalid or duplicate metadata key")
                value_type = reader.unpack("<I")
                keep_value = len(metadata) + len(summaries) < 5000
                value = reader.value(value_type, capture=keep_value)
                if keep_value and isinstance(value, str) and len(value.encode("utf-8")) > 4096:
                    raw_value = value.encode("utf-8")
                    value = {
                        "omitted": True,
                        "length_bytes": len(raw_value),
                        "sha256": hashlib.sha256(raw_value).hexdigest(),
                    }
                if isinstance(value, dict) and "count" in value and "element_type" in value:
                    if keep_value:
                        summaries[key] = value
                elif len(metadata) < 5000:
                    metadata[key] = value

            if not isinstance(metadata.get("general.architecture"), str) or not metadata["general.architecture"]:
                raise ValueError("Required metadata general.architecture is missing or invalid")

            tensor_types: Counter[str] = Counter()
            tensor_offsets: list[int] = []
            tensor_names: set[str] = set()
            for _ in range(tensor_count):
                name = reader.string()
                if not name or len(name.encode("utf-8")) > 64 or name in tensor_names:
                    raise ValueError("GGUF has an invalid or duplicate tensor name")
                tensor_names.add(name)
                dimensions = reader.unpack("<I")
                if dimensions < 1 or dimensions > 4:
                    raise ValueError("GGUF tensor has an unsupported dimension count")
                shape = [reader.unpack("<Q") for _ in range(dimensions)]
                if any(dimension == 0 for dimension in shape):
                    raise ValueError("GGUF tensor has a zero-sized dimension")
                tensor_type = reader.unpack("<I")
                tensor_offset = reader.unpack("<Q")
                tensor_types[_TENSOR_TYPES.get(tensor_type, f"UNKNOWN_{tensor_type}")] += 1
                tensor_offsets.append(tensor_offset)

            alignment = metadata.get("general.alignment", 32)
            if not isinstance(alignment, int) or alignment < 8 or alignment > 1_048_576 or alignment % 8:
                raise ValueError("GGUF general.alignment is invalid")
            data_start = ((stream.tell() + alignment - 1) // alignment) * alignment
            if data_start > size:
                raise ValueError("GGUF is truncated before tensor data")
            if tensor_count and data_start == size:
                raise ValueError("GGUF is truncated and contains no tensor data")
            if tensor_offsets and (min(tensor_offsets) < 0 or max(tensor_offsets) >= size - data_start):
                raise ValueError("GGUF tensor data is truncated or has an out-of-range offset")
            if any(offset % alignment for offset in tensor_offsets):
                raise ValueError("GGUF tensor data offset violates general.alignment")

        result = {
            "success": True,
            "action": "gguf_inspect",
            "path": str(source),
            "size_bytes": size,
            "format": "GGUF",
            "version": version,
            "architecture": metadata["general.architecture"],
            "tensor_count": tensor_count,
            "metadata_count": metadata_count,
            "metadata": metadata,
            "metadata_summaries": summaries,
            "quantization": {
                "file_type_code": metadata.get("general.file_type"),
                "quantization_version": metadata.get("general.quantization_version"),
                "tensor_types": dict(sorted(tensor_types.items())),
                "dominant_tensor_type": tensor_types.most_common(1)[0][0] if tensor_types else None,
            },
            "tensor_data_offset": data_start,
            "structural_validation": {
                "passed": True,
                "checks": ["magic", "version", "metadata", "architecture", "tensor_descriptors", "alignment", "tensor_offsets"],
                "note": "Header and tensor descriptors were checked; tensor payload values and full model compatibility were not evaluated.",
            },
        }
        return json.dumps(result, ensure_ascii=False)
    except (OSError, ValueError, OverflowError, struct.error) as exc:
        return json.dumps({"success": False, "action": "gguf_inspect", "path": str(source), "error": str(exc)}, ensure_ascii=False)

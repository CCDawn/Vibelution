"""Measure complete lossless streams over fixed, public UTF-8 fixtures."""

import bz2
import lzma
import zlib

BASELINE = "zlib-6"
SOURCE = "内置公开小样例 · 无损压缩 v1"
DIRECTION = "minimize"
METRIC_NAME = "compressed_bytes"
UNIT = "bytes"

_CONFIGURATIONS = {
    BASELINE: ("zlib", 6),
    "zlib-9": ("zlib", 9),
    "bz2-9": ("bz2", 9),
    "xz-6": ("xz", 6),
    "zlib-1": ("zlib", 1),
}
CANDIDATES = tuple(name for name in _CONFIGURATIONS if name != BASELINE)
_DOCUMENTS = (
    "minute,station,reading\n"
    + "".join(
        f"{minute:03d},station-{minute % 4},{20 + minute % 17}\n"
        for minute in range(120)
    ),
    "".join(
        f"event={event:03d} status=ok action=sample region={('north', 'south')[event % 2]}\n"
        for event in range(96)
    ),
    "The archive stores each report alongside its review notes. " * 32
    + "复核记录随样本保留。\n" * 18,
)
SAMPLE_COUNT = len(_DOCUMENTS)


def protocol() -> dict:
    return {
        "documents": _DOCUMENTS,
        "encoding": "utf-8",
        "measurement": "sum of complete independent streams, verified byte-exact by decoding",
        "codecsAndLevels": _CONFIGURATIONS,
    }


def measure(method: str) -> tuple[float, tuple[int, ...]]:
    codec, level = _CONFIGURATIONS[method]
    sizes = []
    for document in _DOCUMENTS:
        original = document.encode("utf-8")
        try:
            if codec == "zlib":
                encoded = zlib.compress(original, level)
                decoded = zlib.decompress(encoded)
            elif codec == "bz2":
                encoded = bz2.compress(original, compresslevel=level)
                decoded = bz2.decompress(encoded)
            else:
                encoded = lzma.compress(original, format=lzma.FORMAT_XZ, preset=level)
                decoded = lzma.decompress(encoded, format=lzma.FORMAT_XZ)
        except (zlib.error, lzma.LZMAError, OSError, EOFError) as error:
            raise ValueError("压缩或解压失败") from error
        if decoded != original:
            raise ValueError("压缩回环未恢复原始字节")
        sizes.append(len(encoded))
    return sum(sizes), tuple(sizes)

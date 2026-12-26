"""Bound the transfer and decoded size independently, including compressed feeds."""
from __future__ import annotations

from gzip import GzipFile
from io import BytesIO
from time import monotonic
from zlib import error as ZlibError


def read_bounded(response, limit: int, *, transfer_seconds: float | None = None) -> bytes:
    if transfer_seconds is None or not hasattr(response, "read1"):
        data = response.read(limit + 1)
    else:
        # A socket timeout alone cannot bound a server that trickles a few bytes
        # at a time. Check the transfer budget between individual socket reads.
        deadline = monotonic() + transfer_seconds
        buf = bytearray()
        while len(buf) <= limit:
            chunk = response.read1(min(65536, limit + 1 - len(buf)))
            if monotonic() > deadline:
                raise TimeoutError("原文累计读取时间过长")
            if not chunk:
                break
            buf.extend(chunk)
        data = bytes(buf)
    size = getattr(response, "headers", {}).get("Content-Length", "")
    if isinstance(size, str) and size.isdecimal() and int(size) > len(data):
        raise OSError("响应提前结束")
    if len(data) > limit:
        raise ValueError("超过读取上限")
    if data.startswith(b"\x1f\x8b"):
        try:
            with GzipFile(fileobj=BytesIO(data)) as stream:
                data = stream.read(limit + 1)
        except (EOFError, ZlibError, OSError) as exc:
            raise OSError("压缩响应损坏或中断") from exc
        if len(data) > limit:
            raise ValueError("解压后超出读取上限")
    return data

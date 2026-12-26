"""Small per-market audit trail for collectors with custom (non-JSON) indexes."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar


_records = ContextVar("source_diagnostics", default=None)


@contextmanager
def recording():
    entries = []
    token = _records.set(entries)
    try:
        yield entries
    finally:
        _records.reset(token)


def trace(url, issue="", *, days=(), stage="目录"):
    entries = _records.get()
    if entries is None:
        return
    if isinstance(issue, Exception):
        from news_local_sources import reason
        issue = reason(issue)
    entry = {"url": url, "stage": stage, "issue": issue}
    if days:
        entry.update(date_from=str(min(days)), date_to=str(max(days)))
    if entry not in entries and len(entries) < 20:
        entries.append(entry)


def archive(url, days, window):
    covered = bool(days and min(days) <= window <= max(days))
    trace(url, "" if covered else ("日期范围未覆盖所选日" if days else "目录未提取到带日期的记录"), days=days)
    return covered

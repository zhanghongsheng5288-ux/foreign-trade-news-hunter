"""Optional local PDF text extraction when Poppler is unavailable."""
import io
import sys


def main():
    try:
        from pypdf import PdfReader
    except ImportError:
        return 2
    raw = sys.stdin.buffer.read(5_000_001)
    if len(raw) > 5_000_000:
        return 1
    reader = PdfReader(io.BytesIO(raw))
    for page in reader.pages[:3]:
        sys.stdout.buffer.write((page.extract_text()[:200_000] + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

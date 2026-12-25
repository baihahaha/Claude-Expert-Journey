"""Builds reports/short/<company>.pdf from the original annual reports: selected original pages, nothing rewritten.

    python shorten_reports.py        (downloads an original only if it is not in reports/original yet)
"""
import logging
import urllib.request
from pathlib import Path

import yaml
from pypdf import PdfReader, PdfWriter

HERE = Path(__file__).resolve().parent
ORIGINAL, SHORT = HERE / "reports" / "original", HERE / "reports" / "short"


def kept_pages(report: dict) -> list[int]:
    """Original page numbers in their original order, each page once."""
    return sorted({p for pages in report["pages"].values() for p in pages})


def main() -> None:
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    for folder in (ORIGINAL, SHORT):
        folder.mkdir(parents=True, exist_ok=True)
    for key, report in yaml.safe_load((HERE / "report_pages.yaml").read_text())["reports"].items():
        source = ORIGINAL / f"{key}.pdf"
        if not source.exists():
            req = urllib.request.Request(report["url"], headers={"User-Agent": "Mozilla/5.0"})
            source.write_bytes(urllib.request.urlopen(req, timeout=300).read())
        reader, writer = PdfReader(source), PdfWriter()
        for n, p in enumerate(kept_pages(report)):
            writer.add_page(reader.pages[p - 1])
            writer.add_outline_item(title=f"Original PDF page {p}: " + ", ".join(t.replace("_", " ") for t, l in report["pages"].items() if p in l), page_number=n)
        writer.compress_identical_objects()
        target = SHORT / f"{key}_2025_short.pdf"
        writer.write(target)
        print(f"{target.name}: {len(writer.pages)} of {len(reader.pages)} pages, {target.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

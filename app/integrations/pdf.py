"""Constrained PDF-rendering contract and deterministic test adapter.

The test adapter produces a valid, empty one-page PDF. It intentionally does
not interpret HTML or fetch local/network resources; production rendering is
not enabled by this module.
"""

from typing import Protocol


class PdfRenderer(Protocol):
    """Convert controlled HTML input into PDF bytes."""

    def render_html(self, html: str) -> bytes: ...


class TestPdfRenderer:
    """Return a stable blank PDF for tests without requiring WeasyPrint."""

    def render_html(self, html: str) -> bytes:
        del html
        return _BLANK_PDF


def _make_blank_pdf() -> bytes:
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1 1] /Resources << >> /Contents 4 0 R >>",
        b"<< /Length 0 >>\nstream\n\nendstream",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode("ascii"))
        pdf.extend(body)
        pdf.extend(b"\nendobj\n")

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)


_BLANK_PDF = _make_blank_pdf()

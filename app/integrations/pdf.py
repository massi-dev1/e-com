"""Constrained PDF-rendering contract and deterministic test adapter.

The test adapter produces a valid, empty one-page PDF. It intentionally does
not interpret HTML or fetch local/network resources; production rendering is
not enabled by this module.
"""

from typing import Protocol

from app.errors import AppError, ErrorCode


class PdfRenderer(Protocol):
    """Convert controlled HTML input into PDF bytes."""

    def render_html(self, html: str) -> bytes: ...


class TestPdfRenderer:
    """Return a stable blank PDF for tests without requiring WeasyPrint."""

    def render_html(self, html: str) -> bytes:
        del html
        return _BLANK_PDF


class WeasyPrintRenderer:
    """Production renderer with all external and local resource fetches denied."""

    @staticmethod
    def _deny_resource(url: str, timeout: int = 10, ssl_context=None) -> dict:
        del timeout, ssl_context
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"PDF templates cannot fetch resources: {url.split(':', 1)[0]}",
            422,
        )

    def render_html(self, html: str) -> bytes:
        try:
            from weasyprint import HTML
        except ImportError as exc:
            raise AppError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "The production PDF renderer is not installed.",
                503,
                retryable=True,
            ) from exc
        return HTML(string=html, url_fetcher=self._deny_resource).write_pdf()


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

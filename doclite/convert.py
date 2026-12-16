"""Conversion core: any supported file -> sectioned Markdown, via Marker."""
from dataclasses import dataclass
from functools import lru_cache

from doclite.sections import Section, join_markdown, split_sections

AUTO, NO_OCR, FAST, BALANCED = "auto", "no_ocr", "fast", "balanced"


class PasswordError(Exception):
    """The PDF needs a password."""


@dataclass
class Converted:
    pages: int
    sections: list[Section]

    @property
    def markdown(self) -> str:
        return join_markdown(self.sections)


@lru_cache(maxsize=1)
def _models():
    from marker.models import create_model_dict  # heavy import, load once per worker process

    return create_model_dict()


@lru_cache(maxsize=2)
def _converter(mode: str):
    from marker.converters.pdf import PdfConverter

    # fast mode OCRs only pages without a usable text layer; balanced is for math-heavy files
    return PdfConverter(artifact_dict=_models(), config={"mode": mode, "paginate_output": True})


def pick_mode(path: str) -> str:
    """no_ocr for PDFs with a text layer on every page (~10x faster); fast (OCR) for anything else."""
    import pypdfium2

    try:
        pdf = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as e:
        if getattr(e, "err_code", None) == 4:  # FPDF_ERR_PASSWORD
            raise PasswordError from e
        return FAST  # not a PDF (DOCX, PPTX, image...): Marker renders it itself
    try:
        # shortcut: a garbled text layer still counts as text; add Marker's bad-OCR check if test files show it.
        return NO_OCR if all(len(p.get_textpage().get_text_range().strip()) >= 20 for p in pdf) else FAST
    finally:
        pdf.close()


def convert_file(path: str, mode: str = AUTO) -> Converted:
    if mode == AUTO:
        mode = pick_mode(path)
    rendered = _converter(mode)(path)
    pages = len(rendered.metadata.get("page_stats") or []) or 1
    return Converted(pages=pages, sections=split_sections(rendered.markdown))

from __future__ import annotations

from io import BytesIO
from pathlib import PurePath
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from pypdf import PdfReader
from pypdf.errors import PdfReadError


class ResumeParseError(ValueError):
    """Raised when an uploaded resume is unsupported or unreadable."""


_PDF_CONTENT_TYPE = "application/pdf"
_DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
_DOCX_TEXT_TAG = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
_DOCX_PARAGRAPH_TAG = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
_DOCX_NUM_PROPERTIES_TAG = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr"
_DOCX_TAB_TAG = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tab"
_DOCX_BREAK_TAGS = {
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br",
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}cr",
}
_MAX_PDF_PAGES = 100
_MAX_DOCX_XML_BYTES = 2_000_000


def extract_resume_text(filename: str, content_type: str, content: bytes) -> str:
    extension = PurePath(filename).suffix.lower()
    media_type = content_type.split(";", maxsplit=1)[0].strip().lower()

    if extension == ".pdf" and media_type == _PDF_CONTENT_TYPE:
        return _extract_pdf_text(content)
    if extension == ".docx" and media_type == _DOCX_CONTENT_TYPE:
        return _extract_docx_text(content)
    raise ResumeParseError("Upload a PDF or DOCX resume with its matching file type.")


def _extract_pdf_text(content: bytes) -> str:
    if b"%PDF-" not in content[:1024]:
        raise ResumeParseError("The uploaded file is not a valid PDF.")

    try:
        reader = PdfReader(BytesIO(content), strict=False)
    except (PdfReadError, ValueError) as exc:
        raise ResumeParseError("The uploaded PDF could not be read.") from exc

    if len(reader.pages) > _MAX_PDF_PAGES:
        raise ResumeParseError("Resume PDFs must have 100 pages or fewer.")
    try:
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except (PdfReadError, ValueError) as exc:
        raise ResumeParseError("The uploaded PDF could not be read.") from exc
    if not text:
        raise ResumeParseError("No readable text was found in the PDF.")
    return text


def _extract_docx_text(content: bytes) -> str:
    try:
        with ZipFile(BytesIO(content)) as archive:
            if "[Content_Types].xml" not in archive.namelist():
                raise ResumeParseError("The uploaded file is not a valid DOCX document.")
            if "word/document.xml" not in archive.namelist():
                raise ResumeParseError("The DOCX document has no readable document body.")
            document_info = archive.getinfo("word/document.xml")
            if document_info.file_size > _MAX_DOCX_XML_BYTES:
                raise ResumeParseError("The DOCX document body is too large to process.")
            document_xml = archive.read("word/document.xml")
        root = ElementTree.fromstring(document_xml)
    except (BadZipFile, ElementTree.ParseError, OSError) as exc:
        raise ResumeParseError("The uploaded DOCX document could not be read.") from exc

    paragraphs: list[str] = []
    for paragraph in root.iter(_DOCX_PARAGRAPH_TAG):
        parts: list[str] = []
        for element in paragraph.iter():
            if element.tag == _DOCX_TEXT_TAG and element.text:
                parts.append(element.text)
            elif element.tag == _DOCX_TAB_TAG:
                parts.append("\t")
            elif element.tag in _DOCX_BREAK_TAGS:
                parts.append("\n")
        paragraph_text = "".join(parts).strip()
        if paragraph_text:
            if paragraph.find(f".//{_DOCX_NUM_PROPERTIES_TAG}") is not None:
                paragraph_text = f"• {paragraph_text}"
            paragraphs.append(paragraph_text)

    text = "\n".join(paragraphs)
    if not text:
        raise ResumeParseError("No readable text was found in the DOCX document.")
    return text

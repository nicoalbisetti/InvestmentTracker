import io
from functools import lru_cache
from typing import Optional

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect


def is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def open_pdf(data: bytes, password: Optional[str] = None):
    """Abre un PDF en memoria; la clave (si hay) se usa sólo acá, nunca se guarda ni se loguea."""
    return pdfplumber.open(io.BytesIO(data), password=password or "")


def is_encrypted(data: bytes) -> bool:
    """True si el PDF pide clave para abrirse."""
    try:
        with open_pdf(data):
            return False
    except Exception as e:  # noqa: BLE001
        return any(isinstance(a, PDFPasswordIncorrect) for a in getattr(e, "args", ()))


@lru_cache(maxsize=4)
def first_page_text(data: bytes, password: Optional[str] = None) -> str:
    """Texto de la primera página (para detectar el formato por contenido, no por nombre)."""
    try:
        with open_pdf(data, password) as pdf:
            return pdf.pages[0].extract_text() or ""
    except Exception:  # noqa: BLE001  (PDF corrupto o con otra clave: simplemente no es de este formato)
        return ""


def read_bytes(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()

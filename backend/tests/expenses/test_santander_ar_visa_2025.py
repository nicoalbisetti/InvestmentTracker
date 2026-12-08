import glob
import os
import pathlib

import pytest

from app.expenses.parsers import detect_parser, get_parser
from app.expenses.parsers._pdf import unwrap_pdf

DOCS = pathlib.Path(__file__).resolve().parents[3] / "docs" / "expenses"


def test_unwrap_pdf_extracts_pdf_from_mime_wrapper():
    wrapped = (b"------=_Part_1\r\nContent-Type: text/xml\r\n\r\n<xml/>\r\n------=_Part_1\r\nContent-Type: application/pdf\r\n\r\n"
               b"%PDF-1.4\nbody\n%%EOF\r\n------=_Part_1--")
    assert unwrap_pdf(wrapped) == b"%PDF-1.4\nbody\n%%EOF"
    plain = b"%PDF-1.7\nx\n%%EOF\n"
    assert unwrap_pdf(plain) is plain
    assert unwrap_pdf(b"a,b,c\n1,2,3") == b"a,b,c\n1,2,3"


REAL = sorted(glob.glob(str(DOCS / "Resumen Visa - *-2025.pdf")) + glob.glob(str(DOCS / "Resumen American Express - *-2025.pdf")))


@pytest.mark.skipif(not REAL, reason="resúmenes Visa/AMEX 2025 no disponibles")
def test_real_visa_and_amex_2025_statements_all_green(tmp_path):
    for f in REAL:
        data = unwrap_pdf(pathlib.Path(f).read_bytes())
        assert detect_parser(os.path.basename(f), data).key == "santander_ar_card_pdf"
        pdf = tmp_path / "x.pdf"; pdf.write_bytes(data)
        st = get_parser("santander_ar_card_pdf").parse(pdf)
        assert st.checks_ok, (os.path.basename(f), [(c.name, c.detail) for c in st.validation if not c.ok])

from datetime import date
from decimal import Decimal

from app.expenses.parsers.santander_ar_card_pdf import parse_lines


def _w(text, x0):
    return {"text": text, "x0": x0}


def _line(top, *words):
    return (top, list(words))


def test_description_starting_at_left_edge_is_kept():
    """Sin marca de columna la descripción arranca en x≈129,6 (< X_REF=130): no puede perder su primera palabra."""
    pages = [[
        _line(100, _w("25", 20), _w("Nov", 44), _w("01", 67), _w("007287", 82), _w("*", 115),
              _w("DLO*DIDI", 129.6), _w("4.200,00", 413)),
        _line(110, _w("22", 67), _w("000983", 82), _w("*", 115), _w("TIENDA", 129.6), _w("UNO", 173), _w("2.500,00", 408)),
        _line(120, _w("10", 67), _w("008852", 82), _w("*", 122), _w("TIENDA DOS", 136.8), _w("9.000,00", 420)),
    ]]
    items, _, _ = parse_lines(pages, date(2025, 12, 9))
    assert [i["desc"] for i in items] == ["DLO*DIDI", "TIENDA UNO", "TIENDA DOS"]
    assert items[0]["ars"] == Decimal("4200.00")

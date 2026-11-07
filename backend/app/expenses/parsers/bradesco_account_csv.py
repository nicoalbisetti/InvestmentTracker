"""Cuenta corriente Bradesco (Brasil). Preámbulo 'Extrato de: Ag: … | Conta: …' y encabezado
'Data;Histórico;Docto.;Crédito (R$);Débito (R$);Saldo (R$)'. Crédito y débito vienen en columnas separadas."""
from decimal import Decimal

from app.expenses.parsers._csv import dict_rows, parse_date, read_text
from app.expenses.parsers.base import Check, ParsedRow, ParsedStatement, ParseError
from app.expenses.parsers.numbers import parse_money

PREAMBLE = "Extrato de: Ag:"
HEADER_PREFIX = "Data;Histórico;Docto.;Crédito (R$)"


class BradescoAccountCsv:
    key = "bradesco_account_csv"

    def detect(self, filename: str, head_bytes: bytes) -> bool:
        head = head_bytes.decode("utf-8-sig", errors="ignore")
        return PREAMBLE in head and HEADER_PREFIX in head

    def parse(self, path, **_) -> ParsedStatement:
        lines = read_text(path).splitlines()
        idx = next((i for i, l in enumerate(lines) if l.startswith(HEADER_PREFIX)), None)
        if idx is None:
            raise ParseError("No se encontró el encabezado de movimientos")
        # El bloque de movimientos termina en la primera fila sin fecha (siguen notas y 'Lançamentos periódicos').
        block = [lines[idx]]
        for l in lines[idx + 1:]:
            if not l.split(";", 1)[0].strip():
                break
            block.append(l)

        rows: list[ParsedRow] = []
        for r in dict_rows("\n".join(block)):
            credit, debit = parse_money(r["Crédito (R$)"]), parse_money(r["Débito (R$)"])
            balance = parse_money(r["Saldo (R$)"])
            if balance is None or (credit is None) == (debit is None):
                raise ParseError("Importe o saldo inválido")
            # Docto. no es external_id: la cuota del crédito repite el mismo número todos los meses.
            rows.append(ParsedRow(
                date=parse_date(r["Data"]), description_raw=(r["Histórico"] or "").strip(),
                amount=credit if credit is not None else -debit, currency="BRL", balance_after=balance,
            ))

        # Orden cronológico del archivo; la primera fila no tiene saldo anterior, así que se valida desde la segunda.
        breaks = sum(
            1 for a, b in zip(rows, rows[1:]) if abs(a.balance_after + b.amount - b.balance_after) > Decimal("0.005")
        )
        checks = [
            Check("rows_found", bool(rows), f"{len(rows)} filas"),
            Check("running_balance", breaks == 0, f"{breaks} saltos de saldo"),
        ]
        return ParsedStatement(
            parser_key=self.key, rows=rows, currencies=["BRL"],
            period_start=rows[0].date if rows else None, period_end=rows[-1].date if rows else None,
            declared_totals={"closing_balance": rows[-1].balance_after if rows else None},
            validation=checks,
        )

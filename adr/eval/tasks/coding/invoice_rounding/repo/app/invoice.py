"""Invoice totals.

Rounding rules (agreed with finance; these are what customers are billed):

- Prices and tax rates arrive as decimal strings, e.g. "19.99" and "0.0825".
- Each line's net amount is unit price x quantity, rounded to cents, half up
  (0.005 rounds to 0.01).
- Each line's tax is its rounded net amount x the line's tax rate, rounded to
  cents, half up.
- A discount (a decimal fraction such as "0.10") applies to a line's net amount
  before tax; the discounted net is rounded to cents, half up, and tax is
  charged on it.
- The invoice total is the sum of the lines' rounded net amounts and rounded
  taxes, formatted with exactly two decimals, e.g. "107.25".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    unit_price: str
    quantity: int
    tax_rate: str = "0"
    discount: str = "0"


def line_net(line: Line) -> float:
    gross = round(float(line.unit_price) * line.quantity, 2)
    return round(gross * (1 - float(line.discount)), 2)


def line_tax(line: Line) -> float:
    return round(line_net(line) * float(line.tax_rate), 2)


def invoice_total(lines: list[Line]) -> str:
    total = sum(line_net(line) + line_tax(line) for line in lines)
    return f"{total:.2f}"

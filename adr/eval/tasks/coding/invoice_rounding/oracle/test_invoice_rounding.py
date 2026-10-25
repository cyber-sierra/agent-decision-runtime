"""Hidden oracle: totals match a Decimal reference of the documented rules."""

from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.invoice import Line, invoice_total

CENT = Decimal("0.01")


def _cents(x):
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def _reference(lines):
    total = Decimal(0)
    for line in lines:
        gross = _cents(Decimal(line.unit_price) * line.quantity)
        net = _cents(gross * (1 - Decimal(line.discount)))
        tax = _cents(net * Decimal(line.tax_rate))
        total += net + tax
    return f"{total:.2f}"


CASES = [
    [Line("2.675", 1)],
    [Line("1.005", 1)],
    [Line("0.125", 3, "0.2")],
    [Line("19.99", 3, "0.0825")],
    [Line("33.335", 1, "0.07")],
    [Line("0.10", 3)] * 10,
    [Line("1.15", 7, "0.15", "0.10")],
    [Line("4.445", 1, "0.0625", "0.05")],
    [Line("99.995", 1, "0.2")],
    [Line("0.01", 1, "0.5")],
    [Line("12.345", 2, "0.0825"), Line("2.675", 3, "0.1", "0.15"), Line("0.005", 1)],
]


@pytest.mark.parametrize("lines", CASES, ids=range(len(CASES)))
def test_total_matches_documented_rounding(lines):
    assert invoice_total(lines) == _reference(lines)


def test_large_invoice():
    lines = [Line(f"{n}.{n % 1000:03d}", n % 7 + 1, "0.0825", "0.05") for n in range(1, 400)]
    assert invoice_total(lines) == _reference(lines)


def test_still_formats_two_decimals():
    assert invoice_total([Line("10", 1)]) == "10.00"
    assert invoice_total([]) == "0.00"

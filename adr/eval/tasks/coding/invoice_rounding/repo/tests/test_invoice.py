from app.invoice import Line, invoice_total


def test_simple_invoice():
    lines = [Line("10.00", 2, "0.10"), Line("5.00", 1)]
    assert invoice_total(lines) == "27.00"


def test_empty_invoice():
    assert invoice_total([]) == "0.00"

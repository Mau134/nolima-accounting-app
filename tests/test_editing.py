"""Editing saved documents and optional withholding tax (version 1.4.6).
Run: python -m pytest tests -q"""
import tempfile
from pathlib import Path

from test_core import AccError, acc, new_books

D = "2026-10-01"


def svc(b, amount):
    return [{"account_id": acc(b, "4030"), "description": "Conference hall", "qty": 1, "unit_price": amount,
             "vat_rate": 16.5}]


def tb_balanced(b):
    tb = b.trial_balance()
    rows = tb["rows"] if isinstance(tb, dict) else tb
    dr = round(sum(r["debit"] for r in rows), 2)
    cr = round(sum(r["credit"] for r in rows), 2)
    assert dr == cr, (dr, cr)


def test_optional_wht_by_rate_on_subtotal():
    b = new_books()
    assert b.wht_rate == 3.0            # default offered on invoices
    cust = b.save_contact("customer", "Ministry of Health")
    rec = b.account_by_subtype("wht_receivable")["id"]
    # exempt invoice: no WHT at all
    i1 = b.create_invoice("sale", cust, D, svc(b, 100000))
    assert (b.invoice(i1)["wht"] or 0) == 0 and b.balance(rec) == 0
    # WHT at 3% of the subtotal (before VAT), straight to the WHT account
    i2 = b.create_invoice("sale", cust, D, svc(b, 100000), wht_rate=3)
    inv = b.invoice(i2)
    assert inv["total"] == 116500 and inv["wht"] == 3000 and inv["wht_rate"] == 3
    assert b.balance(rec) == 3000
    assert round(inv["total"] - inv["amount_paid"], 2) == 113500      # what the customer actually pays
    b.set_setting("wht_rate", "10")
    assert b.wht_rate == 10.0
    for bad in (-1, 100):
        try:
            b.create_invoice("sale", cust, D, svc(b, 1), wht_rate=bad); assert False
        except AccError:
            pass
    tb_balanced(b)


def test_wht_not_printed_on_invoice():
    from pypdf import PdfReader
    from nolima_acc import pdfdocs
    b = new_books()
    cust = b.save_contact("customer", "World Vision")
    i = b.create_invoice("sale", cust, D, svc(b, 200000), wht_rate=3)
    out = pdfdocs.invoice_pdf(b, i, Path(tempfile.mkdtemp()) / "i.pdf")
    text = " ".join(p.extract_text() for p in PdfReader(str(out)).pages).upper()
    assert "WITHHOLDING" not in text and "WHT" not in text
    assert "233,000.00" in text            # full total shown, no balance-due reduction
    assert "BALANCE DUE" not in text
    # after a real part payment the balance due ignores the WHT
    b.record_payment("receipt", cust, D, acc(b, "1010"), 100000, {i: 100000})
    out = pdfdocs.invoice_pdf(b, i, Path(tempfile.mkdtemp()) / "i.pdf")
    text = " ".join(p.extract_text() for p in PdfReader(str(out)).pages).upper()
    assert "BALANCE DUE" in text and "133,000.00" in text and "WITHHOLDING" not in text


def test_edit_invoice_reposts_and_keeps_number():
    b = new_books()
    cust = b.save_contact("customer", "Ministry of Health")
    other = b.save_contact("customer", "UNICEF")
    ar = b.account_by_subtype("receivable")["id"]
    rec = b.account_by_subtype("wht_receivable")["id"]
    vat = b.account_by_subtype("vat_output")["id"]
    i = b.create_invoice("sale", cust, D, svc(b, 100000), wht_rate=3)
    number = b.invoice(i)["number"]
    # fix the price, turn WHT off (customer turned out to be exempt), change customer and date
    b.edit_invoice(i, other, "2026-10-05", svc(b, 120000), memo="Corrected price", reference="LPO 77")
    inv = b.invoice(i)
    assert inv["number"] == number and inv["contact_id"] == other and inv["date"] == "2026-10-05"
    assert inv["total"] == 139800 and (inv["wht"] or 0) == 0 and inv["revision"] == 1 and inv["status"] == "open"
    assert b.balance(ar) == 139800 and b.balance(rec) == 0 and b.balance(vat) == 19800
    assert len(b.invoice_lines(i)) == 1
    assert b.val("SELECT COUNT(*) FROM journal_entries WHERE source_id=? AND source_type IN ('invoice','wht')",
                 (i,)) == 1                       # old entries replaced, not piled up
    # turn WHT back on at another rate
    b.edit_invoice(i, other, "2026-10-05", svc(b, 120000), wht_rate=10)
    assert b.invoice(i)["wht"] == 12000 and b.balance(rec) == 12000 and b.invoice(i)["revision"] == 2
    assert b.wht_summary("2000-01-01", "2100-01-01")["certificates_total"] == 12000
    assert b.one("SELECT 1 FROM audit_log WHERE action='edit' AND entity='invoice' AND entity_id=?", (i,))
    tb_balanced(b)


def test_edit_invoice_with_receipt_and_stock():
    b = new_books(method="cogs")
    cust = b.save_contact("customer", "Lodge guest")
    sup = b.save_contact("supplier", "Carlsberg")
    beer = b.save_item("Beer", "stock", sale_price=2500, income_account_id=acc(b, "4020"),
                       expense_account_id=acc(b, "5020"))
    b.create_invoice("bill", sup, D, [{"item_id": beer, "qty": 50, "unit_price": 1000, "vat_rate": 0}])
    i = b.create_invoice("sale", cust, D, [{"item_id": beer, "qty": 10, "unit_price": 2500, "vat_rate": 0}])
    qty = lambda: b.val("SELECT qty_on_hand FROM items WHERE id=?", (beer,))
    assert qty() == 40
    pid = b.record_payment("receipt", cust, D, acc(b, "1010"), 20000, {i: 20000})
    # 10 bottles were really 12: stock and cost of sales follow, the receipt stays applied
    b.edit_invoice(i, cust, D, [{"item_id": beer, "qty": 12, "unit_price": 2500, "vat_rate": 0}])
    inv = b.invoice(i)
    assert qty() == 38 and inv["total"] == 30000 and inv["amount_paid"] == 20000 and inv["status"] == "partial"
    assert b.balance(b.account_by_subtype("inventory")["id"]) == 38000
    # cannot cut the total below what has been received, or move it to another customer
    for args in ((cust, [{"item_id": beer, "qty": 2, "unit_price": 2500, "vat_rate": 0}]),
                 (b.save_contact("customer", "X"), [{"item_id": beer, "qty": 12, "unit_price": 2500, "vat_rate": 0}])):
        try:
            b.edit_invoice(i, args[0], D, args[1]); assert False
        except AccError:
            pass
    assert qty() == 38 and b.invoice(i)["total"] == 30000      # a failed edit changes nothing
    # cannot sell more than is in stock after giving back the old quantity
    try:
        b.edit_invoice(i, cust, D, [{"item_id": beer, "qty": 51, "unit_price": 2500, "vat_rate": 0}]); assert False
    except AccError:
        pass
    assert qty() == 38
    b.delete_payment(pid)
    b.void_invoice(i, "test")
    assert qty() == 50
    try:
        b.edit_invoice(i, cust, D, svc(b, 1)); assert False
    except AccError:
        pass
    tb_balanced(b)


def test_edit_quote():
    b = new_books(levy=1)
    cust = b.save_contact("customer", "Ministry of Health")
    q = b.create_quote(cust, D, svc(b, 100000))
    number = b.quote(q)["number"]
    b.edit_quote(q, cust, D, svc(b, 90000) + svc(b, 5000), valid_until="2026-11-30", memo="Revised", apply_levy=False)
    qq = b.quote(q)
    assert qq["number"] == number and qq["subtotal"] == 95000 and qq["levy"] == 0 and qq["revision"] == 1
    assert qq["valid_until"] == "2026-11-30" and len(b.quote_lines(q)) == 2
    inv = b.convert_quote(q, D)
    assert b.invoice(inv)["subtotal"] == 95000
    try:
        b.edit_quote(q, cust, D, svc(b, 1)); assert False
    except AccError:
        pass


def test_edit_receipt():
    b = new_books()
    cust = b.save_contact("customer", "Ministry of Health")
    bank, cash = acc(b, "1010"), b.account_by_subtype("cash")["id"]
    i1 = b.create_invoice("sale", cust, D, svc(b, 100000))     # 116,500
    i2 = b.create_invoice("sale", cust, D, svc(b, 50000))      # 58,250
    pid = b.record_payment("receipt", cust, D, bank, 116500, {i1: 116500})
    number = b.payment(pid)["number"]
    assert b.invoice(i1)["status"] == "paid"
    # the money was really 150,000 into cash: 116,500 to the first invoice and the rest to the second
    b.edit_payment(pid, cust, "2026-10-02", cash, 150000, {i1: 116500, i2: 33500}, "Cash", "R-9")
    p = b.payment(pid)
    assert p["number"] == number and p["amount"] == 150000 and p["account_id"] == cash and p["revision"] == 1
    assert b.balance(bank) == 0 and b.balance(cash) == 150000
    assert b.invoice(i1)["status"] == "paid" and b.invoice(i2)["amount_paid"] == 33500
    assert b.payment_allocations(pid) == {i1: 116500, i2: 33500}
    # cut it back: the invoices it paid become unpaid again
    b.edit_payment(pid, cust, "2026-10-02", cash, 50000, {i1: 50000})
    assert b.invoice(i1)["status"] == "partial" and b.invoice(i2)["status"] == "open"
    # over-allocation is refused and nothing changes
    try:
        b.edit_payment(pid, cust, "2026-10-02", cash, 10, {i1: 50000}); assert False
    except AccError:
        pass
    assert b.payment(pid)["amount"] == 50000 and b.invoice(i1)["amount_paid"] == 50000
    tb_balanced(b)

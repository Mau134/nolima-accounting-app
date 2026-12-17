"""PDF files for customer documents: invoices, quotations, receipts / payment vouchers and statements.

Drawn directly with ReportLab, so no browser or printer driver is needed. The layout follows the
lodge's own quotation (company left, title centre, logo right; DATE / TOTAL / DUE boxes; one TAX line;
TAX SUMMARY; bank details; address footer).
"""
from __future__ import annotations

import base64
import io
import re
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (Flowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from . import config as C

W, H = A4
LM = RM = 16 * mm
CW = W - LM - RM
GREY = colors.HexColor("#D0D0D0")
RULE = colors.HexColor("#BBBBBB")
MUTED = colors.HexColor("#555555")
INK = colors.HexColor("#111111")


def _st(size=9.5, font="Helvetica", color=INK, align=TA_LEFT, lead=None):
    return ParagraphStyle("s", fontName=font, fontSize=size, leading=lead or size * 1.3, textColor=color,
                          alignment=align)


S = _st()
SB = _st(font="Helvetica-Bold")
SR = _st(align=TA_RIGHT)
SRB = _st(font="Helvetica-Bold", align=TA_RIGHT)
SMALL = _st(8, color=MUTED)
TH = _st(7.8, "Helvetica-Bold")
THR = _st(7.8, "Helvetica-Bold", align=TA_RIGHT)


def _x(s):
    """Escape text for ReportLab paragraphs."""
    return (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _m(v):
    v = float(v or 0)
    return f"({abs(v):,.2f})" if v < -0.004 else f"{v:,.2f}"


def _d(iso):
    try:
        y, m, d = str(iso).split("-")
        return f"{d}/{m}/{y}"
    except ValueError:
        return _x(iso)


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9 ._-]+", "", str(text)).strip()[:60] or "document"


def default_filename(kind, number, contact=""):
    label = {"sale": "Invoice", "bill": "Bill", "quote": "Quotation", "receipt": "Receipt",
             "payment": "Payment voucher", "statement": "Statement"}[kind]
    return safe_name(f"{label} {number} {contact}") + ".pdf"


def downloads_dir() -> Path:
    """Where PDFs are saved by default: the user's Downloads folder (or the data folder's exports)."""
    d = Path.home() / "Downloads"
    if d.is_dir():
        return d
    d = C.data_dir() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ building blocks
def _logo(books, max_w=48 * mm, max_h=20 * mm):
    b64 = books.setting("logo_png", "") or ""
    if not b64:
        return ""
    try:
        raw = base64.b64decode(b64)
        iw, ih = ImageReader(io.BytesIO(raw)).getSize()
        k = min(max_w / iw, max_h / ih)
        img = Image(io.BytesIO(raw), iw * k, ih * k)
        img.hAlign = "RIGHT"
        return img
    except Exception:
        return ""


def _top(books, title):
    co = books.company()
    left = Paragraph(f"<font size=11.5><b>{_x(co['company_name'])}</b></font><br/><br/>{_x(co['email'])}"
                     + (f"<br/>VAT Registration No. {_x(co['tpin'])}" if co["tpin"] else ""), _st(9.5, lead=12.5))
    size = 19 if len(title) <= 18 else (16 if len(title) <= 24 else 13.5)
    mid = Paragraph(f"<b>{_x(title)}</b>", _st(size, "Helvetica-Bold", align=TA_CENTER, lead=size * 1.2))
    t = Table([[left, mid, _logo(books)]], colWidths=[CW * 0.34, CW * 0.40, CW * 0.26])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return [t, Spacer(1, 7 * mm), _Rule(1.6), Spacer(1, 2 * mm)]


class _Rule(Flowable):
    def __init__(self, width=1, color=INK):
        super().__init__()
        self.lw, self.color = width, color

    def wrap(self, aw, ah):
        self.aw = aw
        return aw, self.lw

    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.lw)
        self.canv.line(0, 0, self.aw, 0)


def _address_and_boxes(label, name, address, reference, boxes):
    lines = [x for x in [name] + (address or "").splitlines() if x]
    addr = Paragraph(f"<font size=7.5><u><b>{label}</b></u></font><br/>" + "<br/>".join(_x(x) for x in lines)
                     + (f"<br/><font color='#555555'>Ref: {_x(reference)}</font>" if reference else ""),
                     _st(9.5, lead=13))
    cells, styles = [], []
    for i, (lab, val, dark) in enumerate(boxes):
        col = "white" if dark else "#111111"
        cells.append(Paragraph(f"<font color='{col}'>{lab}<br/>{'<b>' if dark else ''}{val}"
                               f"{'</b>' if dark else ''}</font>", _st(9.5, align=TA_CENTER, lead=13.5)))
        styles.append(("BACKGROUND", (i, 0), (i, 0), colors.black if dark else GREY))
    bt = Table([cells], colWidths=[26 * mm, 36 * mm, 26 * mm][:len(cells)])
    bt.setStyle(TableStyle(styles + [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 8),
                                     ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                                     ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK)]))
    t = Table([[addr, bt]], colWidths=[CW - 90 * mm, 90 * mm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _lines(lines):
    has_disc = any((l["discount_pct"] or 0) for l in lines)
    has_date = any((l["line_date"] or "") for l in lines)
    head = (["DATE"] if has_date else []) + ["DESCRIPTION", "QTY", "RATE"] + (["DISC."] if has_disc else []) + ["AMOUNT"]
    widths = ([22 * mm] if has_date else []) + [None, 15 * mm, 26 * mm] + ([14 * mm] if has_disc else []) + [30 * mm]
    fixed = sum(w for w in widths if w)
    widths = [w or (CW - fixed) for w in widths]
    right = {i for i, h in enumerate(head) if h in ("QTY", "RATE", "DISC.", "AMOUNT")}
    data = [[Paragraph(h, THR if i in right else TH) for i, h in enumerate(head)]]
    for l in lines:
        row = ([Paragraph(_x(l["line_date"]), S)] if has_date else []) + [
            Paragraph(_x(l["description"]), S), Paragraph(f"{l['qty']:g}", SR), Paragraph(_m(l["unit_price"]), SR)]
        if has_disc:
            row.append(Paragraph(f"{(l['discount_pct'] or 0):g}%", SR))
        row.append(Paragraph(_m(l["net"]), SR))
        data.append(row)
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.6, RULE), ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
                           ("LINEBELOW", (0, -1), (-1, -1), 0.6, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                           ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]))
    return t


def _totals(rows, big_label, big_value):
    data = [[Paragraph(k, S), Paragraph(v, SR)] for k, v in rows]
    data.append([Paragraph(big_label, _st(11)), Paragraph(f"MK{_m(big_value)}", _st(16, align=TA_RIGHT, lead=19))])
    t = Table(data, colWidths=[42 * mm, 58 * mm])
    n = len(data) - 1
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                           ("LINEABOVE", (0, n), (-1, n), 0.6, RULE), ("LINEBELOW", (0, n), (-1, n), 0.9, INK),
                           ("TOPPADDING", (0, n), (-1, n), 9), ("BOTTOMPADDING", (0, n), (-1, n), 9),
                           ("VALIGN", (0, n), (-1, n), "MIDDLE")]))
    t.hAlign = "RIGHT"
    return t


def _tax_summary(books, lines, doc):
    co = books.company()
    rows = []
    if doc["levy"]:
        rows.append((f"Ministry of Tourism @ {float(co['tourism_levy_rate'] or 0):g}%", doc["levy"], doc["subtotal"]))
    for rate in sorted({l["vat_rate"] for l in lines if l["vat_rate"]}):
        rows.append((f"Malawi Revenue Authority @ {rate:g}%",
                     sum(l["vat"] for l in lines if l["vat_rate"] == rate),
                     sum(l["net"] for l in lines if l["vat_rate"] == rate)))
    if not rows:
        return []
    data = [[Paragraph("RATE", THR), Paragraph("TAX", THR), Paragraph("NET", THR)]]
    data += [[Paragraph(_x(n), SR), Paragraph(_m(t), SR), Paragraph(_m(net), SR)] for n, t, net in rows]
    t = Table(data, colWidths=[CW * 0.42, CW * 0.29, CW * 0.29])
    t.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.6, RULE), ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
                           ("LINEBELOW", (0, -1), (-1, -1), 0.6, RULE), ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return [KeepTogether([Paragraph("TAX SUMMARY", _st(11)), Spacer(1, 2 * mm), t])]


def _banks(books):
    banks = [b for b in books.banks() if b["name"].strip() or b["account_no"].strip()]
    mm_ = (books.setting("mobile_money", "") or "").strip()
    if not banks and not mm_:
        return []
    cells = []
    for b in banks:
        txt = f"<b>{_x(b['name'])}</b>"
        if b["branch"]:
            txt += f"<br/><font color='#555555'>Branch:</font> {_x(b['branch'])}"
        if b["account_name"]:
            txt += f"<br/><font color='#555555'>Account name:</font> {_x(b['account_name'])}"
        if b["account_no"]:
            txt += f"<br/><font color='#555555'>Account no.:</font> <b>{_x(b['account_no'])}</b>"
        cells.append(Paragraph(txt, _st(8.6, lead=11.5)))
    rows = [[Paragraph("<b>PAYMENT DETAILS</b>", _st(7.8))]]
    if cells:
        inner = Table([cells], colWidths=[(CW - 8 * mm) / len(cells)] * len(cells))
        inner.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        rows.append([inner])
    if mm_:
        rows.append([Paragraph(f"<font color='#555555'>Mobile money:</font> <b>{_x(mm_)}</b>", _st(8.6))])
    t = Table(rows, colWidths=[CW])
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CCCCCC")),
                           ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm), ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return [Spacer(1, 5 * mm), KeepTogether(t)]


def _signatures(left, right):
    t = Table([[Paragraph(left, _st(8.5)), "", Paragraph(right, _st(8.5))]], colWidths=[CW * 0.45, CW * 0.1, CW * 0.45])
    t.setStyle(TableStyle([("LINEABOVE", (0, 0), (0, 0), 0.8, INK), ("LINEABOVE", (2, 0), (2, 0), 0.8, INK),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return [Spacer(1, 16 * mm), t]


def _build(books, path, title, story):
    co = books.company()
    bits = [x for x in ["Address| " + " ".join((co["address"] or "").split()) if co["address"] else "",
                        "Cell:" + co["phone"] if co["phone"] else ""] if x]
    foot = [co["company_name"], " | ".join(bits)] + ([f"Email: {co['email']}"] if co["email"] else [])

    def on_page(c, doc):
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.setFillColor(INK)
        y = 12 * mm
        for line in foot:
            if line:
                c.drawCentredString(W / 2, y, line)
                y -= 3.4 * mm
        if doc.page > 1 or getattr(doc, "_multi", False):
            c.drawRightString(W - RM, 7 * mm, f"Page {doc.page}")
        c.restoreState()

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=LM, rightMargin=RM, topMargin=14 * mm,
                            bottomMargin=24 * mm, title=title, author=co["company_name"],
                            creator=f"{C.APP_NAME} {C.VERSION}")
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return path


# ------------------------------------------------------------------ documents
def invoice_pdf(books, inv_id, path):
    inv, lines = books.invoice(inv_id), books.invoice_lines(inv_id)
    kind = inv["kind"]
    title = f"{'Invoice' if kind == 'sale' else 'Supplier bill'}  {inv['number']}"
    # withholding tax is kept in the books only (Withholding Tax Receivable); it is never printed on the invoice,
    # so the invoice shows the full amount and only money actually received counts as paid
    paid = (inv["amount_paid"] or 0) - (inv["wht"] or 0)
    balance = inv["total"] - paid
    show_balance = inv["status"] != "void" and paid > 0.004
    big_label, big = ("BALANCE DUE", balance) if show_balance else ("TOTAL", inv["total"])
    rows = []
    if inv["discount"]:
        rows.append(("DISCOUNT", f"({_m(inv['discount'])})"))
    rows += [("SUBTOTAL", _m(inv["subtotal"])), ("TAX", _m((inv["vat"] or 0) + (inv["levy"] or 0)))]
    if show_balance:
        rows.append(("TOTAL", _m(inv["total"])))
        rows.append(("PAID", f"({_m(paid)})"))
    story = _top(books, title)
    story.append(_address_and_boxes("SUPPLIER" if kind == "bill" else "ADDRESS", inv["contact"], inv["address"],
                                    inv["reference"], [("DATE", _d(inv["date"]), False),
                                                       (big_label, f"MK{_m(big)}", True),
                                                       ("DUE<br/>DATE", _d(inv["due_date"]), False)]))
    story += [Spacer(1, 12 * mm), _lines(lines), Spacer(1, 1 * mm), _totals(rows, big_label, big),
              Spacer(1, 2 * mm), Paragraph("THANK YOU.", _st(9.5, align=TA_RIGHT)), Spacer(1, 5 * mm)]
    story += _tax_summary(books, lines, inv)
    if inv["status"] == "void":
        story += [Spacer(1, 4 * mm), Paragraph("<b>VOID</b> - this invoice has been cancelled.", _st(10))]
    elif kind == "sale" and inv["status"] != "paid" and books.setting("payment_terms", ""):
        story += [Spacer(1, 4 * mm), Paragraph(_x(books.setting("payment_terms", "")), SMALL)]
    if inv["memo"]:
        story += [Spacer(1, 3 * mm), Paragraph(_x(inv["memo"]), S)]
    if kind == "sale":
        story += _banks(books)
    return _build(books, path, title, story)


def quote_pdf(books, qid, path):
    q, lines = books.quote(qid), books.quote_lines(qid)
    title = f"Quote  {q['number']}"
    rows = []
    if q["discount"]:
        rows.append(("DISCOUNT", f"({_m(q['discount'])})"))
    rows += [("SUBTOTAL", _m(q["subtotal"])), ("TAX", _m((q["vat"] or 0) + (q["levy"] or 0)))]
    story = _top(books, title)
    story.append(_address_and_boxes("ADDRESS", q["contact"], q["address"], q["reference"],
                                    [("DATE", _d(q["date"]), False), ("TOTAL", f"MK{_m(q['total'])}", True),
                                     ("EXPIRATION<br/>DATE", _d(q["valid_until"]), False)]))
    story += [Spacer(1, 12 * mm), _lines(lines), Spacer(1, 1 * mm), _totals(rows, "TOTAL", q["total"]),
              Spacer(1, 2 * mm), Paragraph("THANK YOU.", _st(9.5, align=TA_RIGHT)), Spacer(1, 5 * mm)]
    story += _tax_summary(books, lines, q)
    if q["memo"]:
        story += [Spacer(1, 3 * mm), Paragraph(_x(q["memo"]), S)]
    story += _banks(books)
    story += _signatures("Accepted By", "Accepted Date")
    return _build(books, path, title, story)


def payment_pdf(books, payment_id, path):
    p = books.one("SELECT p.*, c.name AS contact, c.address, a.name AS account FROM payments p JOIN contacts c "
                  "ON c.id=p.contact_id JOIN accounts a ON a.id=p.account_id WHERE p.id=?", (payment_id,))
    allocs = books.q("SELECT i.number, i.total, i.amount_paid, a.amount FROM allocations a JOIN invoices i "
                     "ON i.id=a.invoice_id WHERE a.payment_id=?", (payment_id,))
    receipt = p["kind"] == "receipt"
    part = any(a["total"] - a["amount_paid"] > 0.005 for a in allocs)
    title = f"{'Receipt' if receipt else 'Payment voucher'}  {p['number']}"
    wht = p["wht"] or 0
    story = _top(books, title)
    story.append(_address_and_boxes("RECEIVED FROM" if receipt else "PAID TO", p["contact"], p["address"],
                                    p["reference"], [("DATE", _d(p["date"]), False),
                                                     ("AMOUNT", f"MK{_m(p['amount'])}", True),
                                                     ("METHOD", _x(p["method"] or "-"), False)]))
    story.append(Spacer(1, 10 * mm))
    if part:
        story += [Paragraph("<b>PART PAYMENT</b>", _st(10.5)), Spacer(1, 3 * mm)]
    info = [["Amount " + ("received" if receipt else "paid"), f"MK{_m(p['amount'])}"],
            ["Paid " + ("into" if receipt else "from"), _x(p["account"])]]
    if p["reference"]:
        info.append(["Reference", _x(p["reference"])])
    if wht:
        info += [["Withholding tax", _m(wht)], ["Total settled", _m(p["amount"] + wht)]]
    it = Table([[Paragraph(k, SMALL), Paragraph(v, SB)] for k, v in info], colWidths=[45 * mm, CW - 45 * mm])
    it.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    story += [it, Spacer(1, 6 * mm)]
    if allocs:
        data = [[Paragraph(h, TH if i == 0 else THR) for i, h in
                 enumerate(["INVOICE", "INVOICE TOTAL", "APPLIED NOW", "BALANCE STILL DUE"])]]
        data += [[Paragraph(_x(a["number"]), S), Paragraph(_m(a["total"]), SR), Paragraph(_m(a["amount"]), SR),
                  Paragraph(_m(a["total"] - a["amount_paid"]), SR)] for a in allocs]
        t = Table(data, colWidths=[CW * 0.31, CW * 0.23, CW * 0.23, CW * 0.23])
        t.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.6, RULE), ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
                               ("LINEBELOW", (0, -1), (-1, -1), 0.6, RULE), ("TOPPADDING", (0, 0), (-1, -1), 4),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        story.append(t)
    if p["status"] == "void":
        story += [Spacer(1, 4 * mm), Paragraph("<b>VOID</b> - this payment has been cancelled.", _st(10))]
    story += [Spacer(1, 4 * mm), Paragraph("THANK YOU.", _st(9.5, align=TA_RIGHT))]
    if receipt:
        story += _banks(books)
    story += _signatures("Received by" if receipt else "Approved by", "Signature")
    return _build(books, path, title, story)


def statement_pdf(books, contact_id, start, end, path):
    st = books.customer_statement(contact_id, start, end)
    c = st["contact"]
    title = "Statement"
    story = _top(books, title)
    story.append(_address_and_boxes("CUSTOMER" if c["kind"] == "customer" else "SUPPLIER", c["name"], c["address"],
                                    "", [("FROM", _d(start), False), ("BALANCE DUE", f"MK{_m(st['closing'])}", True),
                                         ("TO", _d(end), False)]))
    data = [[Paragraph(h, TH if i < 3 else THR) for i, h in enumerate(["DATE", "REFERENCE", "TYPE", "AMOUNT", "BALANCE"])],
            [Paragraph("", S), Paragraph("", S), Paragraph("Opening balance", S), Paragraph("", SR),
             Paragraph(_m(st["opening"]), SR)]]
    data += [[Paragraph(_d(r["date"]), S), Paragraph(_x(r["ref"]), S), Paragraph(_x(r["type"]), S),
              Paragraph(_m(r["amount"]), SR), Paragraph(_m(r["balance"]), SR)] for r in st["rows"]]
    data.append([Paragraph("", S), Paragraph("", S), Paragraph("<b>Balance due</b>", S), Paragraph("", SR),
                 Paragraph(f"<b>{_m(st['closing'])}</b>", SR)])
    t = Table(data, colWidths=[24 * mm, 34 * mm, CW - 24 * mm - 34 * mm - 64 * mm, 32 * mm, 32 * mm], repeatRows=1)
    t.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.6, RULE), ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
                           ("LINEABOVE", (0, -1), (-1, -1), 0.8, INK), ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [Spacer(1, 10 * mm), t]
    if c["kind"] == "customer":
        story += _banks(books)
    return _build(books, path, f"Statement {c['name']}", story)

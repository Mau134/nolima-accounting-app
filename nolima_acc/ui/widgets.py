"""Reusable widgets: tables, forms, document line editor, charts, logo."""
import tkinter as tk
from datetime import date
from tkinter import messagebox, ttk

from .. import config as C
from .theme import f, money


def draw_logo(canvas, x, y, s=1.0):
    """Nolima shield with networked N (same mark as Nolima Store)."""
    pts = [x, y + 8 * s, x + 19 * s, y, x + 38 * s, y + 8 * s, x + 38 * s, y + 30 * s,
           x + 19 * s, y + 54 * s, x, y + 30 * s]
    canvas.create_polygon(pts, fill=C.EMERALD, outline="", smooth=False)
    n = [(x + 11 * s, y + 40 * s), (x + 11 * s, y + 14 * s), (x + 27 * s, y + 40 * s), (x + 27 * s, y + 14 * s)]
    for a, b in zip(n, n[1:]):
        canvas.create_line(*a, *b, fill="white", width=max(2, int(2.6 * s)))
    for px, py in n:
        r = 3 * s
        canvas.create_oval(px - r, py - r, px + r, py + r, fill="white", outline="")


def error(parent, msg, title="Nolima Accounting"):
    messagebox.showerror(title, str(msg), parent=parent)


def info(parent, msg, title="Nolima Accounting"):
    messagebox.showinfo(title, str(msg), parent=parent)


def confirm(parent, msg, title="Please confirm"):
    return messagebox.askyesno(title, msg, parent=parent)


def download_pdf(parent, books, kind, doc_id):
    """Ask where to save, write the PDF, then offer to open it. kind: invoice | quote | receipt | payment."""
    from tkinter import filedialog
    from .. import pdfdocs, printing
    name, write = printing.document_info(books, kind, doc_id)
    path = filedialog.asksaveasfilename(parent=parent, title="Save as PDF", defaultextension=".pdf",
                                        initialdir=str(pdfdocs.downloads_dir()), initialfile=name,
                                        filetypes=[("PDF document", "*.pdf")])
    if not path:
        return None
    try:
        out = write(path)
    except PermissionError:
        error(parent, "The file could not be saved. If it is open in a PDF viewer, close it and try again.")
        return None
    if confirm(parent, f"Saved:\n{out}\n\nOpen it now?", "PDF saved"):
        printing.open_file(out)
    return out


def valid_date(text):
    try:
        date.fromisoformat(text.strip())
        return True
    except ValueError:
        return False


def num(text, default=0.0):
    try:
        return float(str(text).replace(",", "").strip() or default)
    except ValueError:
        raise ValueError(f"'{text}' is not a valid number.")


class WrapFrame(tk.Frame):
    """A row of buttons/controls that wraps onto more lines when the window is too narrow.
    Children are created and packed as usual (side='left' or side='right'); the frame takes them over
    and lays them out itself, so nothing is ever pushed off the edge of the screen."""

    def __init__(self, parent, bg=None, align="left", gap=6, padx=0, pady=0, **kw):
        bg = bg or C.BG
        super().__init__(parent, bg=bg, **kw)
        self._items = []
        self.align, self.gap = align, gap
        self._padx = padx if isinstance(padx, tuple) else (padx, padx)
        self._pady = pady if isinstance(pady, tuple) else (pady, pady)
        self._job = None
        self._last = None
        self.bind("<Configure>", lambda e: self._schedule())
        self.after_idle(self._schedule)

    def _collect(self):
        for c in self.winfo_children():
            if c.winfo_manager() == "pack":
                info = c.pack_info()
                if str(info.get("in")) != str(self):
                    continue
                c.pack_forget()
                self._items.append((c, info.get("side", "left")))
        self._items = [(c, sd) for c, sd in self._items if c.winfo_exists()]

    def _schedule(self):
        if self._job:
            return
        self._job = self.after_idle(self._reflow)

    def _reflow(self):
        self._job = None
        if not self.winfo_exists():
            return
        self._collect()
        width = self.winfo_width()
        if width <= 1:
            width = max(1, self.master.winfo_width())
        avail = width - self._padx[0] - self._padx[1]
        lefts = [c for c, sd in self._items if sd != "right"]
        rights = [c for c, sd in reversed(self._items) if sd == "right"]
        order = lefts + rights
        sizes = [(c.winfo_reqwidth(), c.winfo_reqheight()) for c in order]
        total = sum(w for w, _ in sizes) + self.gap * max(0, len(order) - 1)
        rows, row, used = [], [], 0
        for c, (w, h) in zip(order, sizes):
            if row and used + self.gap + w > avail:
                rows.append(row)
                row, used = [], 0
            row.append((c, w, h))
            used += (self.gap if used else 0) + w
        if row:
            rows.append(row)
        y = self._pady[0]
        one_line = total <= avail
        for r in rows:
            rh = max(h for _, _, h in r)
            if one_line and lefts and rights:           # lefts on the left, rights on the right
                x = self._padx[0]
                for c, w, h in r:
                    if c in rights:
                        break
                    c.place(x=x, y=y + (rh - h) // 2)
                    x += w + self.gap
                x = width - self._padx[1]
                for c, w, h in reversed(r):
                    if c not in rights:
                        break
                    x -= w
                    c.place(x=x, y=y + (rh - h) // 2)
                    x -= self.gap
            else:
                line_w = sum(w for _, w, _ in r) + self.gap * (len(r) - 1)
                x = self._padx[0] if (self.align == "left" or not one_line and self.align != "right") else \
                    max(self._padx[0], width - self._padx[1] - line_w)
                if self.align == "right" and one_line and not lefts:
                    x = max(self._padx[0], width - self._padx[1] - line_w)
                for c, w, h in r:
                    c.place(x=x, y=y + (rh - h) // 2)
                    x += w + self.gap
            y += rh + 4
        height = max(1, y - 4 + self._pady[1]) if rows else 1
        if self._last != height:
            self._last = height
            self.configure(height=height)
        # a line wider than the frame's current width asks for enough width to show one control
        self.configure(width=max(sizes, default=(1, 1))[0] + self._padx[0] + self._padx[1] if sizes else 1)


class Card(ttk.Frame):
    """White rounded panel with a soft shadow."""

    def __init__(self, parent, title=None, **kw):
        super().__init__(parent, style="Panel.TFrame", padding=22, **kw)
        if title:
            ttk.Label(self, text=title, style="H2.TLabel").pack(anchor="w", pady=(0, 10))


def tint(colour, k=0.88):
    """Mix a colour with white (k = share of white)."""
    c = colour.lstrip("#")
    r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02X%02X%02X" % tuple(int(v + (255 - v) * k) for v in (r, g, b))


class ColorTabs(ttk.Frame):
    """Tab control whose tabs are rounded pills, each in its own colour."""

    def __init__(self, parent, colours=None):
        super().__init__(parent)
        from . import art
        self.art = art
        self.colours = colours or art.TAB_COLOURS
        self.bar = WrapFrame(self, bg=C.BG, gap=8)
        self.bar.pack(fill="x", pady=(0, 14))
        self.tabs = []
        self.index = None

    def add(self, child, text):
        i = len(self.tabs)
        col = self.colours[i % len(self.colours)]
        lbl = tk.Label(self.bar, bd=0, bg=C.BG, cursor="hand2", compound="center", font=f(10, "bold"),
                       highlightthickness=0)
        lbl.pack(side="left")
        lbl.bind("<Button-1>", lambda e, k=i: self.select(k))
        lbl.bind("<Enter>", lambda e, k=i: self._paint(k, hover=True))
        lbl.bind("<Leave>", lambda e, k=i: self._paint(k))
        self.tabs.append({"child": child, "text": text, "col": col, "lbl": lbl, "img": {}})
        self._paint(i)
        if self.index is None:
            self.select(0)

    def _img(self, t, state):
        if state not in t["img"]:
            import tkinter.font as tkfont
            w = tkfont.Font(font=f(10, "bold")).measure(t["text"]) + 40
            if state == "sel":
                t["img"][state] = self.art.pill(w, 36, t["col"])
            elif state == "hover":
                t["img"][state] = self.art.pill(w, 36, tint(t["col"], 0.78))
            else:
                t["img"][state] = self.art.pill(w, 36, tint(t["col"], 0.90))
        return t["img"][state]

    def _paint(self, i, hover=False):
        t = self.tabs[i]
        state = "sel" if i == self.index else ("hover" if hover else "idle")
        fg = "white" if state == "sel" else self._dark(t["col"])
        t["lbl"].configure(image=self._img(t, state), text=t["text"], fg=fg)

    @staticmethod
    def _dark(col):
        c = col.lstrip("#")
        return "#%02X%02X%02X" % tuple(int(int(c[i:i + 2], 16) * 0.62) for i in (0, 2, 4))

    def select(self, i):
        if self.index is not None:
            self.tabs[self.index]["child"].pack_forget()
        prev, self.index = self.index, i
        self.tabs[i]["child"].pack(fill="both", expand=True)
        for k in range(len(self.tabs)):
            self._paint(k)
        self.event_generate("<<TabChanged>>")


class Table(ttk.Frame):
    """Treeview with scrollbars. columns: [(key, heading, width, anchor)]"""

    def __init__(self, parent, columns, height=15, on_double=None, money_cols=(), **kw):
        super().__init__(parent, **kw)
        self.columns = columns
        self.money_cols = set(money_cols)
        self.tree = ttk.Treeview(self, columns=[c[0] for c in columns], show="headings", height=height,
                                 selectmode="browse")
        for key, head, width, anchor in columns:
            self.tree.heading(key, text=head, command=lambda k=key: self._sort(k))
            self.tree.column(key, width=width, anchor=anchor, stretch=anchor == "w")
        vs = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.tree.tag_configure("odd", background="#F7FAFC")
        self.tree.tag_configure("bold", font=f(10, "bold"))
        self.tree.tag_configure("red", foreground=C.DANGER)
        self.tree.tag_configure("muted", foreground=C.MUTED)
        if on_double:
            self.tree.bind("<Double-1>", lambda e: on_double(self.selected()))
        self._asc = {}

    def set_rows(self, rows, ids=None, tags=None):
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(rows):
            vals = [money(v) if self.columns[j][0] in self.money_cols and isinstance(v, (int, float)) else
                    ("" if v is None else v) for j, v in enumerate(r)]
            t = list(tags[i]) if tags and tags[i] else []
            if i % 2:
                t.append("odd")
            iid = str(ids[i]) if ids else None
            self.tree.insert("", "end", iid=iid, values=vals, tags=t)

    def selected(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def rows(self):
        return [self.tree.item(i, "values") for i in self.tree.get_children()]

    def _sort(self, key):
        items = [(self.tree.set(i, key), i) for i in self.tree.get_children("")]
        asc = not self._asc.get(key, False)
        self._asc[key] = asc

        def k(v):
            s = v[0].replace(",", "").replace("(", "-").replace(")", "")
            try:
                return (0, float(s))
            except ValueError:
                return (1, v[0].lower())
        items.sort(key=k, reverse=not asc)
        for idx, (_, i) in enumerate(items):
            self.tree.move(i, "", idx)


class Dialog(tk.Toplevel):
    def __init__(self, parent, title, width=None):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=C.CARD)
        self.transient(parent.winfo_toplevel())
        self.resizable(True, True)
        self.result = None
        # buttons first (bottom) so they stay visible; the body scrolls when the screen is too small
        self.buttons = WrapFrame(self, bg=C.CARD, align="right", padx=20, pady=(0, 16))
        self.buttons.pack(side="bottom", fill="x")
        self._canvas = tk.Canvas(self, bg=C.CARD, highlightthickness=0, bd=0)
        self._vs = ttk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self._hs = ttk.Scrollbar(self, orient="horizontal", command=self._canvas.xview)
        self._canvas.configure(yscrollcommand=self._vs.set, xscrollcommand=self._hs.set)
        self._canvas.pack(side="top", fill="both", expand=True)
        self.body = ttk.Frame(self._canvas, style="Card.TFrame", padding=20)
        self._win = self._canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: self._sync())
        self._canvas.bind("<Configure>", lambda e: self._sync())
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Button-4>", lambda e: self._canvas.yview_scroll(-3, "units"))
        self.bind("<Button-5>", lambda e: self._canvas.yview_scroll(3, "units"))
        self.bind("<Escape>", lambda e: self.destroy())
        self._width = width

    def _wheel(self, e):
        if self._vs.winfo_ismapped() and not isinstance(e.widget, (ttk.Treeview, tk.Text, tk.Listbox)):
            self._canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _sync(self):
        """Stretch the body to the window, and show scroll bars only when the body does not fit."""
        cw, ch = self._canvas.winfo_width(), self._canvas.winfo_height()
        rw, rh = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        self._canvas.itemconfigure(self._win, width=max(cw, rw), height=max(ch, rh))
        self._canvas.configure(scrollregion=(0, 0, max(cw, rw), max(ch, rh)))
        need_v, need_h = rh > ch + 1, rw > cw + 1
        if need_v and not self._vs.winfo_ismapped():
            self._vs.place(relx=1.0, rely=0, relheight=1.0, anchor="ne", in_=self._canvas)
        elif not need_v and self._vs.winfo_ismapped():
            self._vs.place_forget()
        if need_h and not self._hs.winfo_ismapped():
            self._hs.place(relx=0, rely=1.0, relwidth=1.0, anchor="sw", in_=self._canvas)
        elif not need_h and self._hs.winfo_ismapped():
            self._hs.place_forget()

    def show(self):
        self.update_idletasks()
        p = self.master.winfo_toplevel()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = max(self.body.winfo_reqwidth(), self._width or 0, self.buttons.winfo_reqwidth())
        h = self.body.winfo_reqheight() + self.buttons.winfo_reqheight()
        w, h = min(w, sw - 40), min(h, sh - 90)   # never larger than the screen
        x = p.winfo_rootx() + max(0, (p.winfo_width() - w) // 2)
        y = p.winfo_rooty() + max(0, (p.winfo_height() - h) // 3)
        x, y = max(0, min(x, sw - w - 10)), max(0, min(y, sh - h - 60))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.result


class FormDialog(Dialog):
    """fields: [(key, label, kind, options, default)]
    kinds: entry, password, number, date, combo (options=[(value,label)]), check, text, readonly"""

    def __init__(self, parent, title, fields, on_submit=None, width=460, ok_text="Save"):
        super().__init__(parent, title, width)
        self.vars, self.widgets, self.fields = {}, {}, fields
        self.on_submit = on_submit
        per_col = (len(fields) + 1) // 2 if len(fields) > 10 else len(fields)  # long forms: two columns
        for n, fld in enumerate(fields):
            r, block = n % per_col, n // per_col
            key, label, kind = fld[0], fld[1], fld[2]
            options = fld[3] if len(fld) > 3 else None
            default = fld[4] if len(fld) > 4 else None
            ttk.Label(self.body, text=label, style="CardMuted.TLabel", wraplength=230).grid(
                row=r, column=2 * block, sticky="nw", pady=5, padx=(24 if block else 0, 12))
            if kind == "check":
                v = tk.BooleanVar(value=bool(default))
                w = ttk.Checkbutton(self.body, variable=v, style="Card.TCheckbutton")
            elif kind == "combo":
                v = tk.StringVar()
                labels = [o[1] for o in options]
                w = ttk.Combobox(self.body, textvariable=v, values=labels, state="readonly", width=34)
                if default is not None:
                    for o in options:
                        if o[0] == default:
                            v.set(o[1])
                elif labels:
                    v.set(labels[0])
            elif kind == "text":
                v = None
                w = tk.Text(self.body, height=3, width=36, font=f(10), relief="solid", bd=1,
                            highlightthickness=0)
                if default:
                    w.insert("1.0", default)
            else:
                v = tk.StringVar(value="" if default is None else str(default))
                w = ttk.Entry(self.body, textvariable=v, width=36, show="\u2022" if kind == "password" else "")
                if kind == "readonly":
                    w.state(["readonly"])
                if kind == "date" and not default:
                    v.set(date.today().isoformat())
            w.grid(row=r, column=2 * block + 1, sticky="ew", pady=5)
            self.vars[key], self.widgets[key] = v, w
        self.body.columnconfigure(1, weight=1)
        if per_col < len(fields):
            self.body.columnconfigure(3, weight=1)
        ttk.Button(self.buttons, text=ok_text, style="Primary.TButton", command=self._ok).pack(side="right")
        ttk.Button(self.buttons, text="Cancel", command=self.destroy).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._ok() if not isinstance(e.widget, tk.Text) else None)
        first = self.widgets[fields[0][0]] if fields else None
        if first is not None:
            self.after(50, first.focus_set)

    def values(self):
        out = {}
        for fld in self.fields:
            key, kind = fld[0], fld[2]
            v, w = self.vars[key], self.widgets[key]
            if kind == "check":
                out[key] = v.get()
            elif kind == "combo":
                lab = v.get()
                out[key] = next((o[0] for o in fld[3] if o[1] == lab), None)
            elif kind == "text":
                out[key] = w.get("1.0", "end").strip()
            elif kind == "number":
                out[key] = num(v.get())
            elif kind == "date":
                if not valid_date(v.get()):
                    raise ValueError(f"{fld[1]}: use the date format YYYY-MM-DD.")
                out[key] = v.get().strip()
            else:
                out[key] = v.get().strip()
        return out

    def _ok(self):
        try:
            vals = self.values()
            if self.on_submit:
                res = self.on_submit(vals)
                self.result = res if res is not None else vals
            else:
                self.result = vals
        except Exception as exc:  # show validation errors, keep dialog open
            error(self, exc)
            return
        self.destroy()


class LinesEditor(ttk.Frame):
    """Grid of document lines with an entry row. mode 'sale' | 'bill' | 'expense' | 'journal'."""

    def __init__(self, parent, books, mode="sale"):
        super().__init__(parent, style="Card.TFrame")
        self.books, self.mode = books, mode
        self.lines = []
        vat = books.vat_rate
        self.vat_opts = [f"{vat:g}%", "0%"]
        # purchases carry no VAT unless the company claims input VAT
        self.no_vat = mode in ("bill", "expense") and not books.claims_input_vat
        if self.no_vat:
            self.vat_opts = ["0%"]
        items = books.items()
        if mode == "sale":
            accts = books.accounts(types=["income"])
        elif mode in ("bill", "expense"):
            # expense accounts first; other accounts after, clearly marked, so nobody picks
            # "Cash on Hand" or "Inventory" by mistake for an ordinary expense
            accts = list(books.accounts(types=["expense"])) + \
                [a for a in books.accounts(types=["asset", "liability"])
                 if a["subtype"] not in ("bank", "cash", "receivable", "payable")]
        else:
            accts = books.accounts()
        self.item_opts = [(None, "")] + [(i["id"], f"{i['name']}") for i in items] if mode in ("sale", "bill") else []
        self.items_by_id = {i["id"]: i for i in items}
        self.acct_types = {a["id"]: a["type"] for a in accts}
        suffix = {"asset": "   (asset, not an expense)", "liability": "   (payment of a liability)"}
        self.acct_opts = [(a["id"], f"{a['code']}  {a['name']}" +
                           (suffix.get(a["type"], "") if mode in ("bill", "expense") else "")) for a in accts]
        self.show_depts = books.has_module("departments") and bool(books.departments())
        self.dept_opts = [(None, "")] + [(d["id"], d["name"]) for d in books.departments()]

        self.vat_cb = None
        row = WrapFrame(self, bg=C.CARD, gap=4)
        row.pack(fill="x", pady=(0, 6))
        self.v = {k: tk.StringVar() for k in ("item", "desc", "acct", "qty", "price", "vat", "dept", "dr", "cr",
                                              "disc", "ldate")}
        col = 0

        def add(label, widget, width=None):
            nonlocal col
            sub = ttk.Frame(row, style="Card.TFrame")
            ttk.Label(sub, text=label, style="CardMuted.TLabel").pack(anchor="w")
            widget.pack(in_=sub, anchor="w", fill="x")
            widget.lift(sub)
            sub.pack(side="left")
            col += 1

        if self.item_opts:
            cb = ttk.Combobox(row, textvariable=self.v["item"], values=[o[1] for o in self.item_opts],
                              state="readonly", width=12)
            cb.bind("<<ComboboxSelected>>", self._item_chosen)
            add("Item", cb)
        if mode == "sale":
            add("Date", ttk.Entry(row, textvariable=self.v["ldate"], width=9))
        add("Description", ttk.Entry(row, textvariable=self.v["desc"], width=13))
        add("Account", ttk.Combobox(row, textvariable=self.v["acct"], values=[o[1] for o in self.acct_opts],
                                    state="readonly", width=14 if mode == "sale" else 19))
        if mode == "journal":
            add("Debit", ttk.Entry(row, textvariable=self.v["dr"], width=12))
            add("Credit", ttk.Entry(row, textvariable=self.v["cr"], width=12))
        elif mode == "expense":
            add("Amount paid" if self.no_vat else "Amount (incl. VAT)",
                ttk.Entry(row, textvariable=self.v["price"], width=14))
            if not self.no_vat:
                add("VAT", ttk.Combobox(row, textvariable=self.v["vat"], values=self.vat_opts, width=7,
                                        state="readonly"))
        else:
            add("Qty", ttk.Entry(row, textvariable=self.v["qty"], width=6))
            add("Unit price", ttk.Entry(row, textvariable=self.v["price"], width=9))
            add("Disc %", ttk.Entry(row, textvariable=self.v["disc"], width=5))
            if not self.no_vat:
                self.vat_cb = ttk.Combobox(row, textvariable=self.v["vat"], values=self.vat_opts, width=7,
                                           state="readonly")
                add("VAT", self.vat_cb)
        if self.show_depts:
            add("Department", ttk.Combobox(row, textvariable=self.v["dept"], values=[o[1] for o in self.dept_opts],
                                           state="readonly", width=11))
        addb = ttk.Button(row, text="Add line", style="Primary.TButton", command=self.add_line)
        add(" ", addb)
        self.v["qty"].set("1")
        self.v["vat"].set(self.vat_opts[0])

        if mode == "journal":
            cols = [("acct", "Account", 240, "w"), ("desc", "Description", 200, "w"), ("dr", "Debit", 110, "e"),
                    ("cr", "Credit", 110, "e")]
        elif mode == "expense":
            cols = [("acct", "Account", 240, "w"), ("desc", "Description", 200, "w"), ("amt", "Amount", 110, "e")] + \
                   ([] if self.no_vat else [("vat", "VAT", 60, "center")])
        else:
            cols = ([("ldate", "Date", 90, "w")] if mode == "sale" else []) + \
                   [("desc", "Description", 220, "w"), ("acct", "Account", 200, "w"), ("qty", "Qty", 60, "e"),
                    ("price", "Unit price", 100, "e"), ("disc", "Disc", 60, "e"), ("vat", "VAT", 60, "center"),
                    ("amt", "Amount", 110, "e")]
            if self.no_vat:
                cols = [c for c in cols if c[0] != "vat"]
        if self.show_depts:
            cols.append(("dept", "Department", 110, "w"))
        self.table = Table(self, cols, height=5)
        self.table.pack(fill="both", expand=True)
        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", pady=(6, 0))
        ttk.Button(bar, text="Remove selected line", command=self.remove_line).pack(side="left")
        ttk.Button(bar, text="Edit selected line", command=self.edit_line).pack(side="left", padx=6)
        self.table.tree.bind("<Double-1>", lambda e: self.edit_line())
        self.total_lbl = ttk.Label(bar, text="", style="Card.TLabel", font=f(11, "bold"))
        self.total_lbl.pack(side="right")
        self.on_change = None

    def _lookup(self, opts, label):
        return next((o[0] for o in opts if o[1] == label), None)

    def _label(self, opts, value):
        return next((o[1] for o in opts if o[0] == value), "")

    def _item_chosen(self, _e=None):
        iid = self._lookup(self.item_opts, self.v["item"].get())
        it = self.items_by_id.get(iid)
        if not it:
            return
        self.v["desc"].set(it["name"])
        self.v["price"].set(f"{(it['sale_price'] if self.mode == 'sale' else it['cost_price']):g}")
        acc = it["income_account_id"] if self.mode == "sale" else it["expense_account_id"]
        if acc and self.mode == "sale":
            self.v["acct"].set(self._label(self.acct_opts, acc))
        self.v["vat"].set(self.vat_opts[0] if it["vatable"] else "0%")

    def add_line(self):
        try:
            item_id = self._lookup(self.item_opts, self.v["item"].get()) if self.item_opts else None
            acct = self._lookup(self.acct_opts, self.v["acct"].get())
            dept = self._lookup(self.dept_opts, self.v["dept"].get()) if self.show_depts else None
            rate = float(self.v["vat"].get().rstrip("%") or 0)
            line = {"item_id": item_id, "account_id": acct, "department_id": dept,
                    "description": self.v["desc"].get().strip()}
            if self.mode == "journal":
                dr, cr = num(self.v["dr"].get()), num(self.v["cr"].get())
                if not acct or (dr and cr) or not (dr or cr):
                    raise ValueError("Choose an account and enter either a debit or a credit.")
                line.update(debit=dr, credit=cr)
            elif self.mode == "expense":
                amt = num(self.v["price"].get())
                if not acct or amt <= 0:
                    raise ValueError("Choose an account and enter an amount.")
                line.update(amount=amt, vat_rate=rate)
            else:
                if not acct and not item_id:
                    raise ValueError("Choose an item or an account.")
                qty, price = num(self.v["qty"].get(), 1), num(self.v["price"].get())
                disc = num(self.v["disc"].get().rstrip("%"), 0)
                if qty <= 0:
                    raise ValueError("Quantity must be greater than zero.")
                if not 0 <= disc <= 100:
                    raise ValueError("Discount must be between 0 and 100 percent.")
                line.update(qty=qty, unit_price=price, vat_rate=rate, discount_pct=disc,
                            line_date=self.v["ldate"].get().strip())
        except ValueError as exc:
            error(self, exc)
            return
        self.lines.append(line)
        for k in ("item", "desc", "price", "dr", "cr", "disc"):
            self.v[k].set("")
        self.v["qty"].set("1")
        self.refresh()

    def edit_line(self):
        """Move the selected line back into the entry row to change it; 'Add line' puts it back."""
        sel = self.table.selected()
        if sel is None:
            error(self, "Select a line first.")
            return
        l = self.lines.pop(int(sel))
        for k in self.v:
            self.v[k].set("")
        if self.item_opts:
            self.v["item"].set(self._label(self.item_opts, l.get("item_id")))
        self.v["acct"].set(self._label(self.acct_opts, l.get("account_id")))
        if self.show_depts:
            self.v["dept"].set(self._label(self.dept_opts, l.get("department_id")))
        self.v["desc"].set(l.get("description") or "")
        rate = f"{float(l.get('vat_rate') or 0):g}%"
        if rate not in self.vat_opts and not self.no_vat:
            # keep the line's own VAT rate (e.g. an older document from before a VAT change)
            self.vat_opts.append(rate)
            if self.vat_cb is not None:
                self.vat_cb.configure(values=self.vat_opts)
        self.v["vat"].set(rate if rate in self.vat_opts else self.vat_opts[0])
        if self.mode == "journal":
            self.v["dr"].set(f"{l['debit']:g}" if l.get("debit") else "")
            self.v["cr"].set(f"{l['credit']:g}" if l.get("credit") else "")
        elif self.mode == "expense":
            self.v["price"].set(f"{l['amount']:g}")
        else:
            self.v["qty"].set(f"{l['qty']:g}")
            self.v["price"].set(f"{l['unit_price']:g}")
            self.v["disc"].set(f"{l['discount_pct']:g}" if l.get("discount_pct") else "")
            self.v["ldate"].set(l.get("line_date") or "")
        self.refresh()

    def remove_line(self):
        sel = self.table.selected()
        if sel is not None:
            del self.lines[int(sel)]
            self.refresh()

    def refresh(self):
        rows = []
        for l in self.lines:
            acct = self._label(self.acct_opts, l.get("account_id")) or "(item default)"
            dept = self._label(self.dept_opts, l.get("department_id"))
            if self.mode == "journal":
                r = [acct, l["description"], money(l["debit"], True), money(l["credit"], True)]
            elif self.mode == "expense":
                r = [acct, l["description"], money(l["amount"])] + ([] if self.no_vat else [f"{l['vat_rate']:g}%"])
            else:
                d = l.get("discount_pct") or 0
                r = ([l.get("line_date", "")] if self.mode == "sale" else []) + \
                    [l["description"], acct, f"{l['qty']:g}", money(l["unit_price"]), f"{d:g}%" if d else "",
                     f"{l['vat_rate']:g}%", money(l["qty"] * l["unit_price"] * (1 - d / 100))]
                if self.no_vat:
                    r.pop(-2)
            if self.show_depts:
                r.append(dept)
            rows.append(r)
        self.table.set_rows(rows, ids=list(range(len(rows))))
        if self.mode == "journal":
            dr = sum(l["debit"] for l in self.lines)
            cr = sum(l["credit"] for l in self.lines)
            self.total_lbl.configure(text=f"Debits {money(dr)}   Credits {money(cr)}   Difference {money(dr - cr)}",
                                     foreground=C.EMERALD if abs(dr - cr) < 0.005 else C.DANGER)
        elif self.mode == "expense":
            self.total_lbl.configure(text=f"Total  MWK {money(sum(l['amount'] for l in self.lines))}")
        if self.on_change:
            self.on_change()


class BarChart(tk.Canvas):
    def __init__(self, parent, height=200, **kw):
        super().__init__(parent, height=height, bg=C.CARD, highlightthickness=0, **kw)
        self.data = []
        self.bind("<Configure>", lambda e: self.draw())

    def set_data(self, data):
        """data: [(label, income, expense)]"""
        self.data = data
        self.draw()

    def draw(self):
        self.delete("all")
        if not self.data:
            return
        w, h = self.winfo_width() or 500, self.winfo_height() or 200
        pad_l, pad_b, pad_t = 60, 26, 24
        mx = max([max(i, e) for _, i, e in self.data] + [1])
        n = len(self.data)
        gw = (w - pad_l - 10) / n
        bw = min(22, gw / 3)
        for k in range(5):
            y = pad_t + (h - pad_t - pad_b) * k / 4
            self.create_line(pad_l, y, w - 10, y, fill="#EEF2F6")
            v = mx * (1 - k / 4)
            lab = f"{v / 1e6:.1f}M" if mx >= 1e6 else f"{v / 1e3:.0f}K"
            self.create_text(pad_l - 8, y, text=lab, anchor="e", fill=C.MUTED, font=f(8))
        for i, (label, inc, exp) in enumerate(self.data):
            cx = pad_l + gw * i + gw / 2
            for j, (val, col) in enumerate(((inc, C.EMERALD), (exp, C.NAVY_3))):
                x0 = cx - bw - 2 + j * (bw + 4)
                y1 = h - pad_b
                y0 = y1 - (h - pad_t - pad_b) * (val / mx)
                self.create_rectangle(x0, y0, x0 + bw, y1, fill=col, outline="")
            self.create_text(cx, h - pad_b + 12, text=label, fill=C.MUTED, font=f(9))
        self.create_rectangle(pad_l, 6, pad_l + 10, 16, fill=C.EMERALD, outline="")
        self.create_text(pad_l + 14, 11, text="Income", anchor="w", fill=C.TEXT, font=f(8))
        self.create_rectangle(pad_l + 70, 6, pad_l + 80, 16, fill=C.NAVY_3, outline="")
        self.create_text(pad_l + 84, 11, text="Expenses", anchor="w", fill=C.TEXT, font=f(8))

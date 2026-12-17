"""Business logic for Nolima Accounting.

Every financial document posts a balanced double entry through post_entry().
The UI only talks to this module, so a network server can wrap it later
(the same pattern as Nolima Store's RPC layer).
"""
from __future__ import annotations

import csv
import hashlib
import os
import secrets
import shutil
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from . import coa_templates, db

ROLES = ["Administrator", "Accountant", "Cashier", "Viewer"]
# what each role may do
PERMS = {
    "Administrator": {"post", "journal", "setup", "users", "void", "reports", "backup"},
    "Accountant": {"post", "journal", "setup", "void", "reports", "backup"},
    "Cashier": {"post", "reports"},
    "Viewer": {"reports"},
}
EPS = 0.005


class AccError(Exception):
    """A user-facing validation error."""


class InUse(AccError):
    """A record cannot be deleted because transactions use it; it can be hidden instead."""


def r2(x) -> float:
    return round(float(x or 0) + 0.0, 2)


def today() -> str:
    return date.today().isoformat()


def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()


class Books:
    def __init__(self, path, license_status=None):
        self.path = Path(path)
        self.conn = db.connect(self.path)
        self.user = None            # sqlite Row of logged-in user
        self._license = license_status  # callable -> LicenseStatus (or None in tests)
        if self.is_setup():
            self._upgrade_company()

    # accounts and settings added in version 1.1; created in older company files on first open
    NEW_ACCOUNTS = [("1160", "Withholding Tax Receivable (certificates)", "asset", "wht_receivable"),
                    ("2120", "Tourism Levy Payable", "liability", "tourism_levy"),
                    ("2130", "Withholding Tax Payable (annual)", "liability", "wht_payable")]
    BANK_FIELDS = ["name", "branch", "account_name", "account_no"]
    DEFAULT_SETTINGS = {"tourism_levy_rate": "1", "quote_prefix": "QUO-", "profit_method": "expense",
                        "claim_input_vat": "0", "wht_rate": "3",
                        "inv_start": "1", "quote_start": "1", "logo_png": "", "bank_name": "", "bank_branch": "",
                        "bank_account_name": "", "bank_account_no": "", "mobile_money": "",
                        **{f"bank{n}_{f}": "" for n in (2, 3) for f in ["name", "branch", "account_name",
                                                                         "account_no"]},
                        "payment_terms": "Payment is due by the date shown on this invoice."}

    def _upgrade_company(self):
        changed = False
        for code, name, t, sub in self.NEW_ACCOUNTS:
            if self.one("SELECT 1 FROM accounts WHERE subtype=?", (sub,)):
                continue
            c = int(code)
            while self.one("SELECT 1 FROM accounts WHERE code=?", (str(c),)):
                c += 1
            self.conn.execute("INSERT INTO accounts(code,name,type,subtype,system) VALUES(?,?,?,?,1)",
                              (str(c), name, t, sub))
            changed = True
        for k, v in self.DEFAULT_SETTINGS.items():
            if self.setting(k) is None:
                if k == "tourism_levy_rate":
                    v = "1" if (self.setting("industry", "") or "").startswith("Hospitality") else "0"
                self.conn.execute("INSERT INTO settings(key,value) VALUES(?,?)", (k, v))
                changed = True
        for it in self.q("SELECT id, kind FROM items WHERE code IS NULL OR TRIM(code)='' ORDER BY id"):
            self.conn.execute("UPDATE items SET code=? WHERE id=?", (self.next_item_code(it["kind"]), it["id"]))
            changed = True
        if changed:
            self.conn.commit()

    # ------------------------------------------------------------ basics
    def q(self, sql, args=()):
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        return self.conn.execute(sql, args).fetchone()

    def val(self, sql, args=(), default=None):
        row = self.conn.execute(sql, args).fetchone()
        return default if row is None or row[0] is None else row[0]

    def setting(self, key, default=None):
        return self.val("SELECT value FROM settings WHERE key=?", (key,), default)

    def set_setting(self, key, value):
        self.conn.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        self.conn.commit()

    @property
    def username(self):
        return self.user["username"] if self.user else "system"

    def audit(self, action, entity="", entity_id=None, details=""):
        self.conn.execute("INSERT INTO audit_log(username,action,entity,entity_id,details) VALUES(?,?,?,?,?)",
                          (self.username, action, entity, entity_id, details))

    def can(self, perm) -> bool:
        return bool(self.user) and perm in PERMS.get(self.user["role"], set())

    def require(self, perm):
        if self.user is not None and not self.can(perm):
            raise AccError(f"Your role ({self.user['role']}) is not allowed to do this.")

    def license(self):
        return self._license() if self._license else None

    def guard_write(self, perm="post"):
        st = self.license()
        if st is not None and not st.writable:
            raise AccError("Nolima Accounting is in read-only mode.\n\n" + st.message)
        self.require(perm)

    def has_module(self, module) -> bool:
        st = self.license()
        return True if st is None else st.has(module)

    def need_module(self, module):
        if not self.has_module(module):
            raise AccError("This feature is not included in your licence package. "
                           "Contact Nolima Tech Consultants to upgrade.")

    # ------------------------------------------------------------ setup
    def is_setup(self) -> bool:
        return self.setting("company_name") is not None

    def setup_company(self, name, industry, admin_user, admin_pw, admin_name="", address="", phone="",
                      email="", tpin="", vat_rate=17.5, fy_start_month=1, currency="MWK"):
        if self.is_setup():
            raise AccError("Company already set up.")
        if not name.strip():
            raise AccError("Company name is required.")
        for k, v in dict(company_name=name.strip(), industry=industry, address=address, phone=phone, email=email,
                         tpin=tpin, vat_rate=vat_rate, fy_start_month=fy_start_month, currency=currency,
                         lock_date="", inv_prefix="INV-", bill_prefix="BILL-", rcpt_prefix="RCT-",
                         pay_prefix="PAY-").items():
            self.set_setting(k, v)
        for k, v in self.DEFAULT_SETTINGS.items():
            self.set_setting(k, v)
        # the tourism levy applies to tourism businesses only; everyone else starts at 0%
        self.set_setting("tourism_levy_rate", "1" if industry.startswith("Hospitality") else "0")
        for code, nm, t, st in coa_templates.template(industry):
            self.conn.execute("INSERT INTO accounts(code,name,type,subtype,system) VALUES(?,?,?,?,?)",
                              (code, nm, t, st, 1 if st not in ("other", "fixed_asset") else 0))
        for dept in coa_templates.DEPARTMENTS.get(industry, []):
            self.conn.execute("INSERT INTO departments(name) VALUES(?)", (dept,))
        self.conn.commit()
        self.create_user(admin_user, admin_pw, "Administrator", admin_name, _bootstrap=True)
        self.audit("setup", "company", None, f"Company '{name}' created ({industry})")
        self.conn.commit()

    def company(self) -> dict:
        keys = ["company_name", "industry", "address", "phone", "email", "tpin", "vat_rate",
                "fy_start_month", "currency", "lock_date", "tourism_levy_rate", "bank_name", "bank_branch",
                "bank_account_name", "bank_account_no", "mobile_money", "payment_terms"]
        return {k: self.setting(k, "") for k in keys}

    def banks(self) -> list:
        """Up to three banks for documents; bank 1 uses the original setting names."""
        out = []
        for n in (1, 2, 3):
            pre = "bank_" if n == 1 else f"bank{n}_"
            b = {f: self.setting(pre + f, "") or "" for f in self.BANK_FIELDS}
            out.append(b)
        return out

    def save_banks(self, banks, mobile_money):
        self.require("setup")
        for n, b in enumerate(banks[:3], 1):
            pre = "bank_" if n == 1 else f"bank{n}_"
            for f in self.BANK_FIELDS:
                self.set_setting(pre + f, (b.get(f) or "").strip())
        self.set_setting("mobile_money", mobile_money.strip())
        self.audit("update", "company", None, "bank details")
        self.conn.commit()

    @property
    def claims_input_vat(self) -> bool:
        """Off by default: purchases carry no VAT; the full amount paid is the cost and nothing is
        claimed back from MRA. Switch on (Settings > Company) for businesses that claim input VAT."""
        return (self.setting("claim_input_vat", "0") or "0") == "1"

    @property
    def expense_on_purchase(self) -> bool:
        """'expense': stock bought is an expense straight away (profit = income - expenses).
        'cogs': stock bought goes to Inventory and becomes cost of sales when sold."""
        return (self.setting("profit_method", "expense") or "expense") == "expense"

    def set_profit_method(self, method, move_stock=False, d=None):
        self.require("setup")
        if method not in ("expense", "cogs"):
            raise AccError("Unknown profit method.")
        self.set_setting("profit_method", method)
        moved = 0.0
        if method == "expense" and move_stock:
            moved = self.move_inventory_to_expense(d)
        self.audit("update", "company", None, f"profit method {method}")
        self.conn.commit()
        return moved

    def move_inventory_to_expense(self, d=None):
        """Move the stock value still held in Inventory into Cost of Goods Sold (one journal)."""
        self.guard_write("journal")
        inv = self.account_by_subtype("inventory")["id"]
        bal = self.balance(inv)
        if abs(bal) < EPS:
            return 0.0
        cogs = self.account_by_subtype("cogs")["id"]
        lines = ([{"account_id": cogs, "debit": bal}, {"account_id": inv, "credit": bal}] if bal > 0 else
                 [{"account_id": inv, "debit": -bal}, {"account_id": cogs, "credit": -bal}])
        self.post_entry(d or today(), "Stock value moved to expenses (profit calculated from expenses)", lines,
                        "manual", commit=False)
        self.conn.commit()
        return bal

    @property
    def levy_rate(self) -> float:
        try:
            return float(self.setting("tourism_levy_rate", 1) or 0)
        except ValueError:
            return 0.0

    @property
    def wht_rate(self) -> float:
        """Default withholding tax rate (%) offered on customer invoices."""
        try:
            return float(self.setting("wht_rate", 3) or 0)
        except ValueError:
            return 0.0

    def update_company(self, **kw):
        self.require("setup")
        for k, v in kw.items():
            self.set_setting(k, v)
        self.audit("update", "company", None, ", ".join(kw))
        self.conn.commit()

    @property
    def vat_rate(self) -> float:
        return float(self.setting("vat_rate", 16.5) or 0)

    # ------------------------------------------------------------ users
    def create_user(self, username, password, role, full_name="", _bootstrap=False):
        if not _bootstrap:
            self.require("users")
        if role not in ROLES:
            raise AccError("Unknown role.")
        if len(password) < 6:
            raise AccError("Password must be at least 6 characters.")
        if not username.strip():
            raise AccError("Username is required.")
        st = self.license()
        if st is not None and st.max_users:
            active = self.val("SELECT COUNT(*) FROM users WHERE active=1", default=0)
            if active >= st.max_users:
                raise AccError(f"Your licence allows {st.max_users} active user(s). "
                               "Deactivate a user or upgrade your package.")
        salt = secrets.token_hex(16)
        try:
            cur = self.conn.execute("INSERT INTO users(username,full_name,role,pw_hash,salt) VALUES(?,?,?,?,?)",
                                    (username.strip(), full_name, role, _hash(password, salt), salt))
        except sqlite3.IntegrityError:
            raise AccError("That username already exists.")
        self.audit("create", "user", cur.lastrowid, f"{username} ({role})")
        self.conn.commit()
        return cur.lastrowid

    def update_user(self, uid, role=None, full_name=None, active=None, password=None):
        self.require("users")
        u = self.one("SELECT * FROM users WHERE id=?", (uid,))
        if not u:
            raise AccError("User not found.")
        if active is not None and not active and u["role"] == "Administrator":
            admins = self.val("SELECT COUNT(*) FROM users WHERE role='Administrator' AND active=1")
            if admins <= 1:
                raise AccError("At least one active Administrator is required.")
        if active and not u["active"]:
            st = self.license()
            if st is not None and st.max_users:
                if self.val("SELECT COUNT(*) FROM users WHERE active=1") >= st.max_users:
                    raise AccError(f"Your licence allows {st.max_users} active user(s).")
        if role:
            self.conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
        if full_name is not None:
            self.conn.execute("UPDATE users SET full_name=? WHERE id=?", (full_name, uid))
        if active is not None:
            self.conn.execute("UPDATE users SET active=? WHERE id=?", (1 if active else 0, uid))
        if password:
            if len(password) < 6:
                raise AccError("Password must be at least 6 characters.")
            salt = secrets.token_hex(16)
            self.conn.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (_hash(password, salt), salt, uid))
        self.audit("update", "user", uid, u["username"])
        self.conn.commit()

    def change_own_password(self, old, new):
        if not self.user or _hash(old, self.user["salt"]) != self.user["pw_hash"]:
            raise AccError("Current password is incorrect.")
        if len(new) < 6:
            raise AccError("Password must be at least 6 characters.")
        salt = secrets.token_hex(16)
        self.conn.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (_hash(new, salt), salt, self.user["id"]))
        self.conn.commit()
        self.user = self.one("SELECT * FROM users WHERE id=?", (self.user["id"],))

    def login(self, username, password):
        u = self.one("SELECT * FROM users WHERE username=? AND active=1", (username.strip(),))
        if not u or _hash(password, u["salt"]) != u["pw_hash"]:
            raise AccError("Incorrect username or password.")
        self.user = u
        from .config import DEFAULT_ADMIN_PASSWORD
        self.using_default_password = password == DEFAULT_ADMIN_PASSWORD
        self.audit("login", "user", u["id"])
        self.conn.commit()
        return u

    def users(self):
        return self.q("SELECT id, username, full_name, role, active, created_at FROM users ORDER BY username")

    # ------------------------------------------------------------ accounts
    def accounts(self, types=None, subtypes=None, active_only=True):
        sql, args = "SELECT * FROM accounts WHERE 1=1", []
        if active_only:
            sql += " AND active=1"
        if types:
            sql += f" AND type IN ({','.join('?' * len(types))})"
            args += list(types)
        if subtypes:
            sql += f" AND subtype IN ({','.join('?' * len(subtypes))})"
            args += list(subtypes)
        return self.q(sql + " ORDER BY code", args)

    def account_by_subtype(self, subtype):
        row = self.one("SELECT * FROM accounts WHERE subtype=? AND active=1 ORDER BY code LIMIT 1", (subtype,))
        if not row:
            raise AccError(f"No '{subtype}' account found in the chart of accounts.")
        return row

    def save_account(self, code, name, type_, subtype="other", description="", account_id=None):
        self.guard_write("setup")
        if not code.strip() or not name.strip():
            raise AccError("Account code and name are required.")
        try:
            if account_id:
                acc = self.one("SELECT * FROM accounts WHERE id=?", (account_id,))
                if acc["system"] and (acc["type"] != type_ or acc["subtype"] != subtype):
                    raise AccError("The type of a system account cannot be changed.")
                self.conn.execute("UPDATE accounts SET code=?, name=?, type=?, subtype=?, description=? WHERE id=?",
                                  (code.strip(), name.strip(), type_, subtype, description, account_id))
                self.audit("update", "account", account_id, f"{code} {name}")
            else:
                cur = self.conn.execute(
                    "INSERT INTO accounts(code,name,type,subtype,description) VALUES(?,?,?,?,?)",
                    (code.strip(), name.strip(), type_, subtype, description))
                account_id = cur.lastrowid
                self.audit("create", "account", account_id, f"{code} {name}")
        except sqlite3.IntegrityError:
            raise AccError("An account with that code already exists.")
        self.conn.commit()
        return account_id

    def set_account_active(self, account_id, active):
        self.guard_write("setup")
        acc = self.one("SELECT * FROM accounts WHERE id=?", (account_id,))
        if acc["system"] and not active:
            raise AccError("System accounts cannot be deactivated.")
        if not active and abs(self.balance(account_id)) > EPS:
            raise AccError("Only accounts with a zero balance can be deactivated.")
        self.conn.execute("UPDATE accounts SET active=? WHERE id=?", (1 if active else 0, account_id))
        self.conn.commit()

    def balance(self, account_id, as_of=None, start=None, department_id=None) -> float:
        """Natural-sign balance: debit-positive for assets/expenses, credit-positive otherwise."""
        sql = ("SELECT COALESCE(SUM(l.debit - l.credit),0) FROM journal_lines l "
               "JOIN journal_entries e ON e.id=l.entry_id WHERE l.account_id=?")
        args = [account_id]
        if as_of:
            sql += " AND e.date<=?"
            args.append(as_of)
        if start:
            sql += " AND e.date>=?"
            args.append(start)
        if department_id:
            sql += " AND l.department_id=?"
            args.append(department_id)
        raw = self.val(sql, args, 0.0)
        t = self.val("SELECT type FROM accounts WHERE id=?", (account_id,))
        return r2(raw if t in ("asset", "expense") else -raw)

    def balances(self, as_of=None) -> dict:
        """Natural-sign balance of every account in one query (fast lists)."""
        sql = ("SELECT a.id, a.type, COALESCE(SUM(l.debit - l.credit),0) AS raw FROM accounts a "
               "LEFT JOIN journal_lines l ON l.account_id=a.id ")
        args = []
        if as_of:
            sql += "AND l.entry_id IN (SELECT id FROM journal_entries WHERE date<=?) "
            args.append(as_of)
        out = {}
        for r in self.q(sql + "GROUP BY a.id", args):
            out[r["id"]] = r2(r["raw"] if r["type"] in ("asset", "expense") else -r["raw"])
        return out

    def contact_balances(self, kind) -> dict:
        k = "sale" if kind == "customer" else "bill"
        return {r[0]: r2(r[1]) for r in self.q(
            "SELECT contact_id, SUM(total-amount_paid) FROM invoices WHERE kind=? AND status IN ('open','partial') "
            "GROUP BY contact_id", (k,))}

    # ------------------------------------------------------------ departments
    def departments(self, active_only=True):
        return self.q("SELECT * FROM departments" + (" WHERE active=1" if active_only else "") + " ORDER BY name")

    def save_department(self, name, dept_id=None, active=True):
        self.guard_write("setup")
        self.need_module("departments")
        try:
            if dept_id:
                self.conn.execute("UPDATE departments SET name=?, active=? WHERE id=?", (name, 1 if active else 0, dept_id))
            else:
                self.conn.execute("INSERT INTO departments(name) VALUES(?)", (name,))
        except sqlite3.IntegrityError:
            raise AccError("That department already exists.")
        self.conn.commit()

    # ------------------------------------------------------------ journal engine
    def check_period(self, d: str):
        lock = self.setting("lock_date", "")
        if lock and d <= lock:
            raise AccError(f"The period up to {lock} is closed. Choose a later date.")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise AccError("Dates must be in the format YYYY-MM-DD.")

    def post_entry(self, d, memo, lines, source_type, source_id=None, ref="", commit=True):
        """lines: list of dicts {account_id, debit, credit, department_id?, description?}"""
        self.check_period(d)
        lines = [l for l in lines if r2(l.get("debit")) or r2(l.get("credit"))]
        if len(lines) < 2:
            raise AccError("A journal needs at least two lines.")
        dr = r2(sum(r2(l.get("debit")) for l in lines))
        cr = r2(sum(r2(l.get("credit")) for l in lines))
        if abs(dr - cr) > EPS:
            raise AccError(f"Debits ({dr:,.2f}) and credits ({cr:,.2f}) do not balance.")
        for l in lines:
            if r2(l.get("debit")) < 0 or r2(l.get("credit")) < 0:
                raise AccError("Journal amounts cannot be negative.")
        cur = self.conn.execute(
            "INSERT INTO journal_entries(date,ref,memo,source_type,source_id,created_by) VALUES(?,?,?,?,?,?)",
            (d, ref, memo, source_type, source_id, self.username))
        eid = cur.lastrowid
        for l in lines:
            self.conn.execute(
                "INSERT INTO journal_lines(entry_id,account_id,department_id,debit,credit,description) "
                "VALUES(?,?,?,?,?,?)",
                (eid, l["account_id"], l.get("department_id"), r2(l.get("debit")), r2(l.get("credit")),
                 l.get("description", "")))
        if commit:
            self.conn.commit()
        return eid

    def manual_journal(self, d, memo, lines, ref=""):
        self.guard_write("journal")
        eid = self.post_entry(d, memo, lines, "manual", ref=ref, commit=False)
        self.audit("post", "journal", eid, memo)
        self.conn.commit()
        return eid

    def reverse_entry(self, entry_id, d=None, memo=None, commit=True):
        e = self.one("SELECT * FROM journal_entries WHERE id=?", (entry_id,))
        lines = self.q("SELECT * FROM journal_lines WHERE entry_id=?", (entry_id,))
        d = d or today()
        rev = [{"account_id": l["account_id"], "department_id": l["department_id"],
                "debit": l["credit"], "credit": l["debit"], "description": "Reversal"} for l in lines]
        eid = self.post_entry(d, memo or f"Reversal of #{entry_id}: {e['memo']}", rev, "reversal",
                              source_id=entry_id, commit=False)
        self.conn.execute("UPDATE journal_entries SET reversal_of=? WHERE id=?", (entry_id, eid))
        if commit:
            self.conn.commit()
        return eid

    def reverse_manual_journal(self, entry_id):
        self.guard_write("void")
        e = self.one("SELECT * FROM journal_entries WHERE id=?", (entry_id,))
        if not e or e["source_type"] != "manual":
            raise AccError("Only manual journals can be reversed here. Void the source document instead.")
        if self.one("SELECT 1 FROM journal_entries WHERE reversal_of=?", (entry_id,)):
            raise AccError("This journal has already been reversed.")
        eid = self.reverse_entry(entry_id, commit=False)
        self.audit("reverse", "journal", entry_id)
        self.conn.commit()
        return eid

    def journals(self, start=None, end=None, source_type=None, limit=500):
        sql = ("SELECT e.*, (SELECT SUM(debit) FROM journal_lines WHERE entry_id=e.id) AS amount "
               "FROM journal_entries e WHERE 1=1")
        args = []
        if start:
            sql += " AND date>=?"; args.append(start)
        if end:
            sql += " AND date<=?"; args.append(end)
        if source_type:
            sql += " AND source_type=?"; args.append(source_type)
        return self.q(sql + " ORDER BY date DESC, id DESC LIMIT ?", args + [limit])

    def entry_lines(self, entry_id):
        return self.q("SELECT l.*, a.code, a.name AS account, d.name AS department FROM journal_lines l "
                      "JOIN accounts a ON a.id=l.account_id LEFT JOIN departments d ON d.id=l.department_id "
                      "WHERE entry_id=? ORDER BY l.id", (entry_id,))

    # ------------------------------------------------------------ contacts
    def contacts(self, kind, active_only=True, search=""):
        sql, args = "SELECT * FROM contacts WHERE kind=?", [kind]
        if active_only:
            sql += " AND active=1"
        if search:
            sql += " AND (name LIKE ? OR phone LIKE ? OR email LIKE ?)"
            args += [f"%{search}%"] * 3
        return self.q(sql + " ORDER BY name", args)

    def save_contact(self, kind, name, phone="", email="", address="", tpin="", contact_id=None, active=True):
        self.guard_write("post")
        if kind == "supplier":
            self.need_module("purchases")
        if not name.strip():
            raise AccError("Name is required.")
        if contact_id:
            self.conn.execute("UPDATE contacts SET name=?,phone=?,email=?,address=?,tpin=?,active=? WHERE id=?",
                              (name.strip(), phone, email, address, tpin, 1 if active else 0, contact_id))
            self.audit("update", kind, contact_id, name)
        else:
            contact_id = self.conn.execute(
                "INSERT INTO contacts(kind,name,phone,email,address,tpin) VALUES(?,?,?,?,?,?)",
                (kind, name.strip(), phone, email, address, tpin)).lastrowid
            self.audit("create", kind, contact_id, name)
        self.conn.commit()
        return contact_id

    def _require_delete(self):
        self.guard_write("void")

    def delete_contact(self, contact_id):
        """Delete a customer or supplier that has never been used. Used ones can only be hidden."""
        self._require_delete()
        c = self.one("SELECT * FROM contacts WHERE id=?", (contact_id,))
        if not c:
            raise AccError("Not found.")
        used = (self.val("SELECT COUNT(*) FROM invoices WHERE contact_id=?", (contact_id,), 0)
                + self.val("SELECT COUNT(*) FROM payments WHERE contact_id=?", (contact_id,), 0)
                + self.val("SELECT COUNT(*) FROM quotes WHERE contact_id=?", (contact_id,), 0))
        if used:
            raise InUse(f"{c['name']} has {used} document(s) recorded, so it cannot be deleted. "
                        "It can be hidden instead: it disappears from lists but its history is kept.")
        self.conn.execute("DELETE FROM contacts WHERE id=?", (contact_id,))
        self.audit("delete", c["kind"], contact_id, c["name"])
        self.conn.commit()

    def delete_item(self, item_id):
        self._require_delete()
        it = self.one("SELECT * FROM items WHERE id=?", (item_id,))
        if not it:
            raise AccError("Not found.")
        used = (self.val("SELECT COUNT(*) FROM invoice_lines WHERE item_id=?", (item_id,), 0)
                + self.val("SELECT COUNT(*) FROM quote_lines WHERE item_id=?", (item_id,), 0)
                + self.val("SELECT COUNT(*) FROM stock_moves WHERE item_id=?", (item_id,), 0))
        if used or abs(it["qty_on_hand"] or 0) > EPS:
            raise InUse(f"{it['name']} has been used in {used} transaction(s) or still has stock, so it cannot be "
                        "deleted. It can be hidden instead: it disappears from lists but its history is kept.")
        self.conn.execute("DELETE FROM items WHERE id=?", (item_id,))
        self.audit("delete", "item", item_id, it["name"])
        self.conn.commit()

    def delete_quote(self, qid):
        self._require_delete()
        q = self.quote(qid)  # any quotation can be deleted; an invoice made from it is kept
        self.conn.execute("DELETE FROM quote_lines WHERE quote_id=?", (qid,))
        self.conn.execute("DELETE FROM quotes WHERE id=?", (qid,))
        self.audit("delete", "quote", qid, q["number"])
        self.conn.commit()

    # ---------------------------------------------------------------- permanent deletion of transactions
    def _delete_entries(self, entry_ids):
        """Remove journal entries (and any reversals of them) completely."""
        ids = [e for e in entry_ids if e]
        seen = set()
        while ids:
            eid = ids.pop()
            if eid in seen:
                continue
            seen.add(eid)
            e = self.one("SELECT * FROM journal_entries WHERE id=?", (eid,))
            if not e:
                continue
            self.check_period(e["date"])
            if self.one("SELECT 1 FROM journal_lines WHERE entry_id=? AND rec_id IS NOT NULL", (eid,)):
                raise AccError(f"Entry {e['ref'] or eid} is part of a bank reconciliation and cannot be deleted.")
            ids += [r["id"] for r in self.q("SELECT id FROM journal_entries WHERE source_type='reversal' AND "
                                              "(source_id=? OR reversal_of=?)", (eid, eid))]
        for eid in seen:
            self.conn.execute("DELETE FROM journal_lines WHERE entry_id=?", (eid,))
            self.conn.execute("DELETE FROM journal_entries WHERE id=?", (eid,))

    def delete_invoice(self, inv_id):
        """Delete an invoice or bill completely (lines, accounting entries, stock movements).
        Receipts or payments applied to it must be deleted first."""
        self._require_delete()
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        if not inv:
            raise AccError("Not found.")
        live = self.q("SELECT p.number FROM allocations a JOIN payments p ON p.id=a.payment_id "
                      "WHERE a.invoice_id=? AND p.status<>'void'", (inv_id,))
        if live:
            raise AccError(f"{inv['number']} has payments applied ({', '.join(r['number'] for r in live)}). "
                           "Delete those receipts/payments first, then delete the document.")
        entries = [inv["entry_id"]] + [r["id"] for r in self.q(
            "SELECT id FROM journal_entries WHERE source_type='wht' AND source_id=?", (inv_id,))]
        self._delete_entries(entries)
        for m in self.q("SELECT * FROM stock_moves WHERE source_id=? AND source_type IN ('sale','bill','void')",
                        (inv_id,)):
            self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand-? WHERE id=?", (m["qty"], m["item_id"]))
            self.conn.execute("DELETE FROM stock_moves WHERE id=?", (m["id"],))
        self.conn.execute("DELETE FROM allocations WHERE invoice_id=?", (inv_id,))
        self.conn.execute("DELETE FROM invoice_lines WHERE invoice_id=?", (inv_id,))
        self.conn.execute("UPDATE quotes SET status='accepted', invoice_id=NULL WHERE invoice_id=?", (inv_id,))
        self.conn.execute("DELETE FROM invoices WHERE id=?", (inv_id,))
        self.audit("delete", inv["kind"], inv_id, f"{inv['number']} {inv['total']:,.2f} {inv['date']}")
        self.conn.commit()

    def delete_payment(self, payment_id):
        """Delete a receipt or supplier payment; the invoices it paid become unpaid again."""
        self._require_delete()
        p = self.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        if not p:
            raise AccError("Not found.")
        self._delete_entries([p["entry_id"]])
        if p["status"] != "void":
            for a in self.q("SELECT * FROM allocations WHERE payment_id=?", (payment_id,)):
                self.conn.execute("UPDATE invoices SET amount_paid=amount_paid-? WHERE id=?",
                                  (a["amount"], a["invoice_id"]))
                self._refresh_status(a["invoice_id"])
        self.conn.execute("DELETE FROM allocations WHERE payment_id=?", (payment_id,))
        self.conn.execute("DELETE FROM payments WHERE id=?", (payment_id,))
        self.audit("delete", p["kind"], payment_id, f"{p['number']} {p['amount']:,.2f} {p['date']}")
        self.conn.commit()

    DELETABLE_ENTRIES = ("manual", "expense", "other_receipt", "transfer", "opening", "stock_adjust")

    def delete_journal_entry(self, entry_id):
        """Delete an expense, money received, transfer, opening balance, stock adjustment or manual journal."""
        self._require_delete()
        e = self.one("SELECT * FROM journal_entries WHERE id=?", (entry_id,))
        if not e:
            raise AccError("Not found.")
        if e["source_type"] not in self.DELETABLE_ENTRIES:
            where = {"invoice": "Sales", "bill": "Purchases", "receipt": "Sales > Receipts",
                     "payment": "Purchases > Payments", "wht": "the invoice"}.get(e["source_type"])
            raise AccError(f"This entry belongs to a document; delete it from {where}." if where else
                           "This kind of entry cannot be deleted.")
        if e["source_type"] == "stock_adjust":
            for m in self.q("SELECT * FROM stock_moves WHERE source_type='adjust' AND source_id=?", (entry_id,)):
                self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand-? WHERE id=?", (m["qty"], m["item_id"]))
                self.conn.execute("DELETE FROM stock_moves WHERE id=?", (m["id"],))
        self._delete_entries([entry_id])
        self.audit("delete", "journal", entry_id, f"{e['source_type']} {e['date']} {e['memo']}")
        self.conn.commit()

    def delete_department(self, dept_id):
        self._require_delete()
        if self.one("SELECT 1 FROM journal_lines WHERE department_id=?", (dept_id,)) or \
                self.one("SELECT 1 FROM invoice_lines WHERE department_id=?", (dept_id,)):
            raise InUse("This department has transactions. It can be hidden (made inactive) instead.")
        self.conn.execute("DELETE FROM departments WHERE id=?", (dept_id,))
        self.conn.commit()

    def delete_account(self, account_id):
        self._require_delete()
        a = self.one("SELECT * FROM accounts WHERE id=?", (account_id,))
        if a["system"]:
            raise AccError("This account is used by the program itself and cannot be deleted.")
        if self.one("SELECT 1 FROM journal_lines WHERE account_id=?", (account_id,)) or \
                self.one("SELECT 1 FROM items WHERE income_account_id=? OR expense_account_id=?",
                         (account_id, account_id)):
            raise InUse(f"{a['name']} has transactions or is used by items. It can be hidden (deactivated) instead.")
        self.conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        self.audit("delete", "account", account_id, f"{a['code']} {a['name']}")
        self.conn.commit()

    def delete_user(self, uid):
        self.require("users")
        u = self.one("SELECT * FROM users WHERE id=?", (uid,))
        if self.user and u["id"] == self.user["id"]:
            raise AccError("You cannot delete yourself.")
        if u["role"] == "Administrator" and self.val(
                "SELECT COUNT(*) FROM users WHERE role='Administrator' AND active=1 AND id<>?", (uid,), 0) < 1:
            raise AccError("At least one active Administrator is required.")
        self.conn.execute("DELETE FROM users WHERE id=?", (uid,))
        self.audit("delete", "user", uid, u["username"])
        self.conn.commit()

    def set_active(self, table, rid, active):
        self.guard_write("post")
        if table not in ("contacts", "items"):
            raise AccError("Not allowed.")
        self.conn.execute(f"UPDATE {table} SET active=? WHERE id=?", (1 if active else 0, rid))
        self.audit("hide" if not active else "restore", table, rid)
        self.conn.commit()

    def contact_balance(self, contact_id):
        kind = self.val("SELECT kind FROM contacts WHERE id=?", (contact_id,))
        k = "sale" if kind == "customer" else "bill"
        return r2(self.val("SELECT SUM(total-amount_paid) FROM invoices WHERE contact_id=? AND kind=? "
                           "AND status IN ('open','partial')", (contact_id, k), 0))

    # ------------------------------------------------------------ items / inventory
    def items(self, active_only=True, search=""):
        sql, args = "SELECT * FROM items WHERE 1=1", []
        if active_only:
            sql += " AND active=1"
        if search:
            sql += " AND (name LIKE ? OR code LIKE ?)"
            args += [f"%{search}%"] * 2
        return self.q(sql + " ORDER BY name", args)

    def next_item_code(self, kind):
        """Automatic item codes: STK-0001 for stock items, SRV-0001 for services."""
        prefix = "STK-" if kind == "stock" else "SRV-"
        n = 0
        for (code,) in self.conn.execute("SELECT code FROM items WHERE code LIKE ?", (prefix + "%",)):
            tail = code[len(prefix):]
            if tail.isdigit():
                n = max(n, int(tail))
        return f"{prefix}{n + 1:04d}"

    def save_item(self, name, kind="service", code="", unit="each", sale_price=0, cost_price=0,
                  income_account_id=None, expense_account_id=None, vatable=True, reorder_level=0,
                  item_id=None, active=True):
        self.guard_write("setup")
        if kind == "stock":
            self.need_module("inventory")
        if not name.strip():
            raise AccError("Item name is required.")
        if item_id:  # codes never change once given
            code = self.val("SELECT code FROM items WHERE id=?", (item_id,)) or self.next_item_code(kind)
        else:
            code = self.next_item_code(kind)
        try:
            if item_id:
                self.conn.execute(
                    "UPDATE items SET name=?,kind=?,code=?,unit=?,sale_price=?,cost_price=?,income_account_id=?,"
                    "expense_account_id=?,vatable=?,reorder_level=?,active=? WHERE id=?",
                    (name, kind, code, unit, r2(sale_price), r2(cost_price), income_account_id, expense_account_id,
                     1 if vatable else 0, reorder_level, 1 if active else 0, item_id))
            else:
                item_id = self.conn.execute(
                    "INSERT INTO items(name,kind,code,unit,sale_price,cost_price,income_account_id,"
                    "expense_account_id,vatable,reorder_level) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (name, kind, code, unit, r2(sale_price), r2(cost_price), income_account_id, expense_account_id,
                     1 if vatable else 0, reorder_level)).lastrowid
        except sqlite3.IntegrityError:
            raise AccError("An item with that code already exists.")
        self.audit("save", "item", item_id, name)
        self.conn.commit()
        return item_id

    def adjust_stock(self, item_id, qty_change, d=None, memo="Stock adjustment", unit_cost=None):
        """Positive = found / opening stock, negative = loss / write-off."""
        self.guard_write("journal")
        self.need_module("inventory")
        d = d or today()
        it = self.one("SELECT * FROM items WHERE id=?", (item_id,))
        if not it or it["kind"] != "stock":
            raise AccError("Choose a stock item.")
        qty_change = float(qty_change)
        cost = r2(unit_cost if unit_cost is not None else it["cost_price"])
        value = r2(abs(qty_change) * cost)
        inv = self.account_by_subtype("inventory")["id"]
        other = self.account_by_subtype("opening")["id"] if qty_change > 0 else \
            self.one("SELECT id FROM accounts WHERE subtype='cogs'")["id"]
        if qty_change < 0 and it["qty_on_hand"] + qty_change < -EPS:
            raise AccError("Not enough stock on hand for this adjustment.")
        lines = ([{"account_id": inv, "debit": value}, {"account_id": other, "credit": value}] if qty_change > 0
                 else [{"account_id": other, "debit": value}, {"account_id": inv, "credit": value}])
        eid = self.post_entry(d, f"{memo}: {it['name']}", lines, "stock_adjust", item_id, commit=False) \
            if value and not self.expense_on_purchase else None
        if qty_change > 0:
            self._receive_stock(it, qty_change, cost)
        else:
            self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand+? WHERE id=?", (qty_change, item_id))
        self.conn.execute("INSERT INTO stock_moves(item_id,date,qty,unit_cost,source_type,source_id,memo) "
                          "VALUES(?,?,?,?,?,?,?)", (item_id, d, qty_change, cost, "adjust", eid, memo))
        self.audit("adjust", "item", item_id, f"{qty_change:+g}")
        self.conn.commit()

    def _receive_stock(self, it, qty, cost):
        old_q, old_c = float(it["qty_on_hand"] or 0), float(it["cost_price"] or 0)
        new_q = old_q + qty
        avg = r2(((max(old_q, 0) * old_c) + qty * cost) / new_q) if new_q > 0 else cost
        self.conn.execute("UPDATE items SET qty_on_hand=?, cost_price=? WHERE id=?", (new_q, avg, it["id"]))

    # ------------------------------------------------------------ numbering
    def _fmt_number(self, prefix, n):
        return f"{prefix}{n:05d}" if prefix else str(n)

    def next_number(self, kind):
        """Next document number. With no prefix numbers are plain (1878, 1879...).
        Invoices and quotations can start from a chosen number (Settings > Company > Numbering)."""
        prefix = {"sale": self.setting("inv_prefix", "INV-"), "bill": self.setting("bill_prefix", "BILL-"),
                  "receipt": self.setting("rcpt_prefix", "RCT-"), "payment": self.setting("pay_prefix", "PAY-"),
                  "quote": self.setting("quote_prefix", "QUO-")}[kind] or ""
        if kind == "quote":
            table, where, args = "quotes", "1=1", []
        else:
            table, where, args = ("invoices" if kind in ("sale", "bill") else "payments"), "kind=?", [kind]
        n = self.val(f"SELECT COUNT(*) FROM {table} WHERE {where}", args, 0) + 1
        start_key = {"sale": "inv_start", "quote": "quote_start"}.get(kind)
        if start_key:
            try:
                n = max(n, int(self.setting(start_key, 1) or 1))
            except ValueError:
                pass
            # continue after the highest plain number already used with this prefix
            for (num,) in self.conn.execute(f"SELECT number FROM {table} WHERE {where} AND number LIKE ?",
                                            args + [prefix + "%"]):
                tail = num[len(prefix):]
                if tail.isdigit():
                    n = max(n, int(tail) + 1)
        while self.one(f"SELECT 1 FROM {table} WHERE {where} AND number=?", args + [self._fmt_number(prefix, n)]):
            n += 1
        return self._fmt_number(prefix, n)

    # ------------------------------------------------------------ invoices & bills
    def _calc_lines(self, lines, prices_inc_vat=False, levy_rate=0.0):
        """Price a document. Each line: quantity x price less its discount = line amount.
        VAT and tourism levy are then calculated once on the subtotal (per VAT rate) and added on top,
        so the printed VAT is exactly VAT% of the subtotal and the levy exactly levy% of the subtotal.
        (prices_inc_vat is kept for old callers and ignored: prices are always before VAT and levy.)"""
        out = []
        for l in lines:
            qty = float(l.get("qty") or 0)
            price = float(l.get("unit_price") or 0)
            rate = float(l.get("vat_rate") or 0)
            disc = float(l.get("discount_pct") or 0)
            if qty <= 0:
                raise AccError("Quantities must be greater than zero.")
            if not 0 <= disc <= 100:
                raise AccError("Discounts must be between 0% and 100%.")
            if not l.get("account_id") and not l.get("item_id"):
                raise AccError("Each line needs an item or an account.")
            gross = r2(qty * price)
            net = r2(gross * (1 - disc / 100))
            out.append(dict(l, qty=qty, unit_price=price, vat_rate=rate, discount_pct=disc, net=net,
                            vat=0.0, levy=0.0, discount_amt=r2(gross - net)))
        if not out:
            raise AccError("Add at least one line.")
        # VAT on the subtotal of each VAT rate, spread over the lines so reports by line still add up
        for rate in {l["vat_rate"] for l in out if l["vat_rate"]}:
            group = [l for l in out if l["vat_rate"] == rate]
            self._spread(group, r2(sum(l["net"] for l in group) * rate / 100), "vat")
        if levy_rate:
            self._spread(out, r2(r2(sum(l["net"] for l in out)) * levy_rate / 100), "levy")
        return out

    @staticmethod
    def _spread(lines, total, key):
        """Share a document-level amount across lines in proportion to their amounts (rounding on the largest)."""
        base = sum(l["net"] for l in lines)
        if not base:
            return
        for l in lines:
            l[key] = r2(total * l["net"] / base)
        diff = r2(total - sum(l[key] for l in lines))
        if diff:
            big = max(lines, key=lambda x: abs(x["net"]))
            big[key] = r2(big[key] + diff)

    @staticmethod
    def totals(lines):
        sub = r2(sum(l["net"] for l in lines))
        disc = r2(sum(l["discount_amt"] for l in lines))
        vat = r2(sum(l["vat"] for l in lines))
        levy = r2(sum(l["levy"] for l in lines))
        return {"subtotal": sub, "discount": disc, "vat": vat, "levy": levy, "total": r2(sub + vat + levy)}

    def _prepare_invoice(self, kind, contact_id, d, lines, prices_inc_vat=False, apply_levy=True):
        """Validate and price an invoice or bill. Returns (priced lines, totals)."""
        if kind == "bill":
            self.need_module("purchases")
        if not contact_id:
            raise AccError("Choose a customer." if kind == "sale" else "Choose a supplier.")
        self.check_period(d)
        levy_rate = self.levy_rate if (kind == "sale" and apply_levy) else 0.0
        if kind == "bill" and not self.claims_input_vat:
            lines = [dict(l, vat_rate=0) for l in lines]   # no VAT on purchases
        lines = self._calc_lines(lines, prices_inc_vat, levy_rate)
        if any(l.get("department_id") for l in lines):
            self.need_module("departments")
        return lines, self.totals(lines)

    def _post_invoice(self, inv_id, kind, number, contact_id, d, lines, t):
        """Write the lines, stock movements and accounting entry of an invoice or bill (no commit)."""
        vat, levy, total = t["vat"], t["levy"], t["total"]
        cname = self.val("SELECT name FROM contacts WHERE id=?", (contact_id,))
        je = []
        if kind == "sale":
            ar = self.account_by_subtype("receivable")["id"]
            je.append({"account_id": ar, "debit": total, "description": f"{number} {cname}"})
        else:
            ap = self.account_by_subtype("payable")["id"]
            je.append({"account_id": ap, "credit": total, "description": f"{number} {cname}"})
        for l in lines:
            item = self.one("SELECT * FROM items WHERE id=?", (l["item_id"],)) if l.get("item_id") else None
            if item and item["kind"] == "stock":
                self.need_module("inventory")
            if kind == "sale":
                acc = l.get("account_id") or (item["income_account_id"] if item else None) or \
                    self.one("SELECT id FROM accounts WHERE type='income' AND active=1 ORDER BY code")["id"]
            else:
                if item and item["kind"] == "stock" and not self.expense_on_purchase:
                    acc = self.account_by_subtype("inventory")["id"]
                elif item and item["kind"] == "stock":
                    acc = l.get("account_id") or item["expense_account_id"] or self.account_by_subtype("cogs")["id"]
                else:
                    acc = l.get("account_id") or (item["expense_account_id"] if item else None) or \
                        self.one("SELECT id FROM accounts WHERE code='6900'")["id"]
            unit_cost = 0.0
            if item and item["kind"] == "stock":
                if kind == "sale":
                    if item["qty_on_hand"] + EPS < l["qty"]:
                        raise AccError(f"Only {item['qty_on_hand']:g} {item['unit']} of {item['name']} in stock.")
                    unit_cost = float(item["cost_price"] or 0)
                else:
                    unit_cost = r2(l["net"] / l["qty"])
            self.conn.execute(
                "INSERT INTO invoice_lines(invoice_id,item_id,description,qty,unit_price,vat_rate,account_id,"
                "department_id,net,vat,unit_cost,discount_pct,discount_amt,levy,line_date) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (inv_id, l.get("item_id"), l.get("description") or (item["name"] if item else ""), l["qty"],
                 l["unit_price"], l["vat_rate"], acc, l.get("department_id"), l["net"], l["vat"], unit_cost,
                 l["discount_pct"], l["discount_amt"], l["levy"], l.get("line_date") or ""))
            side = "credit" if kind == "sale" else "debit"
            je.append({"account_id": acc, side: l["net"], "department_id": l.get("department_id"),
                       "description": l.get("description", "")})
            if item and item["kind"] == "stock":
                cost_val = r2(unit_cost * l["qty"])
                if kind == "sale":
                    if cost_val and not self.expense_on_purchase:
                        je.append({"account_id": item["expense_account_id"] or self.account_by_subtype("cogs")["id"],
                                   "debit": cost_val, "department_id": l.get("department_id"),
                                   "description": f"Cost of {item['name']}"})
                        je.append({"account_id": self.account_by_subtype("inventory")["id"], "credit": cost_val})
                    self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand-? WHERE id=?", (l["qty"], item["id"]))
                    self.conn.execute("INSERT INTO stock_moves(item_id,date,qty,unit_cost,source_type,source_id) "
                                      "VALUES(?,?,?,?,?,?)", (item["id"], d, -l["qty"], unit_cost, "sale", inv_id))
                else:
                    self._receive_stock(item, l["qty"], unit_cost)
                    self.conn.execute("INSERT INTO stock_moves(item_id,date,qty,unit_cost,source_type,source_id) "
                                      "VALUES(?,?,?,?,?,?)", (item["id"], d, l["qty"], unit_cost, "bill", inv_id))
        if vat:
            if kind == "sale":
                je.append({"account_id": self.account_by_subtype("vat_output")["id"], "credit": vat,
                           "description": f"VAT {number}"})
            else:
                je.append({"account_id": self.account_by_subtype("vat_input")["id"], "debit": vat,
                           "description": f"VAT {number}"})
        if levy:
            je.append({"account_id": self.account_by_subtype("tourism_levy")["id"], "credit": levy,
                       "description": f"Tourism levy {number}"})
        eid = self.post_entry(d, f"{'Invoice' if kind == 'sale' else 'Bill'} {number} - {cname}", je,
                              "invoice" if kind == "sale" else "bill", inv_id, ref=number, commit=False)
        self.conn.execute("UPDATE invoices SET entry_id=? WHERE id=?", (eid, inv_id))
        return eid

    def wht_amount(self, subtotal, rate):
        """Withholding tax at rate% of the invoice subtotal (after discounts, before VAT and levy)."""
        return r2(r2(subtotal) * float(rate or 0) / 100)

    def _wht_for(self, kind, subtotal, wht, wht_rate):
        rate = float(wht_rate or 0)
        if rate < 0 or rate >= 100:
            raise AccError("The withholding tax rate must be between 0% and 100%.")
        amount = self.wht_amount(subtotal, rate) if rate else r2(wht)
        if amount < 0:
            raise AccError("Withholding tax cannot be negative.")
        if amount and kind != "sale":
            raise AccError("Withholding tax is entered on customer invoices only.")
        return amount, rate

    def create_invoice(self, kind, contact_id, d, lines, due_date=None, memo="", reference="",
                       prices_inc_vat=False, number=None, apply_levy=True, paid_now=None, wht=0.0, wht_rate=0.0):
        """kind 'sale' (customer invoice) or 'bill' (supplier bill).
        lines: {item_id?, account_id?, description, qty, unit_price, vat_rate, department_id?}
        wht_rate: withholding tax % of the subtotal (optional, customer invoices only). It is posted to
        Withholding Tax Receivable and is NOT printed on the invoice. wht: a fixed amount instead of a rate."""
        self.guard_write("post")
        lines, t = self._prepare_invoice(kind, contact_id, d, lines, prices_inc_vat, apply_levy)
        wht, wht_rate = self._wht_for(kind, t["subtotal"], wht, wht_rate)
        number = number or self.next_number(kind)
        subtotal, vat, levy, total = t["subtotal"], t["vat"], t["levy"], t["total"]
        due_date = due_date or (date.fromisoformat(d) + timedelta(days=30)).isoformat()
        try:
            inv_id = self.conn.execute(
                "INSERT INTO invoices(kind,number,contact_id,date,due_date,subtotal,vat,total,memo,reference,created_by,"
                "discount,levy,wht_rate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, number, contact_id, d, due_date, subtotal, vat, total, memo, reference, self.username,
                 t["discount"], levy, wht_rate)).lastrowid
        except sqlite3.IntegrityError:
            raise AccError(f"Number {number} is already used.")
        try:
            self._post_invoice(inv_id, kind, number, contact_id, d, lines, t)
            if wht:
                self._post_wht(inv_id, wht, d)
        except Exception:
            self.conn.rollback()
            raise
        self.audit("create", "invoice" if kind == "sale" else "bill", inv_id, f"{number} {total:,.2f}")
        self.conn.commit()
        if paid_now and r2(paid_now.get("amount")) > 0:
            amt = min(r2(paid_now["amount"]), r2(total - wht))
            self.record_payment("receipt" if kind == "sale" else "payment", contact_id, d, paid_now["account_id"],
                                amt, {inv_id: amt}, paid_now.get("method", ""), paid_now.get("reference", ""),
                                "Part payment" if amt < total else "")
        return inv_id

    def edit_invoice(self, inv_id, contact_id, d, lines, due_date=None, memo="", reference="", apply_levy=True,
                     wht=0.0, wht_rate=0.0):
        """Rework an invoice or bill that has already been saved (and maybe sent): same number, new details.
        Its old accounting entries and stock movements are replaced by new ones, receipts already applied stay
        applied, and the change is kept in the audit trail with a revision number."""
        self.guard_write("post")
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        if not inv:
            raise AccError("Document not found.")
        if inv["status"] == "void":
            raise AccError(f"{inv['number']} is void and cannot be edited.")
        self.check_period(inv["date"])
        word = "receipts" if inv["kind"] == "sale" else "payments"
        allocs = self.q("SELECT a.amount, p.number FROM allocations a JOIN payments p ON p.id=a.payment_id "
                        "WHERE a.invoice_id=? AND p.status<>'void'", (inv_id,))
        cash = r2(sum(a["amount"] for a in allocs))
        if allocs and contact_id != inv["contact_id"]:
            raise AccError(f"{inv['number']} has {word} applied ({', '.join(a['number'] for a in allocs)}), so the "
                           f"{'customer' if inv['kind'] == 'sale' else 'supplier'} cannot be changed. "
                           f"Delete those {word} first.")
        try:
            old = [inv["entry_id"]] + [r["id"] for r in self.q(
                "SELECT id FROM journal_entries WHERE source_type='wht' AND source_id=?", (inv_id,))]
            self._delete_entries(old)
            for m in self.q("SELECT * FROM stock_moves WHERE source_id=? AND source_type IN ('sale','bill')",
                            (inv_id,)):
                self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand-? WHERE id=?", (m["qty"], m["item_id"]))
                self.conn.execute("DELETE FROM stock_moves WHERE id=?", (m["id"],))
            self.conn.execute("DELETE FROM invoice_lines WHERE invoice_id=?", (inv_id,))
            lines, t = self._prepare_invoice(inv["kind"], contact_id, d, lines, False, apply_levy)
            wht, wht_rate = self._wht_for(inv["kind"], t["subtotal"], wht, wht_rate)
            if cash - r2(t["total"] - wht) > EPS:
                raise AccError(f"MWK {cash:,.2f} has already been {'received' if inv['kind'] == 'sale' else 'paid'} "
                               f"on {inv['number']} ({', '.join(a['number'] for a in allocs)}). The new total less "
                               f"withholding tax ({t['total'] - wht:,.2f}) cannot be less than that. "
                               f"Edit or delete the {word[:-1]} first.")
            due_date = due_date or (date.fromisoformat(d) + timedelta(days=30)).isoformat()
            self.conn.execute(
                "UPDATE invoices SET contact_id=?, date=?, due_date=?, subtotal=?, vat=?, total=?, discount=?, levy=?, "
                "memo=?, reference=?, wht=0, wht_rate=?, amount_paid=?, revision=COALESCE(revision,0)+1, "
                "edited_at=? WHERE id=?",
                (contact_id, d, due_date, t["subtotal"], t["vat"], t["total"], t["discount"], t["levy"], memo,
                 reference, wht_rate, cash, datetime.now().isoformat(timespec="seconds"), inv_id))
            self._post_invoice(inv_id, inv["kind"], inv["number"], contact_id, d, lines, t)
            if wht:
                self._post_wht(inv_id, wht, d)
            self._refresh_status(inv_id)
            rev = self.val("SELECT revision FROM invoices WHERE id=?", (inv_id,), 1)
            self.audit("edit", "invoice" if inv["kind"] == "sale" else "bill", inv_id,
                       f"{inv['number']} revision {rev}: total {inv['total']:,.2f} -> {t['total']:,.2f}")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return inv_id

    def _post_wht(self, inv_id, amount, d):
        """Post withholding tax on a customer invoice: Dr Withholding Tax Receivable, Cr Debtors (no commit)."""
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        cname = self.val("SELECT name FROM contacts WHERE id=?", (inv["contact_id"],))
        self.post_entry(d, f"Withholding tax on {inv['number']} - {cname}",
                        [{"account_id": self.account_by_subtype("wht_receivable")["id"], "debit": amount,
                          "description": f"WHT {inv['number']}"},
                         {"account_id": self.account_by_subtype("receivable")["id"], "credit": amount,
                          "description": f"WHT {inv['number']}"}], "wht", inv_id, ref=inv["number"], commit=False)
        self.conn.execute("UPDATE invoices SET wht=COALESCE(wht,0)+?, amount_paid=amount_paid+? WHERE id=?",
                          (amount, amount, inv_id))
        self._refresh_status(inv_id)

    def add_invoice_wht(self, inv_id, amount, d=None):
        """Withholding tax the customer deducts from an invoice, typed in manually.
        It settles that part of the invoice and is kept in the Withholding Tax account."""
        self.guard_write("post")
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        if not inv or inv["kind"] != "sale":
            raise AccError("Withholding tax is entered on customer invoices only.")
        if inv["status"] == "void":
            raise AccError("This invoice is void.")
        amount = r2(amount)
        if amount <= 0:
            raise AccError("Enter the withholding tax amount.")
        if amount - r2(inv["total"] - inv["amount_paid"]) > EPS:
            raise AccError(f"Withholding tax cannot be more than the balance due "
                           f"({inv['total'] - inv['amount_paid']:,.2f}).")
        d = d or today()
        self._post_wht(inv_id, amount, d)
        self.audit("wht", "invoice", inv_id, f"{inv['number']} {amount:,.2f}")
        self.conn.commit()

    def invoice(self, inv_id):
        return self.one("SELECT i.*, c.name AS contact, c.address, c.phone, c.email, c.tpin AS contact_tpin "
                        "FROM invoices i JOIN contacts c ON c.id=i.contact_id WHERE i.id=?", (inv_id,))

    def invoice_lines(self, inv_id):
        return self.q("SELECT l.*, d.name AS department FROM invoice_lines l "
                      "LEFT JOIN departments d ON d.id=l.department_id WHERE invoice_id=? ORDER BY l.id", (inv_id,))

    def invoices(self, kind, status=None, contact_id=None, search="", start=None, end=None, limit=None):
        sql = ("SELECT i.*, c.name AS contact, (i.total-i.amount_paid) AS balance FROM invoices i "
               "JOIN contacts c ON c.id=i.contact_id WHERE i.kind=?")
        args = [kind]
        if status == "unpaid":
            sql += " AND i.status IN ('open','partial')"
        elif status == "partial":
            sql += " AND i.status='partial'"
        elif status:
            sql += " AND i.status=?"; args.append(status)
        if contact_id:
            sql += " AND i.contact_id=?"; args.append(contact_id)
        if search:
            sql += " AND (i.number LIKE ? OR c.name LIKE ? OR i.reference LIKE ?)"; args += [f"%{search}%"] * 3
        if start:
            sql += " AND i.date>=?"; args.append(start)
        if end:
            sql += " AND i.date<=?"; args.append(end)
        sql += " ORDER BY i.date DESC, i.id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.q(sql, args)

    def void_invoice(self, inv_id, reason=""):
        self.guard_write("void")
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        if not inv or inv["status"] == "void":
            raise AccError("Document not found or already void.")
        if inv["amount_paid"] - (inv["wht"] or 0) > EPS:
            raise AccError("Remove the payments allocated to this document before voiding it.")
        d = max(today(), inv["date"])
        self.reverse_entry(inv["entry_id"], d, f"Void {inv['number']}: {reason}", commit=False)
        for e in self.q("SELECT id FROM journal_entries WHERE source_type='wht' AND source_id=?", (inv_id,)):
            self.reverse_entry(e["id"], d, f"Void WHT on {inv['number']}", commit=False)
        for l in self.invoice_lines(inv_id):
            if l["item_id"]:
                it = self.one("SELECT * FROM items WHERE id=?", (l["item_id"],))
                if it and it["kind"] == "stock":
                    sign = 1 if inv["kind"] == "sale" else -1
                    self.conn.execute("UPDATE items SET qty_on_hand=qty_on_hand+? WHERE id=?",
                                      (sign * l["qty"], it["id"]))
                    self.conn.execute("INSERT INTO stock_moves(item_id,date,qty,unit_cost,source_type,source_id,memo) "
                                      "VALUES(?,?,?,?,?,?,?)",
                                      (it["id"], d, sign * l["qty"], l["unit_cost"], "void", inv_id, inv["number"]))
        self.conn.execute("UPDATE invoices SET status='void' WHERE id=?", (inv_id,))
        self.audit("void", inv["kind"], inv_id, f"{inv['number']} {reason}")
        self.conn.commit()

    # ------------------------------------------------------------ quotations
    def create_quote(self, contact_id, d, lines, valid_until=None, memo="", reference="", prices_inc_vat=False,
                     apply_levy=True):
        """A quotation posts nothing; it can later be turned into an invoice."""
        self.guard_write("post")
        lines, t, valid_until = self._prepare_quote(contact_id, d, lines, valid_until, prices_inc_vat, apply_levy)
        number = self.next_number("quote")
        qid = self.conn.execute(
            "INSERT INTO quotes(number,contact_id,date,valid_until,subtotal,discount,vat,levy,total,prices_inc_vat,"
            "apply_levy,memo,reference,created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (number, contact_id, d, valid_until, t["subtotal"], t["discount"], t["vat"], t["levy"], t["total"],
             1 if prices_inc_vat else 0, 1 if apply_levy else 0, memo, reference, self.username)).lastrowid
        self._insert_quote_lines(qid, lines)
        self.audit("create", "quote", qid, f"{number} {t['total']:,.2f}")
        self.conn.commit()
        return qid

    def _prepare_quote(self, contact_id, d, lines, valid_until, prices_inc_vat, apply_levy):
        if not contact_id:
            raise AccError("Choose a customer.")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise AccError("Dates must be in the format YYYY-MM-DD.")
        levy_rate = self.levy_rate if apply_levy else 0.0
        lines = self._calc_lines(lines, prices_inc_vat, levy_rate)
        valid_until = valid_until or (date.fromisoformat(d) + timedelta(days=30)).isoformat()
        return lines, self.totals(lines), valid_until

    def _insert_quote_lines(self, qid, lines):
        for l in lines:
            item = self.one("SELECT * FROM items WHERE id=?", (l["item_id"],)) if l.get("item_id") else None
            acc = l.get("account_id") or (item["income_account_id"] if item else None)
            self.conn.execute(
                "INSERT INTO quote_lines(quote_id,item_id,description,qty,unit_price,discount_pct,discount_amt,"
                "vat_rate,account_id,department_id,net,vat,levy,line_date) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (qid, l.get("item_id"), l.get("description") or (item["name"] if item else ""), l["qty"],
                 l["unit_price"], l["discount_pct"], l["discount_amt"], l["vat_rate"], acc, l.get("department_id"),
                 l["net"], l["vat"], l["levy"], l.get("line_date") or ""))

    def edit_quote(self, qid, contact_id, d, lines, valid_until=None, memo="", reference="", apply_levy=True):
        """Rework a quotation that has been saved or sent. Keeps its number; posts nothing."""
        self.guard_write("post")
        q = self.quote(qid)
        if not q:
            raise AccError("Quotation not found.")
        if q["status"] == "invoiced":
            inv = self.val("SELECT number FROM invoices WHERE id=?", (q["invoice_id"],), "")
            raise AccError(f"{q['number']} has already been turned into invoice {inv}. Edit the invoice instead.")
        lines, t, valid_until = self._prepare_quote(contact_id, d, lines, valid_until, False, apply_levy)
        try:
            self.conn.execute("DELETE FROM quote_lines WHERE quote_id=?", (qid,))
            self.conn.execute(
                "UPDATE quotes SET contact_id=?, date=?, valid_until=?, subtotal=?, discount=?, vat=?, levy=?, total=?, "
                "prices_inc_vat=0, apply_levy=?, memo=?, reference=?, revision=COALESCE(revision,0)+1, edited_at=? "
                "WHERE id=?",
                (contact_id, d, valid_until, t["subtotal"], t["discount"], t["vat"], t["levy"], t["total"],
                 1 if apply_levy else 0, memo, reference, datetime.now().isoformat(timespec="seconds"), qid))
            self._insert_quote_lines(qid, lines)
            rev = self.val("SELECT revision FROM quotes WHERE id=?", (qid,), 1)
            self.audit("edit", "quote", qid, f"{q['number']} revision {rev}: total {q['total']:,.2f} -> "
                                             f"{t['total']:,.2f}")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return qid

    def quote(self, qid):
        return self.one("SELECT q.*, c.name AS contact, c.address, c.phone, c.email FROM quotes q "
                        "JOIN contacts c ON c.id=q.contact_id WHERE q.id=?", (qid,))

    def quote_lines(self, qid):
        return self.q("SELECT l.*, d.name AS department FROM quote_lines l LEFT JOIN departments d "
                      "ON d.id=l.department_id WHERE quote_id=? ORDER BY l.id", (qid,))

    def quotes(self, status=None, search="", limit=None):
        sql = ("SELECT q.*, c.name AS contact FROM quotes q JOIN contacts c ON c.id=q.contact_id WHERE 1=1")
        args = []
        if status:
            sql += " AND q.status=?"; args.append(status)
        if search:
            sql += " AND (q.number LIKE ? OR c.name LIKE ? OR q.reference LIKE ?)"; args += [f"%{search}%"] * 3
        sql += " ORDER BY q.date DESC, q.id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.q(sql, args)

    def set_quote_status(self, qid, status):
        self.guard_write("post")
        q = self.quote(qid)
        if q["status"] == "invoiced":
            raise AccError("This quotation has already been turned into an invoice.")
        if status not in ("open", "accepted", "declined", "cancelled"):
            raise AccError("Unknown status.")
        self.conn.execute("UPDATE quotes SET status=? WHERE id=?", (status, qid))
        self.audit(status, "quote", qid, q["number"])
        self.conn.commit()

    def convert_quote(self, qid, d=None, due_date=None):
        """Turn a quotation into an invoice with the same lines, discounts and levy."""
        q = self.quote(qid)
        if q["status"] in ("invoiced", "cancelled", "declined"):
            raise AccError(f"A {q['status']} quotation cannot be invoiced.")
        lines = [{"item_id": l["item_id"], "account_id": l["account_id"], "description": l["description"],
                  "qty": l["qty"], "unit_price": l["unit_price"], "discount_pct": l["discount_pct"],
                  "vat_rate": l["vat_rate"], "department_id": l["department_id"], "line_date": l["line_date"]}
                 for l in self.quote_lines(qid)]
        inv_id = self.create_invoice("sale", q["contact_id"], d or today(), lines, due_date=due_date,
                                     memo=q["memo"] or "", reference=q["reference"] or q["number"],
                                     prices_inc_vat=bool(q["prices_inc_vat"]), apply_levy=bool(q["apply_levy"]))
        self.conn.execute("UPDATE quotes SET status='invoiced', invoice_id=? WHERE id=?", (inv_id, qid))
        self.audit("invoiced", "quote", qid, q["number"])
        self.conn.commit()
        return inv_id

    # ------------------------------------------------------------ receipts & payments
    def _check_payment(self, kind, contact_id, account_id, amount, wht, allocations):
        if kind == "payment":
            self.need_module("purchases")
        amount = r2(amount)
        if amount <= 0:
            raise AccError("Amount must be greater than zero.")
        if not account_id:
            raise AccError("Choose the bank, cash or mobile money account.")
        if not contact_id:
            raise AccError("Choose a customer." if kind == "receipt" else "Choose a supplier.")
        wht = r2(wht)
        if wht < 0:
            raise AccError("Withholding tax cannot be negative.")
        settled = r2(amount + wht)
        allocations = {k: r2(v) for k, v in (allocations or {}).items() if r2(v) > 0}
        if r2(sum(allocations.values())) - settled > EPS:
            raise AccError("Allocated amounts exceed the payment amount.")
        inv_kind = "sale" if kind == "receipt" else "bill"
        for inv_id, amt in allocations.items():
            inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
            if not inv or inv["kind"] != inv_kind or inv["contact_id"] != contact_id or inv["status"] == "void":
                raise AccError("Allocation refers to an invalid document.")
            if amt - r2(inv["total"] - inv["amount_paid"]) > EPS:
                raise AccError(f"{inv['number']} has only {inv['total'] - inv['amount_paid']:,.2f} outstanding.")
        return amount, wht, settled, allocations

    def _post_payment(self, pid, kind, number, contact_id, d, account_id, amount, wht, settled):
        cname = self.val("SELECT name FROM contacts WHERE id=?", (contact_id,))
        if kind == "receipt":
            ctrl = self.account_by_subtype("receivable")["id"]
            lines = [{"account_id": account_id, "debit": amount, "description": f"{number} {cname}"},
                     {"account_id": ctrl, "credit": settled, "description": f"{number} {cname}"}]
            if wht:
                lines.append({"account_id": self.account_by_subtype("wht_receivable")["id"], "debit": wht,
                              "description": f"WHT withheld by {cname}"})
        else:
            ctrl = self.account_by_subtype("payable")["id"]
            lines = [{"account_id": ctrl, "debit": settled, "description": f"{number} {cname}"},
                     {"account_id": account_id, "credit": amount, "description": f"{number} {cname}"}]
            if wht:
                lines.append({"account_id": self.account_by_subtype("wht_payable")["id"], "credit": wht,
                              "description": f"WHT withheld from {cname}"})
        eid = self.post_entry(d, f"{'Receipt' if kind == 'receipt' else 'Payment'} {number} - {cname}", lines,
                              kind, pid, ref=number, commit=False)
        self.conn.execute("UPDATE payments SET entry_id=? WHERE id=?", (eid, pid))
        return eid

    def record_payment(self, kind, contact_id, d, account_id, amount, allocations=None, method="",
                       reference="", memo="", wht=0.0):
        """kind 'receipt' (from customer) or 'payment' (to supplier).
        allocations: {invoice_id: amount}. Unallocated money stays on account (credit)."""
        self.guard_write("post")
        amount, wht, settled, allocations = self._check_payment(kind, contact_id, account_id, amount, wht,
                                                                allocations)
        number = self.next_number(kind)
        pid = self.conn.execute(
            "INSERT INTO payments(kind,number,contact_id,date,account_id,amount,method,reference,memo,created_by,wht) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (kind, number, contact_id, d, account_id, amount, method, reference, memo, self.username,
             wht)).lastrowid
        try:
            self._post_payment(pid, kind, number, contact_id, d, account_id, amount, wht, settled)
        except Exception:
            self.conn.rollback()
            raise
        for inv_id, amt in allocations.items():
            self._allocate(pid, inv_id, amt)
        self.audit("create", kind, pid, f"{number} {amount:,.2f}")
        self.conn.commit()
        return pid

    def payment(self, payment_id):
        return self.one("SELECT * FROM payments WHERE id=?", (payment_id,))

    def payment_allocations(self, payment_id) -> dict:
        """{invoice_id: amount} applied by a receipt or payment."""
        return {r["invoice_id"]: r["amount"] for r in
                self.q("SELECT invoice_id, SUM(amount) amount FROM allocations WHERE payment_id=? "
                       "GROUP BY invoice_id", (payment_id,))}

    def edit_payment(self, payment_id, contact_id, d, account_id, amount, allocations=None, method="",
                     reference="", memo=None, wht=None):
        """Rework a receipt or supplier payment: same number, new amount/date/account/allocations.
        The invoices it paid are re-calculated."""
        self.guard_write("post")
        p = self.payment(payment_id)
        if not p:
            raise AccError("Payment not found.")
        if p["status"] == "void":
            raise AccError(f"{p['number']} is void and cannot be edited.")
        if self.one("SELECT 1 FROM journal_lines WHERE entry_id=? AND rec_id IS NOT NULL", (p["entry_id"],)):
            raise AccError(f"{p['number']} is part of a bank reconciliation and cannot be edited.")
        self.check_period(p["date"])
        self.check_period(d)
        wht = (p["wht"] or 0) if wht is None else wht
        memo = (p["memo"] or "") if memo is None else memo
        try:
            for a in self.q("SELECT * FROM allocations WHERE payment_id=?", (payment_id,)):
                self.conn.execute("UPDATE invoices SET amount_paid=amount_paid-? WHERE id=?",
                                  (a["amount"], a["invoice_id"]))
                self._refresh_status(a["invoice_id"])
            self.conn.execute("DELETE FROM allocations WHERE payment_id=?", (payment_id,))
            self._delete_entries([p["entry_id"]])
            amount, wht, settled, allocations = self._check_payment(p["kind"], contact_id, account_id, amount, wht,
                                                                    allocations)
            self.conn.execute(
                "UPDATE payments SET contact_id=?, date=?, account_id=?, amount=?, method=?, reference=?, memo=?, "
                "wht=?, revision=COALESCE(revision,0)+1, edited_at=? WHERE id=?",
                (contact_id, d, account_id, amount, method, reference, memo, wht,
                 datetime.now().isoformat(timespec="seconds"), payment_id))
            self._post_payment(payment_id, p["kind"], p["number"], contact_id, d, account_id, amount, wht, settled)
            for inv_id, amt in allocations.items():
                self._allocate(payment_id, inv_id, amt)
            rev = self.val("SELECT revision FROM payments WHERE id=?", (payment_id,), 1)
            self.audit("edit", p["kind"], payment_id, f"{p['number']} revision {rev}: {p['amount']:,.2f} -> "
                                                      f"{amount:,.2f}")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return payment_id

    def _allocate(self, pid, inv_id, amt):
        self.conn.execute("INSERT INTO allocations(payment_id,invoice_id,amount) VALUES(?,?,?)", (pid, inv_id, amt))
        self.conn.execute("UPDATE invoices SET amount_paid=amount_paid+? WHERE id=?", (amt, inv_id))
        self._refresh_status(inv_id)

    def _refresh_status(self, inv_id):
        inv = self.one("SELECT * FROM invoices WHERE id=?", (inv_id,))
        if inv["status"] == "void":
            return
        bal = r2(inv["total"] - inv["amount_paid"])
        st = "paid" if bal <= EPS else ("partial" if inv["amount_paid"] > EPS else "open")
        self.conn.execute("UPDATE invoices SET status=? WHERE id=?", (st, inv_id))

    def unallocated(self, payment_id):
        p = self.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        used = self.val("SELECT SUM(amount) FROM allocations WHERE payment_id=?", (payment_id,), 0)
        return r2(p["amount"] + (p["wht"] or 0) - used)

    def allocate_credit(self, payment_id, inv_id, amount):
        self.guard_write("post")
        if r2(amount) - self.unallocated(payment_id) > EPS:
            raise AccError("Amount exceeds the unallocated balance of this payment.")
        self._allocate(payment_id, inv_id, r2(amount))
        self.conn.commit()

    def void_payment(self, payment_id, reason=""):
        self.guard_write("void")
        p = self.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        if not p or p["status"] == "void":
            raise AccError("Payment not found or already void.")
        if self.one("SELECT 1 FROM journal_lines WHERE entry_id=? AND rec_id IS NOT NULL", (p["entry_id"],)):
            raise AccError("This payment is part of a bank reconciliation and cannot be voided.")
        self.reverse_entry(p["entry_id"], max(today(), p["date"]), f"Void {p['number']}: {reason}", commit=False)
        for a in self.q("SELECT * FROM allocations WHERE payment_id=?", (payment_id,)):
            self.conn.execute("UPDATE invoices SET amount_paid=amount_paid-? WHERE id=?", (a["amount"], a["invoice_id"]))
            self._refresh_status(a["invoice_id"])
        self.conn.execute("DELETE FROM allocations WHERE payment_id=?", (payment_id,))
        self.conn.execute("UPDATE payments SET status='void' WHERE id=?", (payment_id,))
        self.audit("void", p["kind"], payment_id, reason)
        self.conn.commit()

    def payments(self, kind, contact_id=None, search="", limit=None):
        sql = ("SELECT p.*, c.name AS contact, a.name AS account FROM payments p JOIN contacts c ON c.id=p.contact_id "
               "JOIN accounts a ON a.id=p.account_id WHERE p.kind=?")
        args = [kind]
        if contact_id:
            sql += " AND p.contact_id=?"; args.append(contact_id)
        if search:
            sql += " AND (p.number LIKE ? OR c.name LIKE ? OR p.reference LIKE ?)"; args += [f"%{search}%"] * 3
        sql += " ORDER BY p.date DESC, p.id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.q(sql, args)

    def cash_sale(self, contact_id, d, lines, account_id, method="Cash", reference="", memo="", prices_inc_vat=False,
                  apply_levy=True):
        inv_id = self.create_invoice("sale", contact_id, d, lines, due_date=d, memo=memo, reference=reference,
                                     prices_inc_vat=prices_inc_vat, apply_levy=apply_levy)
        total = self.val("SELECT total FROM invoices WHERE id=?", (inv_id,))
        self.record_payment("receipt", contact_id, d, account_id, total, {inv_id: total}, method, reference, memo)
        return inv_id

    # ------------------------------------------------------------ expenses & banking
    def record_expense(self, d, bank_account_id, lines, payee="", reference="", memo="", vat_inclusive=True):
        """Direct spend from a bank/cash account. lines: {account_id, amount, vat_rate, department_id, description}"""
        self.guard_write("post")
        je, total, vat_total = [], 0.0, 0.0
        no_vat = not self.claims_input_vat
        for l in lines:
            amt, rate = r2(l.get("amount")), (0.0 if no_vat else float(l.get("vat_rate") or 0))
            if amt <= 0:
                continue
            if rate:
                net = r2(amt / (1 + rate / 100)) if vat_inclusive else amt
                vat = r2(amt - net) if vat_inclusive else r2(amt * rate / 100)
            else:
                net, vat = amt, 0.0
            if l.get("department_id"):
                self.need_module("departments")
            je.append({"account_id": l["account_id"], "debit": net, "department_id": l.get("department_id"),
                       "description": l.get("description") or payee})
            total += net + vat
            vat_total += vat
        if not je:
            raise AccError("Enter at least one expense line.")
        if vat_total:
            je.append({"account_id": self.account_by_subtype("vat_input")["id"], "debit": r2(vat_total),
                       "description": "VAT on expense"})
        je.append({"account_id": bank_account_id, "credit": r2(total), "description": payee})
        eid = self.post_entry(d, f"Expense - {payee}" + (f" ({memo})" if memo else ""), je, "expense", ref=reference,
                              commit=False)
        self.audit("create", "expense", eid, f"{payee} {total:,.2f}")
        self.conn.commit()
        return eid

    def record_other_receipt(self, d, bank_account_id, income_account_id, amount, payer="", reference="", memo=""):
        self.guard_write("post")
        amount = r2(amount)
        eid = self.post_entry(d, f"Money received - {payer}" + (f" ({memo})" if memo else ""),
                              [{"account_id": bank_account_id, "debit": amount, "description": payer},
                               {"account_id": income_account_id, "credit": amount, "description": memo}],
                              "other_receipt", ref=reference, commit=False)
        self.audit("create", "other_receipt", eid, f"{payer} {amount:,.2f}")
        self.conn.commit()
        return eid

    def transfer(self, d, from_id, to_id, amount, memo="", reference=""):
        self.guard_write("post")
        if from_id == to_id:
            raise AccError("Choose two different accounts.")
        amount = r2(amount)
        if amount <= 0:
            raise AccError("Amount must be greater than zero.")
        eid = self.post_entry(d, memo or "Transfer", [{"account_id": to_id, "debit": amount},
                                                      {"account_id": from_id, "credit": amount}],
                              "transfer", ref=reference, commit=False)
        self.audit("create", "transfer", eid, f"{amount:,.2f}")
        self.conn.commit()
        return eid

    def bank_accounts(self):
        return self.accounts(subtypes=["bank", "cash"])

    # ------------------------------------------------------------ reconciliation
    def unreconciled_lines(self, account_id, up_to):
        return self.q("SELECT l.id, e.date, e.ref, e.memo, l.debit, l.credit FROM journal_lines l "
                      "JOIN journal_entries e ON e.id=l.entry_id WHERE l.account_id=? AND l.rec_id IS NULL "
                      "AND e.date<=? ORDER BY e.date, l.id", (account_id, up_to))

    def reconciled_balance(self, account_id):
        return r2(self.val("SELECT SUM(debit-credit) FROM journal_lines WHERE account_id=? AND rec_id IS NOT NULL",
                           (account_id,), 0))

    def reconcile(self, account_id, statement_date, statement_balance, line_ids):
        self.guard_write("journal")
        self.need_module("bank_rec")
        cleared = r2(self.reconciled_balance(account_id) + sum(
            r2(r["debit"]) - r2(r["credit"]) for r in self.q(
                f"SELECT debit, credit FROM journal_lines WHERE id IN ({','.join('?' * len(line_ids)) or 'NULL'})",
                list(line_ids))))
        if abs(cleared - r2(statement_balance)) > EPS:
            raise AccError(f"Cleared balance {cleared:,.2f} does not match the statement balance "
                           f"{float(statement_balance):,.2f}. Difference {cleared - float(statement_balance):,.2f}.")
        rid = self.conn.execute("INSERT INTO reconciliations(account_id,statement_date,statement_balance,created_by) "
                                "VALUES(?,?,?,?)", (account_id, statement_date, r2(statement_balance),
                                                    self.username)).lastrowid
        for lid in line_ids:
            self.conn.execute("UPDATE journal_lines SET rec_id=? WHERE id=? AND account_id=?", (rid, lid, account_id))
        self.audit("reconcile", "account", account_id, f"{statement_date} {statement_balance}")
        self.conn.commit()
        return rid

    # ------------------------------------------------------------ period close
    def fy_bounds(self, d: str | None = None):
        d = date.fromisoformat(d or today())
        m = int(self.setting("fy_start_month", 1) or 1)
        start = date(d.year if d.month >= m else d.year - 1, m, 1)
        end = date(start.year + 1, m, 1) - timedelta(days=1)
        return start.isoformat(), end.isoformat()

    def close_year(self, year_end: str):
        """Transfer income and expense balances to Retained Earnings and lock the period."""
        self.guard_write("setup")
        start, end = self.fy_bounds(year_end)
        if year_end != end:
            raise AccError(f"The financial year containing that date ends on {end}.")
        if self.one("SELECT 1 FROM journal_entries WHERE source_type='closing' AND date=?", (end,)):
            raise AccError("This year has already been closed.")
        re_id = self.account_by_subtype("retained")["id"]
        lines, net = [], 0.0
        for a in self.accounts(types=["income", "expense"], active_only=False):
            bal = self.balance(a["id"], as_of=end, start=start)
            if abs(bal) < EPS:
                continue
            if a["type"] == "income":
                lines.append({"account_id": a["id"], "debit": bal} if bal > 0 else {"account_id": a["id"], "credit": -bal})
                net += bal
            else:
                lines.append({"account_id": a["id"], "credit": bal} if bal > 0 else {"account_id": a["id"], "debit": -bal})
                net -= bal
        net = r2(net)
        if net > 0:
            lines.append({"account_id": re_id, "credit": net})
        elif net < 0:
            lines.append({"account_id": re_id, "debit": -net})
        if lines:
            self.post_entry(end, f"Year-end close {start} to {end}", lines, "closing", commit=False)
        self.conn.execute("INSERT INTO settings(key,value) VALUES('lock_date',?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (end,))
        self.audit("close_year", "period", None, f"{start} to {end}, net {net:,.2f}")
        self.conn.commit()
        return net

    def set_lock_date(self, d):
        self.guard_write("setup")
        if d:
            date.fromisoformat(d)
        self.set_setting("lock_date", d or "")
        self.audit("lock", "period", None, d or "unlocked")
        self.conn.commit()

    # ------------------------------------------------------------ opening balances
    def opening_balance(self, d, account_id, amount):
        """Positive amount = normal balance of the account. Offsets Opening Balance Equity."""
        self.guard_write("journal")
        a = self.one("SELECT * FROM accounts WHERE id=?", (account_id,))
        ob = self.account_by_subtype("opening")["id"]
        amount = r2(amount)
        normal_debit = a["type"] in ("asset", "expense")
        if amount < 0:
            normal_debit, amount = not normal_debit, -amount
        lines = ([{"account_id": account_id, "debit": amount}, {"account_id": ob, "credit": amount}] if normal_debit
                 else [{"account_id": ob, "debit": amount}, {"account_id": account_id, "credit": amount}])
        eid = self.post_entry(d, f"Opening balance: {a['code']} {a['name']}", lines, "opening", commit=False)
        self.audit("opening", "account", account_id, f"{amount:,.2f}")
        self.conn.commit()
        return eid

    # ------------------------------------------------------------ reports
    def _sum_by_account(self, start=None, end=None, department_id=None, exclude_closing=False):
        cond, args = ["1=1"], []
        if start:
            cond.append("e.date>=?"); args.append(start)
        if end:
            cond.append("e.date<=?"); args.append(end)
        if department_id:
            cond.append("l.department_id=?"); args.append(department_id)
        if exclude_closing:
            cond.append("e.source_type<>'closing'")
        sql = ("SELECT a.id, a.code, a.name, a.type, a.subtype, COALESCE(SUM(x.debit),0) AS dr, "
               "COALESCE(SUM(x.credit),0) AS cr FROM accounts a LEFT JOIN "
               "(SELECT l.account_id, l.debit, l.credit FROM journal_lines l JOIN journal_entries e "
               "ON e.id=l.entry_id WHERE " + " AND ".join(cond) + ") x ON x.account_id=a.id "
               "GROUP BY a.id ORDER BY a.code")
        return self.q(sql, args)

    def trial_balance(self, as_of=None):
        rows, tdr, tcr = [], 0.0, 0.0
        for a in self._sum_by_account(end=as_of):
            net = r2(a["dr"] - a["cr"])
            if abs(net) < EPS:
                continue
            dr, cr = (net, 0.0) if net > 0 else (0.0, -net)
            tdr += dr; tcr += cr
            rows.append({"code": a["code"], "name": a["name"], "type": a["type"], "debit": dr, "credit": cr})
        return {"rows": rows, "total_debit": r2(tdr), "total_credit": r2(tcr)}

    def profit_loss(self, start, end, department_id=None):
        income, cogs, expenses = [], [], []
        for a in self._sum_by_account(start, end, department_id, exclude_closing=True):
            if a["type"] == "income":
                v = r2(a["cr"] - a["dr"])
                if abs(v) > EPS:
                    income.append({"code": a["code"], "name": a["name"], "amount": v})
            elif a["type"] == "expense":
                v = r2(a["dr"] - a["cr"])
                if abs(v) > EPS:
                    row = {"code": a["code"], "name": a["name"], "amount": v}
                    (cogs if a["code"].startswith("5") else expenses).append(row)
        ti, tc, te = (r2(sum(r["amount"] for r in x)) for x in (income, cogs, expenses))
        return {"income": income, "cogs": cogs, "expenses": expenses, "total_income": ti, "total_cogs": tc,
                "gross_profit": r2(ti - tc), "total_expenses": te, "net_profit": r2(ti - tc - te)}

    def department_pl(self, start, end):
        rows = []
        for d in self.departments(active_only=False):
            pl = self.profit_loss(start, end, d["id"])
            rows.append({"department": d["name"], "income": pl["total_income"],
                         "costs": r2(pl["total_cogs"] + pl["total_expenses"]), "profit": pl["net_profit"]})
        return rows

    def balance_sheet(self, as_of):
        assets, liabs, equity = [], [], []
        fy_start, _ = self.fy_bounds(as_of)
        for a in self._sum_by_account(end=as_of):
            if a["type"] == "asset":
                v = r2(a["dr"] - a["cr"])
                if abs(v) > EPS:
                    assets.append({"code": a["code"], "name": a["name"], "amount": v})
            elif a["type"] in ("liability", "equity"):
                v = r2(a["cr"] - a["dr"])
                if abs(v) > EPS:
                    (liabs if a["type"] == "liability" else equity).append(
                        {"code": a["code"], "name": a["name"], "amount": v})
        # all unclosed profit to date (income - expense up to as_of, net of closing entries)
        unclosed = 0.0
        for a in self._sum_by_account(end=as_of):
            if a["type"] == "income":
                unclosed += a["cr"] - a["dr"]
            elif a["type"] == "expense":
                unclosed -= a["dr"] - a["cr"]
        unclosed = r2(unclosed)
        if abs(unclosed) > EPS:
            equity.append({"code": "", "name": "Current Year Earnings", "amount": unclosed})
        ta, tl, te = (r2(sum(r["amount"] for r in x)) for x in (assets, liabs, equity))
        return {"assets": assets, "liabilities": liabs, "equity": equity, "total_assets": ta,
                "total_liabilities": tl, "total_equity": te, "balanced": abs(ta - tl - te) < 0.01}

    def general_ledger(self, account_id, start, end):
        a = self.one("SELECT * FROM accounts WHERE id=?", (account_id,))
        debit_nature = a["type"] in ("asset", "expense")
        opening = self.balance(account_id, as_of=(date.fromisoformat(start) - timedelta(days=1)).isoformat())
        rows, bal = [], opening
        for r in self.q("SELECT e.date, e.ref, e.memo, e.source_type, l.debit, l.credit, l.description, "
                        "d.name AS department FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                        "LEFT JOIN departments d ON d.id=l.department_id WHERE l.account_id=? AND e.date BETWEEN ? AND ? "
                        "ORDER BY e.date, e.id, l.id", (account_id, start, end)):
            bal = r2(bal + (r["debit"] - r["credit"] if debit_nature else r["credit"] - r["debit"]))
            rows.append(dict(r, balance=bal))
        return {"account": a, "opening": opening, "rows": rows, "closing": bal}

    def aging(self, kind="sale", as_of=None):
        as_of = as_of or today()
        buckets = ["Current", "1-30", "31-60", "61-90", "90+"]
        out = {}
        for inv in self.q("SELECT i.*, c.name AS contact FROM invoices i JOIN contacts c ON c.id=i.contact_id "
                          "WHERE i.kind=? AND i.status IN ('open','partial') AND i.date<=?", (kind, as_of)):
            bal = r2(inv["total"] - inv["amount_paid"])
            days = (date.fromisoformat(as_of) - date.fromisoformat(inv["due_date"] or inv["date"])).days
            b = 0 if days <= 0 else 1 if days <= 30 else 2 if days <= 60 else 3 if days <= 90 else 4
            row = out.setdefault(inv["contact"], [0.0] * 5)
            row[b] = r2(row[b] + bal)
        rows = [{"contact": k, **{buckets[i]: v[i] for i in range(5)}, "Total": r2(sum(v))} for k, v in sorted(out.items())]
        totals = {b: r2(sum(r[b] for r in rows)) for b in buckets + ["Total"]}
        return {"buckets": buckets, "rows": rows, "totals": totals}

    def vat_summary(self, start, end):
        out_id = self.account_by_subtype("vat_output")["id"]
        in_id = self.account_by_subtype("vat_input")["id"]
        output = r2(self.val("SELECT SUM(l.credit-l.debit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                             "WHERE l.account_id=? AND e.date BETWEEN ? AND ?", (out_id, start, end), 0))
        inp = r2(self.val("SELECT SUM(l.debit-l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                          "WHERE l.account_id=? AND e.date BETWEEN ? AND ?", (in_id, start, end), 0))
        sales = r2(self.val("SELECT SUM(subtotal) FROM invoices WHERE kind='sale' AND status<>'void' "
                            "AND date BETWEEN ? AND ?", (start, end), 0))
        purchases = r2(self.val("SELECT SUM(subtotal) FROM invoices WHERE kind='bill' AND status<>'void' "
                                "AND date BETWEEN ? AND ?", (start, end), 0))
        return {"sales_net": sales, "purchases_net": purchases, "output_vat": output, "input_vat": inp,
                "net_vat": r2(output - inp)}

    def tax_liability(self, start, end):
        """Tax Liability Report: per tax agency and rate, the net amount taxed and the tax."""
        levy_rate = self.levy_rate
        rows = []
        levy_net = r2(self.val("SELECT SUM(l.net) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                               "WHERE i.kind='sale' AND i.status<>'void' AND l.levy<>0 AND i.date BETWEEN ? AND ?",
                               (start, end), 0))
        levy = r2(self.val("SELECT SUM(l.levy) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                           "WHERE i.kind='sale' AND i.status<>'void' AND i.date BETWEEN ? AND ?", (start, end), 0))
        if levy_rate or levy:
            rows.append({"agency": "Ministry of Tourism", "name": f"Tourism Levy {levy_rate:g}% (Sales)",
                         "rate": levy_rate, "net": levy_net, "tax": levy})
        for r in self.q("SELECT l.vat_rate AS rate, SUM(l.net) AS net, SUM(l.vat) AS vat FROM invoice_lines l "
                        "JOIN invoices i ON i.id=l.invoice_id WHERE i.kind='sale' AND i.status<>'void' "
                        "AND i.date BETWEEN ? AND ? GROUP BY l.vat_rate ORDER BY l.vat_rate DESC", (start, end)):
            rows.append({"agency": "Malawi Revenue Authority" if r["rate"] else "No Tax Agency",
                         "name": f"VAT {r['rate']:g}% (Sales)" if r["rate"] else "NO TAX SALES",
                         "rate": r["rate"], "net": r2(r["net"]), "tax": r2(r["vat"])})
        for r in self.q("SELECT l.vat_rate AS rate, SUM(l.net) AS net, SUM(l.vat) AS vat FROM invoice_lines l "
                        "JOIN invoices i ON i.id=l.invoice_id WHERE i.kind='bill' AND i.status<>'void' "
                        "AND i.date BETWEEN ? AND ? GROUP BY l.vat_rate ORDER BY l.vat_rate DESC", (start, end)):
            rows.append({"agency": "Malawi Revenue Authority" if r["rate"] else "No Tax Agency",
                         "name": f"VAT {r['rate']:g}% (Purchases)" if r["rate"] else "NO TAX PURCHASE",
                         "rate": r["rate"], "net": -r2(r["net"]), "tax": -r2(r["vat"])})
        # expenses paid directly (Spend money): VAT reclaimable and the amounts it was charged on
        vin = self.account_by_subtype("vat_input")["id"]
        exp = self.q("SELECT e.id, SUM(CASE WHEN l.account_id=? THEN l.debit-l.credit ELSE 0 END) AS vat, "
                     "SUM(CASE WHEN l.account_id<>? AND a.type IN ('expense','asset') AND a.subtype NOT IN "
                     "('bank','cash') THEN l.debit-l.credit ELSE 0 END) AS net FROM journal_entries e "
                     "JOIN journal_lines l ON l.entry_id=e.id JOIN accounts a ON a.id=l.account_id "
                     "WHERE e.source_type='expense' AND e.date BETWEEN ? AND ? GROUP BY e.id",
                     (vin, vin, start, end))
        with_vat = [x for x in exp if abs(x["vat"] or 0) > EPS]
        no_vat = [x for x in exp if abs(x["vat"] or 0) <= EPS]
        if with_vat:
            rows.append({"agency": "Malawi Revenue Authority", "name": "VAT on expenses (Purchases)", "rate": None,
                         "net": -r2(sum(x["net"] for x in with_vat)), "tax": -r2(sum(x["vat"] for x in with_vat))})
        if no_vat:
            rows.append({"agency": "No Tax Agency", "name": "NO TAX EXPENSES", "rate": 0.0,
                         "net": -r2(sum(x["net"] for x in no_vat)), "tax": 0.0})
        out_vat = r2(sum(r["tax"] for r in rows if r["agency"] == "Malawi Revenue Authority" and r["tax"] > 0))
        in_vat = r2(-sum(r["tax"] for r in rows if r["agency"] == "Malawi Revenue Authority" and r["tax"] < 0))
        return {"rows": rows, "total_net": r2(sum(r["net"] for r in rows)), "total_tax": r2(sum(r["tax"] for r in rows)),
                "output_vat": out_vat, "input_vat": in_vat, "vat_payable": r2(out_vat - in_vat), "levy": levy}

    def tourism_return(self, start, end):
        """Ministry of Tourism - Tax Summary Report (numbered lines as on the lodge's return)."""
        acc = self.account_by_subtype("tourism_levy")["id"]
        sales = r2(self.val("SELECT SUM(l.net) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                            "WHERE i.kind='sale' AND i.status<>'void' AND i.date BETWEEN ? AND ?", (start, end), 0))
        taxable = r2(self.val("SELECT SUM(l.net) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                              "WHERE i.kind='sale' AND i.status<>'void' AND l.levy<>0 AND i.date BETWEEN ? AND ?",
                              (start, end), 0))
        collected = r2(self.val("SELECT SUM(l.levy) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                                "WHERE i.kind='sale' AND i.status<>'void' AND i.date BETWEEN ? AND ?", (start, end), 0))

        def moves(types):
            return r2(self.val(
                f"SELECT SUM(l.credit-l.debit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                f"WHERE l.account_id=? AND e.date BETWEEN ? AND ? AND e.source_type IN ({','.join('?' * len(types))})",
                [acc, start, end] + list(types), 0))
        payments = r2(-moves(["expense", "transfer", "payment"]))
        other = moves(["manual", "opening"])
        prev = self.balance(acc, as_of=(date.fromisoformat(start) - timedelta(days=1)).isoformat())
        owing = r2(collected)
        current = r2(owing + other)
        total = r2(current + prev - payments)
        return {"lines": [(9, "Total sales in period, before tax", sales),
                          (10, "Total taxable sales in period, before tax", taxable),
                          (1, "Tax collected on sales", collected),
                          (11, "Adjustments to tax on sales", 0.0),
                          (17, "BALANCE OWING FOR PERIOD", owing),
                          (19, "Other adjustments", other),
                          (20, "CURRENT BALANCE OWING FOR PERIOD", current),
                          (21, "Tax due (or credit) from previous periods", prev),
                          (18, "Tax payments made this period", payments),
                          (22, "TOTAL AMOUNT DUE", total)],
                "bold": {17, 20, 22}, "total": total, "rate": self.levy_rate}

    def sales_by_product(self, start, end):
        """Sales by Product/Service Summary, grouped by department (or 'Not specified')."""
        total = r2(self.val("SELECT SUM(l.net) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id "
                            "WHERE i.kind='sale' AND i.status<>'void' AND i.date BETWEEN ? AND ?", (start, end), 0))
        groups = {}
        for r in self.q("SELECT COALESCE(d.name,'Not specified') AS grp, COALESCE(it.name, l.description) AS name, "
                        "SUM(l.qty) AS qty, SUM(l.net) AS amount, SUM(l.qty*COALESCE(l.unit_cost,0)) AS cos "
                        "FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id LEFT JOIN items it ON "
                        "it.id=l.item_id LEFT JOIN departments d ON d.id=l.department_id WHERE i.kind='sale' AND "
                        "i.status<>'void' AND i.date BETWEEN ? AND ? GROUP BY 1, 2 ORDER BY 1, 2",
                        (start, end)):
            groups.setdefault(r["grp"], []).append({"name": r["name"], "qty": r["qty"], "amount": r2(r["amount"]),
                                                    "cos": r2(r["cos"])})
        return {"groups": groups, "total": total,
                "qty": sum(x["qty"] for g in groups.values() for x in g),
                "cos": r2(sum(x["cos"] for g in groups.values() for x in g))}

    def tourism_summary(self, start, end):
        """Tourism levy charged on sales, paid to the authorities, and still owed."""
        acc = self.account_by_subtype("tourism_levy")["id"]
        months = {}
        for r in self.q("SELECT substr(i.date,1,7) AS m, SUM(CASE WHEN l.levy<>0 THEN l.net ELSE 0 END) AS base, "
                        "SUM(l.levy) AS levy, COUNT(DISTINCT CASE WHEN l.levy<>0 THEN i.id END) AS docs FROM invoice_lines l "
                        "JOIN invoices i ON i.id=l.invoice_id WHERE i.kind='sale' AND i.status<>'void' "
                        "AND i.date BETWEEN ? AND ? GROUP BY m", (start, end)):
            months[r["m"]] = {"base": r2(r["base"]), "levy": r2(r["levy"]), "docs": r["docs"], "paid": 0.0}
        for r in self.q("SELECT substr(e.date,1,7) AS m, SUM(l.debit-l.credit) AS paid FROM journal_lines l "
                        "JOIN journal_entries e ON e.id=l.entry_id WHERE l.account_id=? AND e.date BETWEEN ? AND ? "
                        "AND e.source_type NOT IN ('invoice','reversal') GROUP BY m", (acc, start, end)):
            months.setdefault(r["m"], {"base": 0.0, "levy": 0.0, "docs": 0, "paid": 0.0})["paid"] = r2(r["paid"])
        rows = [{"month": m, **v} for m, v in sorted(months.items())]
        depts = [{"department": r["name"] or "(no department)", "base": r2(r["base"]), "levy": r2(r["levy"])}
                 for r in self.q("SELECT d.name, SUM(l.net) AS base, SUM(l.levy) AS levy FROM invoice_lines l "
                                 "JOIN invoices i ON i.id=l.invoice_id LEFT JOIN departments d ON d.id=l.department_id "
                                 "WHERE i.kind='sale' AND i.status<>'void' AND l.levy<>0 AND i.date BETWEEN ? AND ? "
                                 "GROUP BY d.name ORDER BY levy DESC", (start, end))]
        return {"rate": self.levy_rate, "rows": rows, "departments": depts,
                "total_base": r2(sum(r["base"] for r in rows)), "total_levy": r2(sum(r["levy"] for r in rows)),
                "total_paid": r2(sum(r["paid"] for r in rows)), "owed": self.balance(acc, as_of=end)}

    def wht_summary(self, start, end):
        """Withholding tax deducted from suppliers (payable annually) and certificates from customers."""
        pay_acc = self.account_by_subtype("wht_payable")["id"]
        rec_acc = self.account_by_subtype("wht_receivable")["id"]
        deducted = [{"name": r["name"], "count": r["n"], "settled": r2(r["settled"]), "wht": r2(r["wht"])}
                    for r in self.q("SELECT c.name, COUNT(*) n, SUM(p.amount+p.wht) settled, SUM(p.wht) wht "
                                    "FROM payments p JOIN contacts c ON c.id=p.contact_id WHERE p.kind='payment' "
                                    "AND p.status<>'void' AND p.wht>0 AND p.date BETWEEN ? AND ? GROUP BY c.id "
                                    "ORDER BY wht DESC", (start, end))]
        certificates = [{"name": r["name"], "count": r["n"], "wht": r2(r["wht"])}
                        for r in self.q("SELECT c.name, COUNT(DISTINCT i.id) n, SUM(l.credit) wht FROM journal_entries e "
                                        "JOIN invoices i ON i.id=e.source_id JOIN contacts c ON c.id=i.contact_id "
                                        "JOIN journal_lines l ON l.entry_id=e.id AND l.credit>0 "
                                        "WHERE e.source_type='wht' AND i.status<>'void' AND e.date BETWEEN ? AND ? "
                                        "GROUP BY c.id ORDER BY wht DESC", (start, end))]
        paid = r2(self.val("SELECT SUM(l.debit-l.credit) FROM journal_lines l JOIN journal_entries e ON "
                           "e.id=l.entry_id WHERE l.account_id=? AND e.date BETWEEN ? AND ? AND e.source_type NOT IN "
                           "('payment','reversal')", (pay_acc, start, end), 0))
        return {"deducted": deducted, "certificates": certificates,
                "total_deducted": r2(sum(r["wht"] for r in deducted)), "paid": paid,
                "owed": self.balance(pay_acc, as_of=end), "certificates_total": r2(sum(r["wht"] for r in certificates)),
                "receivable": self.balance(rec_acc, as_of=end), "fy": self.fy_bounds(end)}

    def customer_statement(self, contact_id, start, end):
        c = self.one("SELECT * FROM contacts WHERE id=?", (contact_id,))
        inv_kind, pay_kind = ("sale", "receipt") if c["kind"] == "customer" else ("bill", "payment")
        def movements(cond, args):
            inv = self.q(f"SELECT date, number AS ref, 'Invoice' AS type, total AS amount FROM invoices "
                         f"WHERE contact_id=? AND kind=? AND status<>'void' AND {cond}", [contact_id, inv_kind] + args)
            inv = list(inv) + list(self.q(
                f"SELECT e.date, i.number AS ref, 'Withholding tax' AS type, -(l.credit) AS amount "
                f"FROM journal_entries e JOIN invoices i ON i.id=e.source_id JOIN journal_lines l ON l.entry_id=e.id "
                f"AND l.credit>0 WHERE e.source_type='wht' AND i.contact_id=? AND i.status<>'void' AND "
                f"{cond.replace('date', 'e.date')}", [contact_id] + args))
            pay = self.q(f"SELECT date, number AS ref, 'Payment' AS type, -(amount + COALESCE(wht,0)) AS amount "
                         f"FROM payments "
                         f"WHERE contact_id=? AND kind=? AND status<>'void' AND {cond}", [contact_id, pay_kind] + args)
            return sorted([dict(r) for r in inv] + [dict(r) for r in pay], key=lambda r: (r["date"], r["ref"]))
        opening = r2(sum(r["amount"] for r in movements("date<?", [start])))
        rows, bal = [], opening
        for r in movements("date BETWEEN ? AND ?", [start, end]):
            bal = r2(bal + r["amount"])
            rows.append(dict(r, balance=bal))
        return {"contact": c, "opening": opening, "rows": rows, "closing": bal}

    def inventory_valuation(self):
        rows = [{"code": i["code"] or "", "name": i["name"], "unit": i["unit"], "qty": i["qty_on_hand"],
                 "cost": i["cost_price"], "value": r2(i["qty_on_hand"] * i["cost_price"]),
                 "low": i["qty_on_hand"] <= i["reorder_level"]}
                for i in self.q("SELECT * FROM items WHERE kind='stock' AND active=1 ORDER BY name")]
        return {"rows": rows, "total": r2(sum(r["value"] for r in rows))}

    def dashboard(self, as_of=None):
        as_of = as_of or today()
        d = date.fromisoformat(as_of)
        m_start = d.replace(day=1).isoformat()
        pl = self.profit_loss(m_start, as_of)
        cash = r2(sum(self.balance(a["id"], as_of) for a in self.bank_accounts()))
        ar = r2(self.val("SELECT SUM(total-amount_paid) FROM invoices WHERE kind='sale' AND status IN ('open','partial')",
                         default=0))
        ap = r2(self.val("SELECT SUM(total-amount_paid) FROM invoices WHERE kind='bill' AND status IN ('open','partial')",
                         default=0))
        overdue = self.val("SELECT COUNT(*) FROM invoices WHERE kind='sale' AND status IN ('open','partial') AND due_date<?",
                           (as_of,), 0)
        keys = []
        y, m = d.year, d.month
        for _ in range(6):
            keys.append((y, m))
            m -= 1
            if m == 0:
                y, m = y - 1, 12
        keys.reverse()
        first = date(*keys[0], 1).isoformat()
        sums = {}
        for r in self.q("SELECT substr(e.date,1,7) AS ym, a.type, SUM(l.debit-l.credit) AS v FROM journal_lines l "
                        "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                        "WHERE e.date BETWEEN ? AND ? AND e.source_type<>'closing' AND a.type IN ('income','expense') "
                        "GROUP BY ym, a.type", (first, as_of)):
            sums[(r["ym"], r["type"])] = r["v"]
        months = [{"label": date(y, m, 1).strftime("%b"),
                   "income": r2(-sums.get((f"{y:04d}-{m:02d}", "income"), 0)),
                   "expense": r2(sums.get((f"{y:04d}-{m:02d}", "expense"), 0))} for y, m in keys]
        banks = [{"name": a["name"], "balance": self.balance(a["id"], as_of)} for a in self.bank_accounts()]
        recent = self.q("SELECT date, ref, memo, (SELECT SUM(debit) FROM journal_lines WHERE entry_id=e.id) AS amount "
                        "FROM journal_entries e ORDER BY id DESC LIMIT 8")
        paid_out = r2(self.val(
            "SELECT SUM(l.credit - l.debit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
            "JOIN accounts a ON a.id=l.account_id WHERE a.subtype IN ('bank','cash') AND e.date BETWEEN ? AND ? "
            "AND e.source_type IN ('expense','payment')", (m_start, as_of), 0))
        stock_bought = r2(self.val(
            "SELECT SUM(l.net) FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id JOIN items it "
            "ON it.id=l.item_id WHERE i.kind='bill' AND i.status<>'void' AND it.kind='stock' AND i.date BETWEEN ? AND ?",
            (m_start, as_of), 0))
        return {"paid_out_month": paid_out, "stock_bought_month": stock_bought, "income_month": pl["total_income"], "expense_month": r2(pl["total_cogs"] + pl["total_expenses"]),
                "profit_month": pl["net_profit"], "cash": cash, "receivables": ar, "payables": ap,
                "overdue": overdue, "months": months, "banks": banks, "recent": recent}

    def audit_trail(self, limit=1000, search=""):
        sql, args = "SELECT * FROM audit_log", []
        if search:
            sql += " WHERE username LIKE ? OR action LIKE ? OR entity LIKE ? OR details LIKE ?"
            args = [f"%{search}%"] * 4
        return self.q(sql + " ORDER BY id DESC LIMIT ?", args + [limit])

    # ------------------------------------------------------------ backup
    def backup(self, dest_dir) -> Path:
        self.require("backup")
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        name = f"{self.path.stem}_{datetime.now():%Y%m%d_%H%M%S}.nacc.bak"
        target = dest_dir / name
        bconn = sqlite3.connect(str(target))
        with bconn:
            self.conn.backup(bconn)
        bconn.close()
        self.audit("backup", "company", None, str(target))
        self.conn.commit()
        return target

    @staticmethod
    def restore(backup_file, company_path):
        """Replace a company file with a backup (call with the company closed)."""
        test = sqlite3.connect(str(backup_file))
        try:
            ok = test.execute("SELECT value FROM settings WHERE key='company_name'").fetchone()
        except sqlite3.DatabaseError:
            ok = None
        finally:
            test.close()
        if not ok:
            raise AccError("That file is not a Nolima Accounting backup.")
        company_path = Path(company_path)
        if company_path.exists():
            shutil.copy2(company_path, company_path.with_suffix(".before_restore"))
        for ext in ("-wal", "-shm"):
            p = Path(str(company_path) + ext)
            if p.exists():
                p.unlink()
        shutil.copy2(backup_file, company_path)

    def change_stamp(self):
        """A value that changes whenever the books change - by this program, or by another user of the same
        company file - or the day changes. Screens use it to skip reloading data that has not changed."""
        try:
            other = self.conn.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            other = None
        return self.conn.total_changes, other, date.today().isoformat(), self.username

    def close(self):
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass


def export_csv(path, headers, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for r in rows:
            w.writerow(r)
    return path

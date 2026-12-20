"""Demo commerce ledger. All order changes use one transaction per decision."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from .vendor.eligibility import assess_aftersale
from .vendor.retail_domain import apply_write, canonical_args

ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "data/orders.json").read_text(encoding="utf8"))
TODAY = date.fromisoformat(SEED["snapshot_date"])


class Refused(ValueError):
    pass


def review(order, question):
    facts = assess_aftersale(order, question, TODAY)
    if order["status"] != "已完成" or not order["received_date"]:
        raise Refused("仅已签收且尚未发起售后的订单可申请退货。")
    if facts["days_conflict"] or facts["delivery_status_conflict"]:
        raise Refused("签收信息存在冲突，请联系人工客服核实。")
    if facts["human_review_required"]:
        raise Refused("质量问题需要凭证和专人复核，请联系人工客服。")
    if facts["return_without_reason"] is not True:
        raise Refused("该订单不满足七天无理由退货条件。")
    return facts


def return_preview(order):
    # The sandbox supports whole-order requests only. Preserve integer cents.
    method = "original"
    item = {"item_id": order["order_id"], "price": order["amount_cents"] / 100}
    payload = {"items": [item], "status": "delivered",
               "payment_history": [{"payment_method_id": method}]}
    customer = {"payment_methods": {method: {"source": "credit_card"}}}
    args = canonical_args("return", {"order_id": order["order_id"],
                          "item_ids": [item["item_id"]], "payment_method_id": method})
    changed, _, preview = apply_write("return", args, payload, customer, {})
    if changed["status"] != "return requested":
        raise Refused("退货状态异常，操作已停止。")
    return preview["refund_amount"]


class Store:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "store.sqlite"
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS orders(
                order_id TEXT PRIMARY KEY, owner TEXT NOT NULL, product TEXT NOT NULL,
                amount_cents INTEGER NOT NULL, quantity INTEGER NOT NULL,
                received_date TEXT, status TEXT NOT NULL, version INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS tickets(
                id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders,
                owner TEXT NOT NULL, version INTEGER NOT NULL, stage TEXT NOT NULL,
                amount_cents INTEGER NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE UNIQUE INDEX IF NOT EXISTS active_return ON tickets(order_id)
                WHERE stage IN ('customer', 'reviewer');
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, ticket TEXT, actor TEXT, decision TEXT,
                at TEXT DEFAULT CURRENT_TIMESTAMP);
            """)
            for i, row in enumerate(SEED["orders"]):
                db.execute("""INSERT OR IGNORE INTO orders
                    (order_id, owner, product, amount_cents, quantity, received_date, status)
                    VALUES (:order_id,:owner,:product,:amount_cents,:quantity,:received_date,:status)""",
                           {**row, "owner": "buyer" if i < 10 else "other"})

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def orders(self, actor):
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM orders WHERE owner=? ORDER BY order_id", (actor,))]

    def order(self, actor, oid):
        with self.connect() as db:
            return self._order(db, actor, oid)

    @staticmethod
    def _order(db, actor, oid):
        row = db.execute("SELECT * FROM orders WHERE order_id=? AND owner=?", (oid, actor)).fetchone()
        if not row:
            raise Refused("未找到可访问的订单。")
        return dict(row)

    def create(self, ticket, actor, oid, question):
        with self.connect(True) as db:
            order = self._order(db, actor, oid)
            facts = review(order, question)
            amount = return_preview(order)
            existing = db.execute("SELECT id FROM tickets WHERE order_id=? AND stage IN ('customer','reviewer')",
                                  (oid,)).fetchone()
            if existing and existing["id"] != ticket:
                raise Refused("这笔订单已有待处理申请，请查看待办。")
            if not existing:
                db.execute("""INSERT INTO tickets(id,order_id,owner,version,stage,amount_cents)
                           VALUES (?,?,?,?,'customer',?)""",
                           (ticket, oid, actor, order["version"], order["amount_cents"]))
                db.execute("INSERT INTO events(ticket,actor,decision) VALUES (?,?,'draft')", (ticket, actor))
        return {"product": order["product"], "quantity": order["quantity"],
                "amount": amount, "days": facts["days_since_received"], "order_id": oid}

    def tickets(self, actor):
        with self.connect() as db:
            return [dict(r) for r in db.execute("""
                SELECT t.*,o.product FROM tickets t JOIN orders o USING(order_id)
                WHERE (t.owner=? OR (?='reviewer' AND t.stage!='customer'))
                ORDER BY t.rowid DESC LIMIT 50""", (actor, actor))]

    def decide(self, ticket, actor, step, accept):
        with self.connect(True) as db:
            t = db.execute("SELECT * FROM tickets WHERE id=?", (ticket,)).fetchone()
            if not t or actor != (t["owner"] if step == "customer" else "reviewer"):
                raise Refused("当前身份不能操作这项申请。")
            if t["stage"] != step:
                # A process may exit after commit but before saving its graph checkpoint.
                return t["stage"]
            order = self._order(db, t["owner"], t["order_id"])
            if not accept:
                stage = "withdrawn" if step == "customer" else "declined"
            elif order["version"] != t["version"] or order["amount_cents"] != t["amount_cents"] or order["status"] != "已完成":
                stage = "expired"
            elif step == "customer":
                stage = "reviewer"
            else:
                review(order, "")
                return_preview(order)
                db.execute("UPDATE orders SET status='退货已申请',version=version+1 WHERE order_id=?",
                           (t["order_id"],))
                stage = "requested"
            db.execute("UPDATE tickets SET stage=? WHERE id=?", (stage, ticket))
            db.execute("INSERT INTO events(ticket,actor,decision) VALUES (?,?,?)", (ticket, actor, stage))
            return stage

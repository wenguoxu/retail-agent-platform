"""Retrieval, routing and analytics. The optional model never receives a write tool."""
import json
import os
import re
import sqlite3
from contextlib import closing

import httpx

from evaluate_retrieval import make_bm25
from .store import ROOT, Refused

DOCS = {p.stem: p.read_text(encoding="utf8") for p in (ROOT / "knowledge").glob("*.md")}
SEARCH = make_bm25(DOCS)
SCHEMA = """SQLite table sales(product TEXT, status TEXT, amount_cents INT, quantity INT).
每行一笔订单。金额单位分。状态包含已完成、处理中、退货已申请、退款中、已退款等。
只能返回一条 SELECT，查询应为聚合统计，列名用中文，金额转换为元。
不要返回 Markdown。无法回答返回 UNKNOWN。"""


def model(system, question):
    """Opt in only when a base URL, model name and credential are all configured."""
    url, name, key = (os.getenv("RETAIL_" + k) for k in ("BASE_URL", "MODEL", "API_KEY"))
    if not all([url, name, key]):
        return None
    try:
        r = httpx.post(url.rstrip("/") + "/chat/completions", timeout=18,
                       headers={"Authorization": "Bearer " + key},
                       json={"model": name, "temperature": 0, "max_tokens": 400,
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": question}]})
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"]
        return text.strip() if isinstance(text, str) else None
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return None


def route(question):
    if re.search(r"(不要|别|取消|暂不|不用|不想).{0,5}退货", question):
        return "policy"
    if re.search(r"(申请|办理|发起|帮我|我要|我想|提交).{0,10}退货|^退货", question):
        return "return"
    if re.search(r"退货政策|退货规则|怎么|多久|几天|能否|能不能|可以退|发票|运费", question):
        return "policy"
    if re.search(r"DEMO\d{10}|订单|物流|发货|签收|状态", question, re.I):
        return "order"
    guess = model("把问题分类为 policy（咨询）、order（查询）或 return（明确要求退货）。仅输出英文分类。", question)
    return guess if guess in {"order", "return", "policy"} else "policy"


def search_policy(question):
    return [{"id": key, "title": DOCS[key].splitlines()[0].strip("# "),
             "text": DOCS[key]} for key in SEARCH(question)[:3]]


def support(question):
    hits = search_policy(question)
    if not hits:
        return {"answer": "未检索到相关规则，请补充商品类型或具体问题。", "sources": []}
    answer = model("仅依据以下文档回答售后问题，不能承诺订单状态或执行操作。用中文标注文档编号。\n"
                   + "\n".join(f'[{h["id"]}] {h["text"]}' for h in hits), question)
    return {"answer": answer or hits[0]["text"], "sources": hits,
            "mode": "RAG" if answer else "BM25 · 原文"}


def template(question):
    if re.search(r"退货|售后|退款", question):
        return """SELECT status AS 售后状态, COUNT(*) AS 订单数,
        ROUND(SUM(amount_cents)/100.0,2) AS 涉及金额
        FROM sales WHERE status IN ('退款中','已退款','退货已申请') GROUP BY status"""
    if re.search(r"商品|品类|销售|成交|排行", question):
        return """SELECT product AS 商品, SUM(quantity) AS 件数,
        ROUND(SUM(amount_cents)/100.0,2) AS 已完成金额
        FROM sales WHERE status='已完成' GROUP BY product ORDER BY 已完成金额 DESC"""
    if re.search(r"订单|状态|分布", question):
        return "SELECT status AS 状态, COUNT(*) AS 笔数 FROM sales GROUP BY status ORDER BY 笔数 DESC"
    raise Refused("离线可查订单状态分布、各商品已完成金额和售后统计。")


def read_report(store, sql):
    """Materialise only the four public metrics in a new, bounded, read-only connection."""
    if len(sql) > 1800 or not re.match(r"^\s*select\s", sql, re.I):
        raise Refused("仅支持只读 SELECT。")
    with store.connect() as source, closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE sales(product TEXT,status TEXT,amount_cents INT,quantity INT)")
        db.executemany("INSERT INTO sales VALUES (?,?,?,?)", source.execute(
            "SELECT product,status,amount_cents,quantity FROM orders"))
        db.commit()
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32768)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 12)

        def allow(op, arg, func, *_):
            if op == sqlite3.SQLITE_SELECT or (op == sqlite3.SQLITE_READ and arg == "sales"):
                return sqlite3.SQLITE_OK
            if op == sqlite3.SQLITE_FUNCTION and func in {"count", "round", "sum", "avg", "min", "max", "coalesce"}:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(allow)
        budget = iter(range(200))
        db.set_progress_handler(lambda: int(next(budget, None) is None), 1000)
        db.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        cursor = db.execute(sql)
        rows = cursor.fetchmany(50)
        if any(isinstance(x, bytes) for r in rows for x in r):
            raise Refused("不支持二进制列。")
        return {"columns": [c[0] for c in cursor.description], "rows": rows}


def analytics(store, question):
    candidate = model(SCHEMA, question)
    for attempt in range(2):
        if not candidate:
            break
        try:
            result = read_report(store, candidate)
            return {"answer": "按当前订单快照统计，最多显示 50 行。", "sql": candidate,
                    "table": result, "mode": "Text2SQL" if not attempt else "Text2SQL · 已修正"}
        except (sqlite3.Error, Refused) as error:
            if attempt == 0:
                candidate = model(SCHEMA, f"{question}\n修正 SQL {candidate}\n数据库提示 {error}")
    sql = template(question)
    return {"sql": sql, "table": read_report(store, sql), "answer": "当前演示订单快照",
            "mode": "离线报表 · 固定 SQL"}

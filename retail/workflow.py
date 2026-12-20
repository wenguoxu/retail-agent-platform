"""One thread per request. Resume decisions come only from authenticated API actions."""
import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import agents
from .store import Refused


class State(TypedDict, total=False):
    id: str
    actor: str
    question: str
    oid: str
    route: str
    result: dict
    preview: dict
    stage: str
    trace: list[str]


FINAL = {"declined": "审核员已驳回，订单未变更。", "withdrawn": "已撤回申请。",
         "expired": "订单已发生变更，请重新核对。", "requested": "已申请退货，尚未退款。"}


def build(store, saver):
    def supervise(s):
        if s["actor"] == "analyst":
            route = "analytics"
        elif s["actor"] in {"buyer", "other"}:
            route = agents.route(s["question"])
        else:
            raise Refused("请在审批待办中操作。")
        matches = set(re.findall(r"DEMO\d{10}(?!\d)", s["question"].upper()))
        if s.get("oid"):
            matches.add(s["oid"])
        if route in {"order", "return"} and len(matches) != 1:
            raise Refused("请指定一笔订单。")
        return {"route": route, "oid": next(iter(matches), ""), "trace": ["路由", route]}

    def order(s):
        item = store.order(s["actor"], s["oid"])
        return {"result": {"answer": f'{item["product"]} · {item["status"]} · ¥{item["amount_cents"]/100:.2f}',
                           "order": item}, "trace": s["trace"] + ["归属校验", "订单查询"]}

    def policy(s):
        return {"result": agents.support(s["question"]), "trace": s["trace"] + ["政策检索"]}

    def analytics(s):
        return {"result": agents.analytics(store, s["question"]),
                "trace": s["trace"] + ["报表选择", "SQL 校验", "只读查询"]}

    def prepare(s):
        preview = store.create(s["id"], s["actor"], s["oid"], s["question"])
        return {"preview": preview, "stage": "customer", "trace": s["trace"] + ["资格校验", "退货草稿"]}

    def decide(s):
        step = s["stage"]
        choice = interrupt({"step": step, "preview": s["preview"]})
        stage = store.decide(s["id"], choice["actor"], step, choice["accept"])
        return {"stage": stage, "trace": s["trace"] + [step, stage],
                "result": {"answer": FINAL.get(stage, "用户已确认，等待审核。")}}

    g = StateGraph(State)
    g.add_node("supervise", supervise)
    for name, handler in (("order", order), ("policy", policy), ("analytics", analytics)):
        g.add_node(name, handler)
        g.add_edge(name, END)
    g.add_node("prepare", prepare)
    g.add_node("decision", decide)
    g.add_edge(START, "supervise")
    g.add_conditional_edges("supervise", lambda s: s["route"],
                            {"order": "order", "policy": "policy", "return": "prepare", "analytics": "analytics"})
    g.add_edge("prepare", "decision")
    g.add_conditional_edges("decision", lambda s: "decision" if s["stage"] == "reviewer" else END,
                            {"decision": "decision", END: END})
    return g.compile(checkpointer=saver)

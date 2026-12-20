import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, Field, StrictBool

from .store import ROOT, Refused, Store, TODAY
from .workflow import build

ROLES = ("buyer", "other", "reviewer", "analyst")


class Message(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    order_id: str = Field(default="", pattern=r"^(DEMO\d{10})?$")


class Decision(BaseModel):
    step: Literal["customer", "reviewer"]
    accept: StrictBool


def response(state):
    result = state.get("result", {}).copy()
    if state.get("stage") == "customer":
        result["answer"] = "请核对整单退货明细。商品须符合退货条件，确认后交由审核员处理。"
    return {**result, **{k: state[k] for k in ("id", "stage", "trace", "preview") if k in state}}


def create_app(directory=None, demo=None):
    directory = Path(directory or os.getenv("RETAIL_DATA", "var"))
    demo = os.getenv("RETAIL_DEMO") == "1" if demo is None else demo
    credentials = {role: role if demo else os.getenv(f"RETAIL_{role.upper()}_TOKEN", "")
                   for role in ROLES}
    used = [token for token in credentials.values() if token]
    if len(set(used)) != len(used):
        raise RuntimeError("Configure distinct credentials per role.")
    locks = [Lock() for _ in range(64)]

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store(directory)
        with SqliteSaver.from_conn_string(str(directory / "graph.sqlite")) as saver:
            app.state.flow = build(app.state.store, saver)
            yield

    app = FastAPI(title="Retail Agent Platform", lifespan=lifespan)

    def identity(authorization: str = Header(default="")):
        for role, token in credentials.items():
            if token and secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
                return role
        raise HTTPException(401, "请选择演示身份，或配置角色令牌。")

    @app.exception_handler(Refused)
    async def refused(_, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.get("/")
    def home():
        return FileResponse(ROOT / "web/index.html")

    @app.get("/health")
    def health():
        return {"ok": True, "demo": demo, "snapshot": TODAY.isoformat(),
                "model_configured": all(os.getenv("RETAIL_" + k) for k in ("MODEL", "API_KEY", "BASE_URL"))}

    @app.get("/api/workspace")
    def workspace(actor=Depends(identity)):
        store = app.state.store
        return {"actor": actor, "orders": store.orders(actor), "tickets": store.tickets(actor)}

    @app.post("/api/chat")
    def chat(message: Message, actor=Depends(identity)):
        ticket = str(uuid4())
        state = {"actor": actor, "question": message.question.strip(), "id": ticket, "oid": message.order_id}
        return response(app.state.flow.invoke(state, {"configurable": {"thread_id": ticket}}))

    @app.post("/api/tickets/{ticket}/decision")
    def decide(ticket: UUID, body: Decision, actor=Depends(identity)):
        config = {"configurable": {"thread_id": str(ticket)}}
        flow = app.state.flow
        with locks[ticket.int % len(locks)]:
            current = flow.get_state(config)
            state = current.values
            if not state.get("preview") or actor not in (state.get("actor"), "reviewer"):
                raise HTTPException(404, "未找到退货申请。")
            required = state["actor"] if body.step == "customer" else "reviewer"
            if actor != required:
                raise HTTPException(403, "角色无权进行此操作。")
            if state.get("stage") != body.step or not current.next:
                raise Refused("此步骤已结束，请刷新待办。")
            command = Command(resume={"actor": actor, "accept": body.accept})
            return response(flow.invoke(command, config))

    return app


app = create_app()

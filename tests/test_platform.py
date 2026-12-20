from concurrent.futures import ThreadPoolExecutor
import sqlite3

from fastapi.testclient import TestClient
import pytest

from retail import agents
from retail.api import create_app
from retail.store import Refused, Store


def headers(actor="buyer"):
    return {"Authorization": "Bearer " + actor}


def chat(c, text="申请退货", oid="DEMO2026110004", actor="buyer"):
    return c.post("/api/chat", headers=headers(actor), json={"question": text, "order_id": oid})


def decide(c, ticket, step="customer", actor="buyer", accept=True):
    return c.post("/api/tickets/" + ticket + "/decision", headers=headers(actor),
                  json={"step": step, "accept": accept})


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("API_KEY", "MODEL", "BASE_URL"):
        monkeypatch.delenv("RETAIL_" + name, raising=False)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, True)) as c:
        yield c


def test_auth_and_order_scope(client):
    assert client.get("/api/workspace").status_code == 401
    assert len(client.get("/api/workspace", headers=headers()).json()["orders"]) == 10
    assert chat(client, "查订单", actor="other").status_code == 409
    assert chat(client, "查订单").json()["order"]["quantity"] == 1
    assert chat(client, "查订单 DEMO2026110005").status_code == 409
    assert chat(client, actor="reviewer").status_code == 409
    assert chat(client, oid="DEMO2026110003").status_code == 409


def test_resume_after_restart_and_replay(tmp_path):
    with TestClient(create_app(tmp_path, True)) as c:
        draft = chat(c).json()
        ticket = draft["id"]
        assert draft["preview"]["amount"] == 199
        assert draft["stage"] == "customer"
        assert chat(c).status_code == 409
        assert decide(c, ticket, actor="other").status_code == 404
        assert decide(c, ticket, actor="reviewer").status_code == 403
        assert decide(c, ticket).json()["stage"] == "reviewer"
        assert decide(c, ticket).status_code == 409
        assert decide(c, ticket, "reviewer").status_code == 403
        assert chat(c, "查订单").json()["order"]["status"] == "已完成"
    with TestClient(create_app(tmp_path, True)) as c:
        def approve(_):
            return decide(c, ticket, "reviewer", "reviewer").status_code
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(approve, range(2))) == [200, 409]
        item = chat(c, "查订单").json()["order"]
        assert item["status"] == "退货已申请" and item["version"] == 1
        assert chat(c).status_code == 409
        result = chat(c, "售后统计", "", "analyst").json()
        assert any(r[0] == "退货已申请" and r[1] == 1 for r in result["table"]["rows"])


def test_withdraw_and_decline(client):
    ticket = chat(client).json()["id"]
    assert decide(client, ticket, accept=False).json()["stage"] == "withdrawn"
    ticket = chat(client).json()["id"]
    assert decide(client, ticket).json()["stage"] == "reviewer"
    assert decide(client, ticket, "reviewer", "reviewer", False).json()["stage"] == "declined"
    assert chat(client, "查订单").json()["order"]["version"] == 0


def test_stale_order(client):
    ticket = chat(client).json()["id"]
    with client.app.state.store.connect(True) as db:
        db.execute("UPDATE orders SET version=version+1")
    assert decide(client, ticket).json()["stage"] == "expired"


def test_policy_and_disagreement(client):
    result = chat(client, "定制商品能不能七天无理由退货", "").json()
    assert "return_policy" in [s["id"] for s in result["sources"]]
    assert chat(client, "签收20天，申请退货").status_code == 409
    assert chat(client, "不要帮我退货").json().get("stage") is None


@pytest.mark.parametrize("sql", ["DELETE FROM sales", "SELECT * FROM orders",
                                  "SELECT 1; SELECT 2", "SELECT * FROM sqlite_master"])
def test_analytics_boundary(tmp_path, sql):
    with pytest.raises((Refused, sqlite3.Error)):
        agents.read_report(Store(tmp_path), sql)


def test_sql_retry(client, monkeypatch):
    replies = iter(["SELECT * FROM missing", "SELECT count(*) FROM sales"])
    monkeypatch.setattr(agents, "model", lambda *_: next(replies))
    result = chat(client, "多少笔订单", "", "analyst").json()
    assert result["table"]["rows"] == [[20]]
    assert "修正" in result["mode"]


def test_mcp_tools(tmp_path, monkeypatch):
    from retail.mcp_server import find_policy, my_order
    monkeypatch.setenv("RETAIL_DATA", str(tmp_path))
    assert find_policy("退货")
    assert my_order("DEMO2026110004")["owner"] == "buyer"
    with pytest.raises(Refused):
        my_order("DEMO2026110011")

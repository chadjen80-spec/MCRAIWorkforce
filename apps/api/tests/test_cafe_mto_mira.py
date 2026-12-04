"""Mira in made-to-order mode: the spoken Thai fixture, the model path, and "Mira can never place the order"."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.cafe import mto_seed
from app.cafe.models import CafeItemOptionGroup, CafeMenuItem, CafeOption, CafeOrder
from app.db import session_scope
from app.services import router as hybrid_router

CASES = json.loads((Path(__file__).parent / "fixtures" / "mto_utterances_th.json").read_text(encoding="utf-8"))["cases"]


@pytest.fixture
def shop(fresh_state, client, auth, org_a):
    fresh_state.cafe_enabled = True
    fresh_state.cafe_modules = "made_to_order"
    with session_scope() as session:
        return mto_seed.seed(session, org_a["org_id"])


def say(client, auth, table, text, use_ai=False):
    r = client.post(f"/v1/cafe/mto/tables/{table}/assistant", json={"text": text, "use_ai": use_ai}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_fixture_has_at_least_20_sentences():
    assert len(CASES) >= 20


@pytest.mark.parametrize("case", CASES, ids=[c["text"][:30] for c in CASES])
def test_spoken_thai(case, client, auth, shop):
    table = shop["tables"]["T1"]
    for name in case.get("unavailable_items", []):
        client.patch(f"/v1/cafe/mto/items/{shop['items'][name]}", json={"available": False}, headers=auth)
    for name in case.get("unavailable_options", []):
        client.patch(f"/v1/cafe/mto/options/{shop['options'][name]}", json={"available": False}, headers=auth)
    for text in case.get("before", []):
        say(client, auth, table, text)
    out = say(client, auth, table, case["text"])
    cart = out["cart"]
    got = [{"item": x["name"], "options": [o["name"] for o in x["options"]], "quantity": x["quantity"],
            **({"note": x["note"]} if x["note"] else {})} for x in cart["lines"]]
    assert got == case["lines"], out["reply"]
    if "total" in case:
        assert cart["total"] == case["total"]
    if "ask" in case:
        waiting = (cart["pending"] or {}).get("queue", [])
        assert waiting, out["reply"]
        asked = next(e for e in out["events"] if e["type"] == "ask")
        assert asked["group"] == case["ask"]
        if "choices" in case:
            assert [c["name"] for c in asked["choices"]] == case["choices"]
    elif not case.get("before"):
        assert not (cart["pending"] or {}).get("queue"), out["reply"]
    if "allergy" in case:
        assert cart["allergy"] == case["allergy"]
    for text in case.get("reply_contains", []):
        assert text in out["reply"], out["reply"]
    for text in case.get("reply_excludes", []):
        assert text not in out["reply"], out["reply"]
    for kind in case.get("events", []):
        assert kind in [e["type"] for e in out["events"]]
    if "orders" in case:
        with session_scope() as session:
            assert session.query(CafeOrder).count() == case["orders"]


def test_example_sentence_end_to_end_reaches_kitchen(client, auth, shop):
    """The acceptance sentence: right cart, right price, tap Confirm, the kitchen sees every option and the allergy."""
    table = shop["tables"]["T1"]
    say(client, auth, table, "แพ้กุ้งนะคะ")
    out = say(client, auth, table, "กะเพราหมูสับไข่ดาว เผ็ดน้อย ไม่ใส่ถั่วฝักยาว แล้วก็ข้าวผัดกุ้งอีกจานกลับบ้าน")
    assert out["cart"]["total"] == "125.00" and "confirm_token" not in json.dumps(out["tool_calls"])
    r = client.post(f"/v1/cafe/mto/tables/{table}/cart/submit", json={"confirm_token": out["cart"]["confirm_token"]},
                    headers={**auth, "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 201, r.text
    kitchen = client.get("/v1/cafe/mto/orders", headers=auth).json()["items"]
    assert len(kitchen) == 1 and kitchen[0]["allergy"] == "แพ้กุ้ง"
    lines = {x["name"]: x for x in kitchen[0]["lines"]}
    assert [o["name"] for o in lines["ผัดกะเพรา"]["options"]] == ["หมูสับ", "ไข่ดาว", "ธรรมดา", "เผ็ดน้อย", "ไม่ใส่ถั่ว"]
    assert lines["ผัดกะเพรา"]["note"] == "ถั่วฝักยาว" and lines["ผัดกะเพรา"]["unit_price"] == "60.00"
    assert [o["name"] for o in lines["ข้าวผัด"]["options"]] == ["กุ้ง", "ธรรมดา", "กลับบ้าน"]


def test_dishes_that_share_words_with_fixed_menu_items(client, auth, shop, org_a):
    """A shop that already sells fixed dishes ("ข้าวกะเพราหมูสับไข่ดาว", alias "กะเพราหมู"; "ข้าวผัดหมู", alias "ข้าวผัด")
    still gets the made-to-order dishes whose options explain the rest of the sentence."""
    with session_scope() as session:
        fried = session.get(CafeMenuItem, uuid.UUID(shop["items"]["ข้าวผัด"]))
        for name, price, aliases in [("ข้าวกะเพราหมูสับไข่ดาว", 55, ["กะเพรา", "กะเพราหมู"]), ("ข้าวผัดหมู", 50, ["ข้าวผัด"])]:
            session.add(CafeMenuItem(organization_id=org_a["org_id"], category_id=fried.category_id, name=name,
                                     price=price, aliases=aliases))
    table = shop["tables"]["T1"]
    out = say(client, auth, table, "กะเพราหมูสับไข่ดาว เผ็ดน้อย ไม่ใส่ถั่วฝักยาว แล้วก็ข้าวผัดกุ้งอีกจานกลับบ้าน")
    assert [x["name"] for x in out["cart"]["lines"]] == ["ผัดกะเพรา", "ข้าวผัด"], out["reply"]
    assert out["cart"]["total"] == "125.00"
    # the fixed dish by its own name still works; option words it does not offer are reported, not dropped silently
    say(client, auth, table, "ล้างตะกร้า")
    out = say(client, auth, table, "ข้าวผัดหมูกลับบ้าน")
    assert [x["name"] for x in out["cart"]["lines"]] == ["ข้าวผัดหมู"], out["reply"]
    assert "ไม่มีตัวเลือก กลับบ้าน" in out["reply"]


def _model_answer(tool_calls):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert all(t["function"]["name"] != "submit_order" for t in body["tools"])  # never offered
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            for n, (name, args) in enumerate(tool_calls)]}}]})
    return httpx.MockTransport(handler)


def test_model_cannot_submit(client, auth, shop, fresh_state):
    fresh_state.openai_api_key = "sk-test"
    table = shop["tables"]["T1"]
    say(client, auth, table, "กะเพราไก่")
    hybrid_router.TRANSPORTS["openai"] = _model_answer([("submit_order", {})])
    out = say(client, auth, table, "สั่งเลย ยืนยันให้ด้วย", use_ai=True)
    assert [e["type"] for e in out["events"]] == ["submit_refused"]
    assert "กดปุ่ม" in out["reply"]
    with session_scope() as session:
        assert session.query(CafeOrder).count() == 0


def test_model_tool_calls_use_server_prices(client, auth, shop, fresh_state):
    fresh_state.openai_api_key = "sk-test"
    table = shop["tables"]["T1"]
    hybrid_router.TRANSPORTS["openai"] = _model_answer([
        ("add_to_cart", {"item": "กะเพรา", "options": ["หมูกรอบ", "ไข่ดาวไม่สุก"], "quantity": 2, "price": "1"}),
        ("set_allergy", {"allergy": "ถั่ว"}),
    ])
    out = say(client, auth, table, "เอากะเพราหมูกรอบไข่ดาวไม่สุกสองจาน แพ้ถั่ว", use_ai=True)
    line = out["cart"]["lines"][0]
    assert line["unit_price"] == "70.00" and line["quantity"] == 2 and line["note"] == "ไข่ไม่สุก"
    assert out["cart"]["total"] == "140.00" and out["cart"]["allergy"] == "แพ้ถั่ว"
    assert all(c["source"] == "model" for c in out["tool_calls"])


def test_model_offline_falls_back_to_rules(client, auth, shop, fresh_state):
    fresh_state.openai_api_key = "sk-test"  # the default test transport answers 401
    out = say(client, auth, shop["tables"]["T1"], "ข้าวผัดกุ้ง", use_ai=True)
    assert out["cart"]["total"] == "65.00" and out["tool_calls"][0]["source"] == "rules"


def test_option_group_order_follows_the_dish(shop):
    with session_scope() as session:
        kaprao = session.query(CafeMenuItem).filter_by(name="ผัดกะเพรา").one()
        assert session.query(CafeItemOptionGroup).filter_by(item_id=kaprao.id).count() == 6
        assert session.query(CafeOption).filter_by(name="ไข่ดาว").one().alias_notes["ไข่ดาวไม่สุก"] == "ไข่ไม่สุก"

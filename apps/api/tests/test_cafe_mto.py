"""Made-to-order mode: option pricing, carts, confirmation-only submit, kitchen, counter, flag isolation, tenant isolation."""
from __future__ import annotations

import pytest

from app.cafe import mto_seed
from app.db import session_scope
from tests.conftest import PASSWORD, make_org


@pytest.fixture
def mto(fresh_state):
    fresh_state.cafe_enabled = True
    fresh_state.cafe_modules = "made_to_order"
    return fresh_state


@pytest.fixture
def shop(mto, client, auth, org_a):
    with session_scope() as session:
        ids = mto_seed.seed(session, org_a["org_id"])
    return ids


def _cart(client, auth, table):
    r = client.get(f"/v1/cafe/mto/tables/{table}/cart", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def _add(client, auth, table, item, options=(), quantity=1, note="", status=200):
    r = client.post(f"/v1/cafe/mto/tables/{table}/cart/lines", headers=auth,
                    json={"item_id": item, "option_ids": list(options), "quantity": quantity, "note": note})
    assert r.status_code == status, r.text
    return r.json()


def test_price_is_dish_plus_options(client, auth, shop):
    it, op, t1 = shop["items"], shop["options"], shop["tables"]["T1"]
    cart = _add(client, auth, t1, it["ผัดกะเพรา"], [op["หมูกรอบ"], op["ไข่ดาว"], op["พิเศษ"]], quantity=2)
    line = cart["lines"][0]
    assert line["unit_price"] == "80.00"  # 50 + หมูกรอบ 10 + ไข่ดาว 10 + พิเศษ 10
    assert line["line_total"] == "160.00"
    assert [o["name"] for o in line["options"]] == ["หมูกรอบ", "ไข่ดาว", "พิเศษ"]
    cart = _add(client, auth, t1, it["ข้าวผัด"], [op["กุ้ง"], op["กลับบ้าน"]])
    assert cart["total"] == "225.00"  # 160 + ข้าวผัดกุ้ง 65 (ธรรมดา is the size default, 0 baht)
    assert cart["confirm_token"]
    # the same dish with the same options adds to the quantity
    cart = _add(client, auth, t1, it["ข้าวผัด"], [op["กุ้ง"], op["กลับบ้าน"]])
    assert len(cart["lines"]) == 2 and cart["lines"][1]["quantity"] == 2


def test_required_choice_one_per_group_and_options_must_belong(client, auth, shop):
    it, op, t1 = shop["items"], shop["options"], shop["tables"]["T1"]
    r = _add(client, auth, t1, it["ผัดกะเพรา"], [], status=422)
    assert r["error"]["code"] == "OPTION_REQUIRED" and r["error"]["details"]["group"] == "เนื้อสัตว์"
    r = _add(client, auth, t1, it["ผัดกะเพรา"], [op["หมูสับ"], op["ไก่"]], status=422)
    assert r["error"]["code"] == "ONE_OPTION_ONLY"
    r = _add(client, auth, t1, it["ข้าวไข่เจียว"], [op["กุ้ง"]], status=422)
    assert r["error"]["code"] == "OPTION_NOT_ALLOWED"
    # several "without" options are fine
    cart = _add(client, auth, t1, it["ผัดกะเพรา"], [op["หมูสับ"], op["ไม่ใส่ผัก"], op["ไม่ใส่ผงชูรส"]])
    assert cart["lines"][0]["unit_price"] == "50.00"


def test_sold_out_dish_and_option(client, auth, shop):
    it, op, t1 = shop["items"], shop["options"], shop["tables"]["T1"]
    _add(client, auth, t1, it["ผัดพริกแกง"], [op["ไก่"]])
    assert client.patch(f"/v1/cafe/mto/items/{it['ผัดพริกแกง']}", json={"available": False}, headers=auth).status_code == 200
    r = _add(client, auth, t1, it["ผัดพริกแกง"], [op["ไก่"]], status=409)
    assert r["error"]["code"] == "ITEM_UNAVAILABLE"
    cart = _cart(client, auth, t1)  # the line added before it sold out is flagged and blocks the order
    assert cart["lines"][0]["error"] == "ITEM_UNAVAILABLE" and cart["confirm_token"] is None
    client.patch(f"/v1/cafe/mto/options/{op['กุ้ง']}", json={"available": False}, headers=auth)
    r = _add(client, auth, t1, it["ข้าวผัด"], [op["กุ้ง"]], status=409)
    assert r["error"]["code"] == "OPTION_UNAVAILABLE"
    # the menu still lists the sold-out dish, marked as not orderable
    menu = client.get("/v1/cafe/mto/menu", headers=auth).json()
    dish = next(i for i in menu["items"] if i["name"] == "ผัดพริกแกง")
    assert dish["available"] is False and dish["orderable"] is False


def test_submit_needs_the_customers_confirmation(client, auth, shop):
    it, op, t1 = shop["items"], shop["options"], shop["tables"]["T1"]
    cart = _add(client, auth, t1, it["ผัดกะเพรา"], [op["หมูสับ"]])
    url = f"/v1/cafe/mto/tables/{t1}/cart/submit"
    r = client.post(url, json={}, headers=auth)
    assert r.status_code == 422 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    r = client.post(url, json={"confirm_token": "made-up"}, headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_CHANGED"
    old = cart["confirm_token"]
    _add(client, auth, t1, it["โค้ก"])  # the cart changed after it was shown
    r = client.post(url, json={"confirm_token": old}, headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_CHANGED"
    # a price change after the cart was shown also needs a new look
    cart = _cart(client, auth, t1)
    client.patch(f"/v1/cafe/mto/items/{it['โค้ก']}", json={"price": "22"}, headers=auth)
    r = client.post(url, json={"confirm_token": cart["confirm_token"]}, headers=auth)
    assert r.status_code == 409
    with session_scope() as session:
        from app.cafe.models import CafeOrder

        assert session.query(CafeOrder).count() == 0


def test_confirmed_order_reaches_kitchen_with_options_note_and_allergy(client, auth, shop):
    it, op, t1 = shop["items"], shop["options"], shop["tables"]["T1"]
    _add(client, auth, t1, it["ผัดกะเพรา"], [op["หมูสับ"], op["ไข่ดาว"], op["เผ็ดน้อย"], op["ไม่ใส่ถั่ว"]], note="ไข่ไม่สุก")
    _add(client, auth, t1, it["ข้าวผัด"], [op["กุ้ง"], op["กลับบ้าน"]])
    r = client.put(f"/v1/cafe/mto/tables/{t1}/cart/allergy", json={"allergy": "แพ้กุ้ง"}, headers=auth)
    cart = r.json()
    assert cart["allergy"] == "แพ้กุ้ง" and cart["total"] == "125.00"
    headers = {**auth, "Idempotency-Key": "mto-test-1"}
    r = client.post(f"/v1/cafe/mto/tables/{t1}/cart/submit", json={"confirm_token": cart["confirm_token"]}, headers=headers)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["total"] == "125.00" and order["via"] == "table" and order["allergy"] == "แพ้กุ้ง"
    again = client.post(f"/v1/cafe/mto/tables/{t1}/cart/submit", json={"confirm_token": cart["confirm_token"]}, headers=headers)
    assert again.json()["id"] == order["id"]  # a retried tap does not order twice
    assert _cart(client, auth, t1)["lines"] == []  # the cart is emptied with the order
    kitchen = client.get("/v1/cafe/mto/orders", headers=auth).json()["items"]
    assert len(kitchen) == 1
    k = kitchen[0]
    assert k["allergy"] == "แพ้กุ้ง" and k["seat_label"] == "T1"
    kaprao = next(x for x in k["lines"] if x["name"] == "ผัดกะเพรา")
    assert [o["name"] for o in kaprao["options"]] == ["หมูสับ", "ไข่ดาว", "ธรรมดา", "เผ็ดน้อย", "ไม่ใส่ถั่ว"] and kaprao["note"] == "ไข่ไม่สุก"
    # kitchen statuses: received -> cooking -> done; then the counter takes cash
    oid = k["id"]
    assert client.post(f"/v1/cafe/mto/orders/{oid}/status", json={"status": "preparing"}, headers=auth).json()["status"] == "preparing"
    assert client.post(f"/v1/cafe/mto/orders/{oid}/status", json={"status": "delivered"}, headers=auth).json()["status"] == "delivered"
    assert client.get("/v1/cafe/mto/orders", headers=auth).json()["items"] == []
    paid = client.post(f"/v1/cafe/mto/orders/{oid}/paid", json={"method": "promptpay"}, headers=auth).json()
    assert paid["payment_status"] == "paid" and paid["payment_method"] == "promptpay"
    summary = client.get("/v1/cafe/mto/summary", headers=auth).json()
    assert summary["orders"] == 1 and summary["sales"] == "125.00" and summary["by_method"] == {"promptpay": "125.00"}
    assert {x["name"] for x in summary["top_items"]} == {"ผัดกะเพรา", "ข้าวผัด"}


def test_flag_off_and_other_modules_untouched(client, auth, fresh_state, org_a):
    fresh_state.cafe_enabled = True
    fresh_state.cafe_modules = "orders"
    r = client.get("/v1/cafe/mto/menu", headers=auth)
    assert r.status_code == 404 and r.json()["error"]["code"] == "FEATURE_DISABLED"
    assert client.get("/v1/cafe/menu", headers=auth).status_code == 200
    assert client.get("/v1/cafe/features", headers=auth).json()["modules"]["made_to_order"] is False


def test_staff_can_switch_dishes_but_not_prices(client, auth, shop, org_a):
    from app.models import Membership, User
    from app.security import hash_password

    with session_scope() as session:
        user = User(email="cook@example.com", full_name="Cook", password_hash=hash_password(PASSWORD))
        session.add(user)
        session.flush()
        session.add(Membership(organization_id=org_a["org_id"], user_id=user.id, role="member"))
    token = client.post("/v1/auth/login", json={"email": "cook@example.com", "password": PASSWORD}).json()["access_token"]
    cook = {"Authorization": f"Bearer {token}"}
    dish = shop["items"]["ผัดคะน้า"]
    assert client.patch(f"/v1/cafe/mto/items/{dish}", json={"available": False}, headers=cook).status_code == 200
    assert client.patch(f"/v1/cafe/mto/items/{dish}", json={"price": "1"}, headers=cook).status_code == 403
    assert client.put("/v1/cafe/mto/settings", json={"promptpay_qr": ""}, headers=cook).status_code == 403


def test_tenant_isolation(client, auth, shop):
    other = make_org("Org B", "owner-b@example.com")
    with session_scope() as session:
        mto_seed.seed(session, other["org_id"])
    token = client.post("/v1/auth/login", json={"email": other["email"], "password": PASSWORD}).json()["access_token"]
    b = {"Authorization": f"Bearer {token}"}
    t1 = shop["tables"]["T1"]
    assert client.get(f"/v1/cafe/mto/tables/{t1}/cart", headers=b).status_code == 404
    # B's cart cannot take A's dishes
    b_table = client.get("/v1/cafe/mto/tables", headers=b).json()["items"][0]["id"]
    r = client.post(f"/v1/cafe/mto/tables/{b_table}/cart/lines", json={"item_id": shop["items"]["โค้ก"]}, headers=b)
    assert r.status_code == 422 and r.json()["error"]["code"] == "ITEM_NOT_FOUND"
    assert client.patch(f"/v1/cafe/mto/items/{shop['items']['โค้ก']}", json={"available": False}, headers=b).status_code == 404


def test_promptpay_qr_settings(client, auth, shop):
    bad = client.put("/v1/cafe/mto/settings", json={"promptpay_qr": "javascript:alert(1)"}, headers=auth)
    assert bad.status_code == 422
    qr = "data:image/png;base64,iVBORw0KGgo="
    ok = client.put("/v1/cafe/mto/settings", json={"promptpay_name": "ร้านป้าแดง", "promptpay_qr": qr}, headers=auth)
    assert ok.status_code == 200
    assert client.get("/v1/cafe/mto/settings", headers=auth).json() == {"promptpay_name": "ร้านป้าแดง", "promptpay_qr": qr}


def test_seed_twice_adds_nothing(shop, org_a):
    with session_scope() as session:
        again = mto_seed.seed(session, org_a["org_id"])
    assert again["created"] == 0 and len(again["items"]) == 15

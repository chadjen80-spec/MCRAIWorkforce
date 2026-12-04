"""Mira for made-to-order: a spoken request becomes cart tool calls, run against the menu, answered from the results.

Tools: search_menu, add_to_cart, update_cart, remove_from_cart, read_cart, set_allergy. There is no submit tool: an
order is placed only by the Confirm button (mto.submit with the cart's confirmation token). A model that asks for
"submit_order" anyway is refused and nothing is ordered.

Rules for every answer:
- Prices and totals come from the server's pricing of the cart, never from the model.
- A choice that was not said (meat for กะเพรา) or two choices for one ("หมูสับไก่") is asked back, never guessed. The
  dish waits in the cart's `pending` queue until the customer answers.
- After any change Mira reads back the whole cart with its total before asking for the tap.
- An allergy is recorded on the order and the kitchen is told; Mira never says a dish is safe.
- A sold-out dish or option is said to be sold out, with dishes or choices that are available instead.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.cafe import flags, food_assistant, mto, service
from app.cafe.api import staff
from app.cafe.models import CafeCart, CafeMenuItem, CafeSeat
from app.cafe.mto_parser import Dish, MenuIndex, Parsed, norm, parse
from app.db import get_db
from app.deps import Principal
from app.providers.config import resolve_openai
from app.services import router as hybrid_router

router = APIRouter(prefix="/v1/cafe/mto", tags=["smart-cafe-made-to-order"], dependencies=[Depends(flags.module_dep("made_to_order"))])

_STR = {"type": "string"}
TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "search_menu", "description": "Find dishes by name or spoken name; with no query, list the menu.",
        "parameters": {"type": "object", "additionalProperties": False, "properties": {"query": _STR}}}},
    {"type": "function", "function": {
        "name": "add_to_cart", "description": "Add one dish with its options (meat, egg, size, spice, without, eat here/take away).",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["item"], "properties": {
            "item": {"type": "string", "description": "Dish as said"}, "options": {"type": "array", "items": _STR},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 20}, "note": _STR}}}},
    {"type": "function", "function": {
        "name": "update_cart", "description": "Change a dish already in the cart: other options, quantity or note.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["item"], "properties": {
            "item": _STR, "options": {"type": "array", "items": _STR}, "quantity": {"type": "integer", "minimum": 1, "maximum": 20},
            "note": _STR}}}},
    {"type": "function", "function": {
        "name": "remove_from_cart", "description": "Take a dish out of the cart.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["item"], "properties": {
            "item": _STR, "quantity": {"type": "integer", "minimum": 1, "maximum": 20}}}}},
    {"type": "function", "function": {
        "name": "read_cart", "description": "Read back the cart with prices and the total.",
        "parameters": {"type": "object", "additionalProperties": False, "properties": {}}}},
    {"type": "function", "function": {
        "name": "set_allergy", "description": "Record what the customer said they are allergic to.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["allergy"], "properties": {"allergy": _STR}}}},
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
REFUSED_TOOLS = {"submit_order", "place_order", "confirm_order"}


@dataclass
class Call:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    source: Literal["rules", "model"] = "rules"


@dataclass
class Turn:
    session: Session
    seat: CafeSeat
    cart: CafeCart
    menu: mto.Menu
    index: MenuIndex
    lang: str
    events: list[dict[str, Any]] = field(default_factory=list)
    changed: bool = False


def build_index(menu: mto.Menu) -> MenuIndex:
    return MenuIndex(list(menu.items.values()), menu.groups, list(menu.options.values()), menu.item_groups)


# ---- planning: rules -------------------------------------------------------------------------------------------
def _queue(cart: CafeCart) -> list[dict[str, Any]]:
    return list((cart.pending or {}).get("queue", []))


def _dish_args(d: Dish) -> dict[str, Any]:
    return {"item_id": str(d.item.id), "option_ids": [str(o.id) for o in d.options], "quantity": d.quantity,
            "quantity_said": d.quantity_said, "note": " ".join(dict.fromkeys(d.notes)), "options": d.unplaced}


def plan_rules(parsed: Parsed, cart: CafeCart) -> list[Call]:
    calls: list[Call] = []
    if parsed.allergy:
        calls.append(Call("set_allergy", {"allergy": parsed.allergy}))
    if parsed.action == "add" and not parsed.dishes:
        queue = _queue(cart)
        if parsed.loose_options and queue:  # the answer to Mira's question about the first waiting dish
            first = queue[0]
            note = " ".join(x for x in [first.get("note", ""), *parsed.loose_notes] if x)
            calls.append(Call("add_to_cart", {"item_id": first["item_id"], "quantity": first["quantity"], "note": note, "from_pending": True,
                                              "option_ids": [*first.get("option_ids", []), *(str(o.id) for o in parsed.loose_options)]}))
        else:
            calls.append(Call("_which_dish", {"options": [o.name for o in parsed.loose_options]}))
        return calls
    for d in parsed.dishes:
        if parsed.action == "search":
            calls.append(Call("search_menu", {"item_id": str(d.item.id), "option_ids": [str(o.id) for o in d.options]}))
        elif d.remove:
            calls.append(Call("remove_from_cart", {"item_id": str(d.item.id), "quantity": d.quantity if d.quantity_said else None,
                                                   "option_ids": [str(o.id) for o in d.options]}))
        elif d.update:
            calls.append(Call("update_cart", _dish_args(d)))
        else:
            calls.append(Call("add_to_cart", _dish_args(d)))
    if not parsed.dishes and not (parsed.allergy and parsed.action == "none"):
        calls.append(Call({"read": "read_cart", "clear": "_clear", "submit": "submit_order", "search": "search_menu",
                           "none": "_not_understood", "remove": "_not_understood", "update": "_not_understood",
                           "add": "_not_understood"}[parsed.action], {}))
    return calls


# ---- planning: a model with function calling (optional) ----------------------------------------------------------
SYSTEM = (
    "You are Mira, taking orders at a Thai made-to-order restaurant. Turn the customer's words into tool calls, one per dish, "
    "with dish and option names exactly as the customer said them. Never invent a dish, an option or a price, and never fill "
    "in a choice the customer did not say. If they mention an allergy, call set_allergy. You cannot place the order: the "
    "customer presses Confirm on the screen. If the message is not about the order, answer NONE."
)


def plan_model(turn: Turn, text: str) -> list[Call] | None | Literal["unavailable"]:
    cfg = resolve_openai(turn.session, turn.seat.organization_id)
    if cfg is None:
        return "unavailable"
    import httpx

    waiting = _queue(turn.cart)
    context = f"Cart: {cart_sentence(turn, 'en') or 'empty'}." + (
        f" Mira just asked which {turn.menu.groups[uuid.UUID(waiting[0]['group_id'])].name} for "
        f"{turn.menu.items[uuid.UUID(waiting[0]['item_id'])].name}." if waiting and waiting[0].get("group_id") else "")
    try:
        with httpx.Client(base_url=cfg.base_url, headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=20,
                          transport=hybrid_router.TRANSPORTS.get("openai")) as http:
            resp = http.post("/chat/completions", json={
                "model": cfg.model, "temperature": 0, "tools": TOOLS, "tool_choice": "auto",
                "messages": [{"role": "system", "content": SYSTEM + " " + context}, {"role": "user", "content": text[:2000]}]})
        if resp.status_code != 200:
            return "unavailable"
        calls = resp.json()["choices"][0]["message"].get("tool_calls") or []
        if not calls:
            return None
        out = []
        for c in calls[:12]:
            name = c["function"]["name"]
            args = json.loads(c["function"].get("arguments") or "{}")
            if not isinstance(args, dict):
                return "unavailable"
            if name in REFUSED_TOOLS:
                out.append(Call("submit_order", {}, "model"))
            elif name in TOOL_NAMES:
                out.append(Call(name, args, "model"))
        return out or None
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
        return "unavailable"


# ---- running the tools -------------------------------------------------------------------------------------------
def _resolve_item(turn: Turn, args: dict[str, Any]) -> CafeMenuItem | None:
    if args.get("item_id"):
        try:
            return turn.menu.items.get(uuid.UUID(str(args["item_id"])))
        except ValueError:
            return None
    spoken = str(args.get("item", ""))
    found = parse(spoken, turn.index).dishes
    return found[0].item if found else None


def _resolve_options(turn: Turn, item: CafeMenuItem, args: dict[str, Any]) -> tuple[list[uuid.UUID], list[str], list[str]]:
    """(option ids, kitchen notes, names not offered for this dish)."""
    ids: list[uuid.UUID] = []
    for v in args.get("option_ids") or []:
        try:
            ids.append(uuid.UUID(str(v)))
        except ValueError:
            continue
    notes: list[str] = []
    unknown: list[str] = []
    offered = turn.index.options_for(item)
    for spoken in args.get("options") or []:
        key = norm(str(spoken))
        hit = next(((o, note) for name, o, note in offered if name == key), None) or \
            next(((o, note) for name, o, note in offered if name and name in key), None)
        if hit is None:
            unknown.append(str(spoken)[:40])
            continue
        ids.append(hit[0].id)
        if hit[1] and hit[1] != hit[0].name:
            notes.append(hit[1])
    return list(dict.fromkeys(ids)), notes, unknown


def _choices(turn: Turn, group_id: uuid.UUID, among: list[uuid.UUID] | None = None) -> list[dict[str, Any]]:
    return [{"id": str(o.id), "name": o.name, "price_delta": mto.money(o.price_delta)} for o in turn.menu.group_options(group_id)
            if o.available and (among is None or o.id in among)]


def _similar(turn: Turn, item: CafeMenuItem) -> list[dict[str, Any]]:
    """Available dishes in the same category, those sharing more option groups first (กะเพรา -> พริกแกง, พริกเผา)."""
    mine = set(turn.menu.item_groups.get(item.id, []))
    pool = [i for i in turn.menu.items.values() if i.id != item.id and turn.menu.orderable(i) and i.category_id == item.category_id]
    pool.sort(key=lambda i: (-len(mine & set(turn.menu.item_groups.get(i.id, []))), abs(i.price - item.price), i.sort, i.name))
    return [{"id": str(i.id), "name": i.name, "price": mto.money(i.price)} for i in pool[:3]]


def _wait(turn: Turn, entry: dict[str, Any], from_pending: bool) -> None:
    queue = _queue(turn.cart)
    if from_pending and queue:
        queue[0] = entry
    else:
        queue.append(entry)
    turn.cart.pending = {"queue": queue[:10]}
    turn.changed = True


def _drop_first_pending(turn: Turn) -> None:
    queue = _queue(turn.cart)[1:]
    turn.cart.pending = {"queue": queue} if queue else None


def tool_add(turn: Turn, args: dict[str, Any]) -> None:
    from_pending = bool(args.get("from_pending"))
    item = _resolve_item(turn, args)
    if item is None:
        turn.events.append({"type": "not_found", "what": str(args.get("item", ""))[:40]})
        return
    if not turn.menu.orderable(item):
        if from_pending:
            _drop_first_pending(turn)
        turn.events.append({"type": "unavailable", "item": item.name, "suggest": _similar(turn, item)})
        return
    option_ids, notes, unknown = _resolve_options(turn, item, args)
    if unknown:
        turn.events.append({"type": "option_not_offered", "item": item.name, "options": unknown})
    quantity = max(1, min(int(args.get("quantity") or 1), mto.MAX_QTY))
    note = " ".join(x for x in [str(args.get("note") or "").strip(), *notes] if x)[:120]
    try:
        p = mto.add_line(turn.menu, turn.cart, item.id, option_ids, quantity, note)
    except mto.OrderError as exc:
        group_id = exc.details.get("group_id")
        if exc.code in ("OPTION_REQUIRED", "ONE_OPTION_ONLY", "OPTION_UNAVAILABLE") and group_id:
            gid = uuid.UUID(group_id)
            said = [o for o in option_ids if (opt := turn.menu.options.get(o)) and opt.group_id == gid]
            keep = [str(o) for o in option_ids if o not in said]
            if exc.code == "OPTION_UNAVAILABLE":
                turn.events.append({"type": "option_unavailable", "item": item.name, "option": exc.details.get("option", "")})
            among = said if exc.code == "ONE_OPTION_ONLY" else None
            _wait(turn, {"item_id": str(item.id), "quantity": quantity, "option_ids": keep, "note": note, "group_id": group_id,
                         "choices": _choices(turn, gid, among)}, from_pending)
            turn.events.append({"type": "ask", "item": item.name, "group": turn.menu.groups[gid].name, "choices": _choices(turn, gid, among)})
            return
        turn.events.append({"type": "error", "code": exc.code, "item": item.name})
        return
    if from_pending:
        _drop_first_pending(turn)
    turn.changed = True
    turn.events.append({"type": "added", "item": item.name, "quantity": quantity, "options": [o["name"] for o in p.options]})


def _lines_of(turn: Turn, item: CafeMenuItem, option_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    want = {str(o) for o in option_ids}
    return [x for x in turn.cart.lines or [] if x["item_id"] == str(item.id) and want <= set(x.get("option_ids", []))]


def tool_remove(turn: Turn, args: dict[str, Any]) -> None:
    item = _resolve_item(turn, args)
    if item is None:
        turn.events.append({"type": "not_found", "what": str(args.get("item", ""))[:40]})
        return
    option_ids, _, _ = _resolve_options(turn, item, args)
    lines = _lines_of(turn, item, option_ids)
    queue = _queue(turn.cart)
    waiting = [x for x in queue if x["item_id"] != str(item.id)]
    if len(waiting) != len(queue):  # a dish Mira was still asking about
        turn.cart.pending = {"queue": waiting} if waiting else None
        turn.changed = True
        if not lines:
            turn.events.append({"type": "removed", "item": item.name})
            return
    if not lines:
        turn.events.append({"type": "not_in_cart", "item": item.name})
        return
    qty = args.get("quantity")
    if isinstance(qty, int) and len(lines) == 1 and lines[0]["quantity"] > qty:
        mto.update_line(turn.menu, turn.cart, lines[0]["id"], quantity=lines[0]["quantity"] - qty)
    else:
        for line in lines:
            mto.remove_line(turn.cart, line["id"])
    turn.changed = True
    turn.events.append({"type": "removed", "item": item.name})


def tool_update(turn: Turn, args: dict[str, Any]) -> None:
    item = _resolve_item(turn, args)
    if item is None:
        turn.events.append({"type": "not_found", "what": str(args.get("item", ""))[:40]})
        return
    lines = _lines_of(turn, item, [])
    if not lines:  # "เปลี่ยนกะเพราเป็นไข่เจียว" with no กะเพรา yet: treat it as an order for one
        tool_add(turn, args)
        return
    line = lines[-1]
    option_ids, notes, unknown = _resolve_options(turn, item, args)
    if unknown:
        turn.events.append({"type": "option_not_offered", "item": item.name, "options": unknown})
    current = [uuid.UUID(x) for x in line.get("option_ids", [])]
    new_groups = {turn.menu.options[o].group_id for o in option_ids if o in turn.menu.options
                  and not turn.menu.groups[turn.menu.options[o].group_id].multi}
    merged = [o for o in current if o in turn.menu.options and turn.menu.options[o].group_id not in new_groups] + option_ids
    note = " ".join(x for x in [line.get("note", ""), str(args.get("note") or "").strip(), *notes] if x)[:120]
    quantity = args.get("quantity") if (args.get("quantity_said", True) and isinstance(args.get("quantity"), int)) else None
    try:
        mto.update_line(turn.menu, turn.cart, line["id"], quantity=quantity, option_ids=list(dict.fromkeys(merged)), note=note)
    except mto.OrderError as exc:
        if exc.code == "OPTION_UNAVAILABLE":
            turn.events.append({"type": "option_unavailable", "item": item.name, "option": exc.details.get("option", "")})
        else:
            turn.events.append({"type": "error", "code": exc.code, "item": item.name})
        return
    turn.changed = True
    turn.events.append({"type": "updated", "item": item.name})


def tool_search(turn: Turn, args: dict[str, Any]) -> None:
    query = str(args.get("query") or "").strip()
    if args.get("item_id") and (item := _resolve_item(turn, args)) is not None:
        option_ids, _, _ = _resolve_options(turn, item, args)
        try:  # "ข้าวผัดกุ้งเท่าไหร่": the price with the options said, worked out by the server
            p = mto.price_line(turn.menu, item.id, option_ids, 1)
            name = " ".join([item.name, *(o["name"] for o in p.options if not o.get("default"))])
            price, starting = mto.money(p.unit_price), False
        except mto.OrderError:
            name, price, starting = item.name, mto.money(item.price), True
        turn.events.append({"type": "menu", "query": item.name, "items": [
            {"id": str(item.id), "name": name, "price": price, "available": turn.menu.orderable(item), "from": starting}]})
        return
    if query:
        hits = [d.item for d in parse(query, turn.index).dishes] or [
            i for i in turn.menu.shown_items() if norm(query) in norm(i.name)]
    else:
        hits = [i for i in turn.menu.shown_items() if turn.menu.orderable(i)][:8]
    turn.events.append({"type": "menu", "query": query, "items": [
        {"id": str(i.id), "name": i.name, "price": mto.money(i.price), "available": turn.menu.orderable(i)} for i in hits[:8]]})


def tool_allergy(turn: Turn, args: dict[str, Any]) -> None:
    said = str(args.get("allergy") or "").strip()[:200]
    if not said:
        return
    if not said.startswith("แพ้") and turn.lang == "th":
        said = f"แพ้{said}"
    current = turn.cart.allergy or ""
    if said not in current:
        turn.cart.allergy = (f"{current}, {said}" if current else said)[:200]
        mto._bump(turn.cart)
        turn.changed = True
    turn.events.append({"type": "allergy", "allergy": turn.cart.allergy})


def run(turn: Turn, calls: list[Call]) -> None:
    for call in calls:
        if call.name == "add_to_cart":
            tool_add(turn, call.args)
        elif call.name == "remove_from_cart":
            tool_remove(turn, call.args)
        elif call.name == "update_cart":
            tool_update(turn, call.args)
        elif call.name == "search_menu":
            tool_search(turn, call.args)
        elif call.name == "set_allergy":
            tool_allergy(turn, call.args)
        elif call.name == "read_cart":
            turn.events.append({"type": "read"})
        elif call.name == "_clear":
            mto.clear_cart(turn.cart)
            turn.changed = True
            turn.events.append({"type": "cleared"})
        elif call.name in REFUSED_TOOLS:
            # Mira never orders: only the customer's tap on Confirm does (with the cart's confirmation token)
            turn.events.append({"type": "submit_refused"})
        elif call.name == "_which_dish":
            turn.events.append({"type": "which_dish", "options": call.args.get("options", [])})
        else:
            turn.events.append({"type": "not_understood"})


# ---- replies (templates filled from results) -----------------------------------------------------------------------
def _t(lang: str, th: str, en: str) -> str:
    return th if lang == "th" else en


def _b(amount: str) -> str:
    return food_assistant.baht(amount)


def line_sentence(line: dict[str, Any], lang: str) -> str:
    opts = [o["name"] for o in line.get("options", []) if not o.get("default")]
    note = f" ({line['note']})" if line.get("note") else ""
    unit = _t(lang, "บาท", "THB")
    price = f" {_b(line['line_total'])} {unit}" if line.get("line_total") else _t(lang, " (สั่งไม่ได้แล้ว)", " (can no longer be ordered)")
    return f"{line['name']}{(' ' + ' '.join(opts)) if opts else ''}{note} x{line['quantity']}{price}"


def cart_sentence(turn: Turn, lang: str) -> str:
    pc = mto.price_cart(turn.menu, turn.cart)
    if not pc.lines:
        return ""
    total = _b(mto.money(pc.total))
    return "; ".join(line_sentence(x, lang) for x in pc.lines) + _t(lang, f" รวม {total} บาท", f", total {total} THB")


def _choice_text(choices: list[dict[str, Any]], lang: str) -> str:
    return ", ".join(c["name"] + (f" (+{_b(c['price_delta'])})" if c["price_delta"] != "0.00" else "") for c in choices)


def compose(turn: Turn) -> str:
    lang = turn.lang
    out: list[str] = []
    for e in turn.events:
        kind = e["type"]
        if kind == "unavailable":
            alt = ", ".join(f"{s['name']} {_b(s['price'])} {_t(lang, 'บาท', 'THB')}" for s in e["suggest"])
            out.append(_t(lang, f"ขออภัยค่ะ ตอนนี้{e['item']}หมด" + (f" มี{alt}แทนได้ค่ะ" if alt else ""),
                          f"Sorry, {e['item']} is sold out." + (f" You could have {alt} instead." if alt else "")))
        elif kind == "option_unavailable":
            out.append(_t(lang, f"ตอนนี้{e['option']}หมดค่ะ", f"{e['option']} is sold out right now."))
        elif kind == "option_not_offered":
            out.append(_t(lang, f"{e['item']}ไม่มีตัวเลือก {', '.join(e['options'])} ค่ะ", f"{e['item']} doesn't come with {', '.join(e['options'])}."))
        elif kind == "removed":
            out.append(_t(lang, f"เอา{e['item']}ออกแล้วค่ะ", f"Removed {e['item']}."))
        elif kind == "not_in_cart":
            out.append(_t(lang, f"ในตะกร้ายังไม่มี{e['item']}ค่ะ", f"There's no {e['item']} in the cart."))
        elif kind == "not_found":
            out.append(_t(lang, "ไม่พบเมนูนี้ในร้านค่ะ", "That dish isn't on the menu."))
        elif kind == "allergy":
            out.append(_t(lang, f"บันทึก \"{e['allergy']}\" ไว้ในออเดอร์แล้วค่ะ จะแจ้งพนักงานและครัวให้ตรวจสอบ "
                                "Mira ยืนยันไม่ได้ว่าเมนูไหนปลอดภัย กรุณาสอบถามพนักงานด้วยนะคะ",
                          f"I've noted \"{e['allergy']}\" on the order and will tell the staff and kitchen. "
                          "I can't confirm that any dish is safe, so please check with the staff."))
        elif kind == "submit_refused":
            out.append(_t(lang, "Mira สั่งแทนไม่ได้ค่ะ ถ้ารายการถูกต้อง กดปุ่ม \"ยืนยันสั่งอาหาร\" บนหน้าจอได้เลยค่ะ",
                          "I can't place the order for you. If it's right, press \"Confirm order\" on the screen."))
        elif kind == "menu":
            if e["items"]:
                sold_out = _t(lang, " (หมด)", " (sold out)")
                listed = ", ".join(f"{i['name']} {_t(lang, 'เริ่มต้น ', 'from ') if i.get('from') else ''}{_b(i['price'])} "
                                   f"{_t(lang, 'บาท', 'THB')}" + ("" if i["available"] else sold_out)
                                   for i in e["items"])
                out.append(_t(lang, f"มี {listed} ค่ะ", f"We have {listed}."))
            else:
                out.append(_t(lang, "ไม่พบเมนูนี้ในร้านค่ะ", "That dish isn't on the menu."))
        elif kind == "cleared":
            out.append(_t(lang, "ล้างตะกร้าแล้วค่ะ", "The cart is empty now."))
        elif kind == "which_dish":
            opts = ", ".join(e["options"])
            out.append(_t(lang, f"{opts} สำหรับเมนูไหนคะ" if opts else "ขอโทษค่ะ Mira ฟังไม่ชัด",
                          f"Which dish is {opts} for?" if opts else "Sorry, I didn't catch that."))
        elif kind == "not_understood":
            out.append(_t(lang, "ขอโทษค่ะ Mira ฟังไม่ชัด ลองพูดชื่อเมนูอีกครั้ง หรือแตะเลือกจากเมนูบนจอได้เลยค่ะ",
                          "Sorry, I didn't catch that. Say the dish again, or tap it on the menu."))
        elif kind == "error":
            out.append(_t(lang, f"เพิ่ม{e['item']}ไม่ได้ค่ะ", f"I couldn't add {e['item']}."))
    summary = cart_sentence(turn, lang)
    shows_cart = turn.changed or any(e["type"] in ("read", "submit_refused") for e in turn.events)
    if summary and shows_cart:
        out.append(_t(lang, f"ตอนนี้มี {summary}", f"Your order: {summary}."))
    elif shows_cart and not summary and any(e["type"] == "read" for e in turn.events):
        out.append(_t(lang, "ตะกร้ายังว่างอยู่ค่ะ", "The cart is empty."))
    queue = _queue(turn.cart)
    if queue:
        first = queue[0]
        item = turn.menu.items.get(uuid.UUID(first["item_id"]))
        group = turn.menu.groups.get(uuid.UUID(first["group_id"])) if first.get("group_id") else None
        if item and group:
            choices = _choice_text(first.get("choices") or _choices(turn, group.id), lang)
            out.append(_t(lang, f"{item.name} ต้องการ{group.name}แบบไหนคะ มี {choices}", f"Which {group.name} for {item.name}? {choices}"))
    elif summary and turn.changed:
        out.append(_t(lang, "ถ้าถูกต้อง กดปุ่มยืนยันได้เลยค่ะ", "If that's right, press Confirm."))
    return " ".join(out).strip()


# ---- endpoint ---------------------------------------------------------------------------------------------------
class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)
    language: Literal["th", "en"] = "th"
    use_ai: bool = False


def converse(session: Session, seat: CafeSeat, text: str, lang: str = "th", use_ai: bool = False) -> dict[str, Any]:
    menu = mto.load_menu(session, seat.organization_id)
    cart = mto.get_cart(session, seat)
    turn = Turn(session, seat, cart, menu, build_index(menu), lang)
    parsed = parse(text, turn.index)
    calls: list[Call] = []
    if use_ai:
        planned = plan_model(turn, text)
        calls = planned if isinstance(planned, list) else []
    if not calls:
        calls = plan_rules(parsed, cart)
    run(turn, calls)
    reply = compose(turn)
    service.audit(session, seat.organization_id, "cart", cart.id, "mira.turn", "mira",
                  {"seat": seat.label, "tools": [c.name for c in calls], "events": [e["type"] for e in turn.events]})
    session.commit()
    return {"reply": reply, "events": turn.events, "tool_calls": [{"name": c.name, "arguments": c.args, "source": c.source} for c in calls],
            "cart": mto.cart_out(session, menu, cart, seat)}


@router.post("/tables/{seat_id}/assistant")
def assistant(seat_id: uuid.UUID, body: AssistantIn, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = service.find_seat(session, principal.organization.id, seat_id=seat_id)
    return converse(session, seat, body.text, body.language, body.use_ai)


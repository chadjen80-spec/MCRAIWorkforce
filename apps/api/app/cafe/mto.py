"""Made-to-order restaurant mode (module "made_to_order"): dishes with options, a cart per table, a kitchen screen.

Rules:
- Prices come only from the menu: a dish's price plus the extra price of every option chosen. The cart stores IDs and
  quantities only and is priced again on every read and when the order is placed.
- An order is placed only with the confirmation token from the cart the customer was shown. The token is tied to that
  cart version and its total, so any change (a new line, a price edit) needs a new look and a new tap. Mira has no
  way to submit: there is no submit tool, and her tool runner refuses one.
- Allergies are recorded as the customer said them and shown to the kitchen in a red bar. Nothing here decides
  whether a dish is safe.
- Every row and query is scoped to the organisation. Nothing about the customer is stored beyond the table and the order.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.cafe import flags, orders, service
from app.cafe.api import admin, staff
from app.cafe.models import (
    CafeCart,
    CafeItemOptionGroup,
    CafeMenuCategory,
    CafeMenuItem,
    CafeOption,
    CafeOptionGroup,
    CafeOrder,
    CafeOrderLine,
    CafeSeat,
    CafeShopSettings,
)
from app.config import get_settings
from app.db import get_db
from app.deps import Principal
from app.errors import AppError, conflict, not_found

router = APIRouter(prefix="/v1/cafe/mto", tags=["smart-cafe-made-to-order"], dependencies=[Depends(flags.module_dep("made_to_order"))])

TWO = Decimal("0.01")
MAX_CART_LINES = 30
MAX_QTY = 20
OrderError = orders.OrderError
money = orders.money


# ---- the menu as one snapshot ----------------------------------------------------------------------------------
@dataclass
class Menu:
    items: dict[uuid.UUID, CafeMenuItem]
    active_categories: set[uuid.UUID]
    groups: dict[uuid.UUID, CafeOptionGroup]
    options: dict[uuid.UUID, CafeOption]
    item_groups: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=dict)

    def group_options(self, group_id: uuid.UUID) -> list[CafeOption]:
        return sorted((o for o in self.options.values() if o.group_id == group_id), key=lambda o: (o.sort, o.name))

    def groups_of(self, item: CafeMenuItem) -> list[CafeOptionGroup]:
        return [self.groups[g] for g in self.item_groups.get(item.id, []) if g in self.groups]

    def orderable(self, item: CafeMenuItem) -> bool:
        return item.available and item.category_id in self.active_categories

    def shown_items(self) -> list[CafeMenuItem]:
        """Items in active categories, sold-out ones included (shown as sold out)."""
        return sorted((i for i in self.items.values() if i.category_id in self.active_categories), key=lambda i: (i.sort, i.name))


def load_menu(session: Session, org_id: uuid.UUID) -> Menu:
    items = {i.id: i for i in session.scalars(select(CafeMenuItem).where(CafeMenuItem.organization_id == org_id))}
    active = set(session.scalars(select(CafeMenuCategory.id).where(CafeMenuCategory.organization_id == org_id,
                                                                    CafeMenuCategory.active.is_(True))))
    groups = {g.id: g for g in session.scalars(select(CafeOptionGroup).where(CafeOptionGroup.organization_id == org_id))}
    opts = {o.id: o for o in session.scalars(select(CafeOption).where(CafeOption.organization_id == org_id))}
    links = session.scalars(select(CafeItemOptionGroup).where(CafeItemOptionGroup.organization_id == org_id)
                            .order_by(CafeItemOptionGroup.sort)).all()
    item_groups: dict[uuid.UUID, list[uuid.UUID]] = {}
    for link in sorted(links, key=lambda x: (x.sort, groups[x.group_id].sort if x.group_id in groups else 0)):
        item_groups.setdefault(link.item_id, []).append(link.group_id)
    return Menu(items, active, groups, opts, item_groups)


# ---- pricing -------------------------------------------------------------------------------------------------
def price_line(menu: Menu, item_id: uuid.UUID, option_ids: list[uuid.UUID], quantity: int, note: str = "") -> orders.PricedLine:
    """One dish with its options, priced from the menu. Raises OrderError when it cannot be ordered as asked."""
    item = menu.items.get(item_id)
    if item is None:
        raise OrderError("ITEM_NOT_FOUND", "That dish is not on the menu", 422, {"item_id": str(item_id)})
    if not menu.orderable(item):
        raise OrderError("ITEM_UNAVAILABLE", f"{item.name} is not available right now", 409, {"item": item.name, "item_id": str(item.id)})
    if not 1 <= quantity <= MAX_QTY:
        raise OrderError("QUANTITY_TOO_HIGH", f"1 to {MAX_QTY} of {item.name} per line", 422, {"item": item.name})
    offered = menu.groups_of(item)
    offered_ids = {g.id for g in offered}
    chosen: dict[uuid.UUID, list[CafeOption]] = {}
    for oid in dict.fromkeys(option_ids):  # de-duplicated, order kept
        opt = menu.options.get(oid)
        if opt is None or opt.group_id not in offered_ids:
            raise OrderError("OPTION_NOT_ALLOWED", f"That option is not offered for {item.name}", 422, {"item": item.name, "option_id": str(oid)})
        if not opt.available:
            raise OrderError("OPTION_UNAVAILABLE", f"{opt.name} is not available right now", 409,
                             {"item": item.name, "option": opt.name, "group_id": str(opt.group_id)})
        chosen.setdefault(opt.group_id, []).append(opt)
    picked: list[CafeOption] = []
    for g in offered:
        sel = chosen.get(g.id, [])
        if not g.multi and len(sel) > 1:
            raise OrderError("ONE_OPTION_ONLY", f"Choose one {g.name} for {item.name}", 422,
                             {"item": item.name, "group": g.name, "group_id": str(g.id)})
        if not sel and g.required:
            default = next((o for o in menu.group_options(g.id) if o.is_default and o.available), None)
            if default is None:
                raise OrderError("OPTION_REQUIRED", f"Choose {g.name} for {item.name}", 422,
                                 {"item": item.name, "group": g.name, "group_id": str(g.id)})
            sel = [default]
        picked.extend(sorted(sel, key=lambda o: (o.sort, o.name)))
    unit = (item.price + sum((o.price_delta for o in picked), Decimal("0"))).quantize(TWO, ROUND_HALF_UP)
    return orders.PricedLine(item=item, quantity=quantity, unit_price=unit, line_total=(unit * quantity).quantize(TWO, ROUND_HALF_UP),
                             options=[{"group": menu.groups[o.group_id].name, "name": o.name, "price": money(o.price_delta),
                                       "option_id": str(o.id), "default": o.is_default} for o in picked],
                             note=note.strip()[:120])


def _uuids(values: Any) -> list[uuid.UUID]:
    out = []
    for v in values or []:
        try:
            out.append(uuid.UUID(str(v)))
        except ValueError:
            continue
    return out


@dataclass
class PricedCart:
    lines: list[dict[str, Any]]  # what the screen shows, one per cart line
    priced: list[orders.PricedLine]  # only the lines that can be ordered
    total: Decimal
    problems: list[dict[str, Any]]


def price_cart(menu: Menu, cart: CafeCart) -> PricedCart:
    shown, priced, problems = [], [], []
    for line in cart.lines or []:
        base = {"id": line["id"], "item_id": line["item_id"], "quantity": line["quantity"], "note": line.get("note", ""),
                "option_ids": line.get("option_ids", [])}
        try:
            p = price_line(menu, uuid.UUID(line["item_id"]), _uuids(line.get("option_ids")), int(line["quantity"]), line.get("note", ""))
        except (OrderError, ValueError, KeyError) as exc:
            item = menu.items.get(uuid.UUID(line["item_id"])) if line.get("item_id") else None
            code = exc.code if isinstance(exc, OrderError) else "BAD_LINE"
            problems.append({"line_id": line["id"], "code": code})
            shown.append({**base, "name": item.name if item else "?", "options": [], "unit_price": None, "line_total": None, "error": code})
            continue
        priced.append(p)
        shown.append({**base, "name": p.item.name, "options": p.options, "unit_price": money(p.unit_price),
                      "line_total": money(p.line_total), "error": None})
    return PricedCart(shown, priced, sum((p.line_total for p in priced), Decimal("0.00")), problems)


# ---- confirmation token ---------------------------------------------------------------------------------------
def confirm_token(cart: CafeCart, total: Decimal) -> str:
    """Proof that the screen showed this cart version with this total. Not a secret for the customer; Mira never gets it."""
    msg = f"mto-confirm:{cart.organization_id}:{cart.id}:{cart.version}:{money(total)}".encode()
    return hmac.new(get_settings().jwt_secret.encode(), msg, hashlib.sha256).hexdigest()[:40]


# ---- carts ------------------------------------------------------------------------------------------------------
def get_cart(session: Session, seat: CafeSeat) -> CafeCart:
    cart = session.scalar(select(CafeCart).where(CafeCart.organization_id == seat.organization_id, CafeCart.seat_id == seat.id))
    if cart is None:
        cart = CafeCart(organization_id=seat.organization_id, seat_id=seat.id, lines=[], allergy="", version=0)
        session.add(cart)
        try:
            session.flush()
        except IntegrityError:  # another tablet at the same table created it first
            session.rollback()
            cart = session.scalar(select(CafeCart).where(CafeCart.organization_id == seat.organization_id, CafeCart.seat_id == seat.id))
            assert cart is not None
    return cart


def _bump(cart: CafeCart, lines: list[dict[str, Any]] | None = None) -> None:
    if lines is not None:
        cart.lines = lines  # a new list, so the JSON column is saved
    cart.version = (cart.version or 0) + 1


def add_line(menu: Menu, cart: CafeCart, item_id: uuid.UUID, option_ids: list[uuid.UUID], quantity: int, note: str = "") -> orders.PricedLine:
    """Add a dish (checked and priced first). The same dish with the same options and note just gets a higher quantity."""
    p = price_line(menu, item_id, option_ids, quantity, note)
    ids = [o["option_id"] for o in p.options]
    lines = [dict(x) for x in cart.lines or []]
    for line in lines:
        if line["item_id"] == str(item_id) and sorted(line.get("option_ids", [])) == sorted(ids) and line.get("note", "") == p.note:
            line["quantity"] = min(MAX_QTY, int(line["quantity"]) + quantity)
            break
    else:
        if len(lines) >= MAX_CART_LINES:
            raise OrderError("TOO_MANY_LINES", f"At most {MAX_CART_LINES} lines per order", 422)
        lines.append({"id": str(uuid.uuid4()), "item_id": str(item_id), "option_ids": ids, "quantity": quantity, "note": p.note})
    _bump(cart, lines)
    return p


def update_line(menu: Menu, cart: CafeCart, line_id: str, *, quantity: int | None = None, option_ids: list[uuid.UUID] | None = None,
                note: str | None = None) -> None:
    lines = [dict(x) for x in cart.lines or []]
    line = next((x for x in lines if x["id"] == line_id), None)
    if line is None:
        raise not_found("Cart line")
    if quantity is not None:
        line["quantity"] = quantity
    if note is not None:
        line["note"] = note.strip()[:120]
    if option_ids is not None:
        line["option_ids"] = [str(o) for o in option_ids]
    p = price_line(menu, uuid.UUID(line["item_id"]), _uuids(line["option_ids"]), int(line["quantity"]), line.get("note", ""))
    line["option_ids"] = [o["option_id"] for o in p.options]  # defaults filled in
    _bump(cart, lines)


def remove_line(cart: CafeCart, line_id: str) -> None:
    lines = [x for x in cart.lines or [] if x["id"] != line_id]
    if len(lines) == len(cart.lines or []):
        raise not_found("Cart line")
    _bump(cart, lines)


def clear_cart(cart: CafeCart) -> None:
    cart.pending = None
    cart.allergy = ""
    _bump(cart, [])


def cart_out(session: Session, menu: Menu, cart: CafeCart, seat: CafeSeat | None = None) -> dict[str, Any]:
    pc = price_cart(menu, cart)
    seat = seat or session.get(CafeSeat, cart.seat_id)
    ok = bool(pc.priced) and not pc.problems
    return {"seat_id": str(cart.seat_id), "seat_label": seat.label if seat else "", "version": cart.version, "lines": pc.lines,
            "total": money(pc.total), "allergy": cart.allergy, "pending": cart.pending, "problems": pc.problems,
            "confirm_token": confirm_token(cart, pc.total) if ok else None}


def submit(session: Session, seat: CafeSeat, token: str | None, *, actor: str, idempotency_key: str | None) -> CafeOrder:
    """Place the table's cart as an order. Only with the token of the cart version the customer saw."""
    org_id = seat.organization_id
    if idempotency_key:
        replay = session.scalar(select(CafeOrder).where(CafeOrder.organization_id == org_id, CafeOrder.idempotency_key == idempotency_key))
        if replay is not None:
            return replay
    if not token:
        raise OrderError("CONFIRMATION_REQUIRED", "The customer has to confirm the order on the screen", 422)
    cart = get_cart(session, seat)
    menu = load_menu(session, org_id)
    pc = price_cart(menu, cart)
    if not pc.priced and not pc.problems:
        raise OrderError("EMPTY_ORDER", "Add at least one dish", 422)
    if pc.problems:
        raise OrderError("CART_HAS_PROBLEMS", "Some dishes in the cart cannot be ordered", 409, {"problems": pc.problems})
    if not hmac.compare_digest(token, confirm_token(cart, pc.total)):
        raise OrderError("CART_CHANGED", "The cart or a price changed since it was shown; check it and confirm again", 409)
    allergy = cart.allergy

    def price() -> tuple[list[orders.PricedLine], Decimal]:
        again = price_cart(load_menu(session, org_id), get_cart(session, seat))
        if again.problems or not again.priced:
            raise OrderError("CART_HAS_PROBLEMS", "Some dishes in the cart cannot be ordered", 409, {"problems": again.problems})
        return again.priced, again.total

    def empty_cart(order: CafeOrder) -> None:
        clear_cart(get_cart(session, seat))

    return orders.place_priced(session, seat, price, note="", actor=actor, via="table", idempotency_key=idempotency_key,
                               allergy=allergy, before_commit=empty_cart)


# ---- outputs ----------------------------------------------------------------------------------------------------
def option_out(o: CafeOption) -> dict[str, Any]:
    return {"id": str(o.id), "group_id": str(o.group_id), "name": o.name, "aliases": o.aliases or [], "alias_notes": o.alias_notes or {},
            "price_delta": money(o.price_delta), "is_default": o.is_default, "available": o.available, "sort": o.sort}


def group_out(menu: Menu, g: CafeOptionGroup) -> dict[str, Any]:
    return {"id": str(g.id), "name": g.name, "multi": g.multi, "required": g.required, "sort": g.sort,
            "options": [option_out(o) for o in menu.group_options(g.id)]}


def item_out(menu: Menu, i: CafeMenuItem) -> dict[str, Any]:
    return {"id": str(i.id), "category_id": str(i.category_id), "name": i.name, "description": i.description, "aliases": i.aliases or [],
            "price": money(i.price), "available": i.available, "orderable": menu.orderable(i), "sort": i.sort,
            "option_group_ids": [str(g) for g in menu.item_groups.get(i.id, [])]}


def menu_out(session: Session, org_id: uuid.UUID, include_hidden: bool = False) -> dict[str, Any]:
    menu = load_menu(session, org_id)
    cats = session.scalars(select(CafeMenuCategory).where(CafeMenuCategory.organization_id == org_id)
                           .order_by(CafeMenuCategory.sort, CafeMenuCategory.name)).all()
    if not include_hidden:
        cats = [c for c in cats if c.active]
    items = (sorted(menu.items.values(), key=lambda i: (i.sort, i.name)) if include_hidden else menu.shown_items())
    return {"categories": [{"id": str(c.id), "name": c.name, "sort": c.sort, "active": c.active} for c in cats],
            "items": [item_out(menu, i) for i in items],
            "groups": [group_out(menu, g) for g in sorted(menu.groups.values(), key=lambda g: (g.sort, g.name))]}


# ---- endpoints: menu ---------------------------------------------------------------------------------------------
def _seat(session: Session, principal: Principal, seat_id: uuid.UUID) -> CafeSeat:
    return service.find_seat(session, principal.organization.id, seat_id=seat_id)


@router.get("/menu")
def get_menu(all: bool = False, principal: Principal = Depends(staff), session: Session = Depends(get_db)):  # noqa: A002
    return menu_out(session, principal.organization.id, include_hidden=all)


@router.post("/categories", status_code=201)
def create_category(body: orders.CategoryIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    return orders.add_category(session, principal.organization.id, body, principal.actor)


class MtoItemIn(orders.ItemIn):
    option_group_ids: list[uuid.UUID] = Field(default_factory=list, max_length=12)


def _set_item_groups(session: Session, org_id: uuid.UUID, item: CafeMenuItem, group_ids: list[uuid.UUID]) -> None:
    groups = {g.id for g in session.scalars(select(CafeOptionGroup).where(CafeOptionGroup.organization_id == org_id,
                                                                          CafeOptionGroup.id.in_(group_ids)))}
    if missing := [str(g) for g in group_ids if g not in groups]:
        raise AppError(422, "VALIDATION_ERROR", "Unknown option group", {"group_ids": missing})
    for old in session.scalars(select(CafeItemOptionGroup).where(CafeItemOptionGroup.item_id == item.id)):
        session.delete(old)
    session.flush()
    for n, gid in enumerate(dict.fromkeys(group_ids)):
        session.add(CafeItemOptionGroup(organization_id=org_id, item_id=item.id, group_id=gid, sort=n))


@router.post("/items", status_code=201)
def create_item(body: MtoItemIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    item = orders.add_item(session, org_id, orders.ItemIn.model_validate(body.model_dump(exclude={"option_group_ids"})), principal.actor)
    _set_item_groups(session, org_id, item, body.option_group_ids)
    session.commit()
    return item_out(load_menu(session, org_id), item)


class MtoItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool | None = None  # staff may switch a dish on or off (sold out)
    # administrators only:
    name: str | None = Field(default=None, min_length=1, max_length=128)
    aliases: list[str] | None = Field(default=None, max_length=20)
    price: str | int | None = None
    sort: int | None = Field(default=None, ge=0, le=10000)
    option_group_ids: list[uuid.UUID] | None = Field(default=None, max_length=12)

    @field_validator("price", mode="before")
    @classmethod
    def _p(cls, v: Any) -> Any:
        return None if v in (None, "") else format(orders._price(v, "price"), "f")


@router.patch("/items/{item_id}")
def patch_item(item_id: uuid.UUID, body: MtoItemPatch, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    item = session.get(CafeMenuItem, item_id)
    if item is None or item.organization_id != org_id:
        raise not_found("Menu item")
    patch = body.model_dump(exclude_none=True)
    if set(patch) - {"available"} and not principal.is_admin:
        raise AppError(403, "FORBIDDEN", "Only an administrator can change a dish's name, price or options")
    for k in ("available", "name", "aliases", "sort"):
        if k in patch:
            setattr(item, k, [a.strip()[:64] for a in patch[k] if a.strip()] if k == "aliases" else patch[k])
    if "price" in patch:
        item.price = Decimal(str(patch["price"]))
        orders._check_list_price(item.price, item.list_price)
    if body.option_group_ids is not None:
        _set_item_groups(session, org_id, item, body.option_group_ids)
    service.audit(session, org_id, "menu_item", item.id, "menu_item.updated", principal.actor,
                  {"changes": {k: str(v) for k, v in patch.items()}})
    session.commit()
    return item_out(load_menu(session, org_id), item)


class OptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    alias_notes: dict[str, str] = Field(default_factory=dict, max_length=20)
    price_delta: str | int = "0"
    is_default: bool = False
    available: bool = True
    sort: int = Field(default=0, ge=0, le=10000)

    @field_validator("price_delta", mode="before")
    @classmethod
    def _p(cls, v: Any) -> Any:
        return format(orders._price(v, "price_delta"), "f")


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    multi: bool = False
    required: bool = False
    sort: int = Field(default=0, ge=0, le=10000)
    options: list[OptionIn] = Field(default_factory=list, max_length=30)


def _clean_notes(notes: dict[str, str]) -> dict[str, str]:
    return {k.strip()[:64]: v.strip()[:60] for k, v in notes.items() if k.strip() and v.strip()}


def _new_option(org_id: uuid.UUID, group: CafeOptionGroup, o: OptionIn) -> CafeOption:
    return CafeOption(organization_id=org_id, group_id=group.id, name=o.name.strip(), aliases=[a.strip()[:64] for a in o.aliases if a.strip()],
                      alias_notes=_clean_notes(o.alias_notes), price_delta=Decimal(str(o.price_delta)), is_default=o.is_default,
                      available=o.available, sort=o.sort)


def add_group(session: Session, org_id: uuid.UUID, body: GroupIn, actor: str) -> CafeOptionGroup:
    group = CafeOptionGroup(organization_id=org_id, name=body.name.strip(), multi=body.multi, required=body.required, sort=body.sort)
    session.add(group)
    try:
        session.flush()
        for o in body.options:
            session.add(_new_option(org_id, group, o))
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise conflict(f"Option group {body.name} already exists, or two options share a name") from exc
    service.audit(session, org_id, "option_group", group.id, "option_group.created", actor,
                  {"name": group.name, "options": [o.name for o in body.options]})
    session.commit()
    return group


@router.post("/option-groups", status_code=201)
def create_group(body: GroupIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    group = add_group(session, org_id, body, principal.actor)
    return group_out(load_menu(session, org_id), group)


class GroupPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=64)
    multi: bool | None = None
    required: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=10000)


def _group(session: Session, org_id: uuid.UUID, group_id: uuid.UUID) -> CafeOptionGroup:
    g = session.get(CafeOptionGroup, group_id)
    if g is None or g.organization_id != org_id:
        raise not_found("Option group")
    return g


@router.patch("/option-groups/{group_id}")
def patch_group(group_id: uuid.UUID, body: GroupPatch, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    g = _group(session, org_id, group_id)
    patch = body.model_dump(exclude_none=True)
    for k, v in patch.items():
        setattr(g, k, v)
    service.audit(session, org_id, "option_group", g.id, "option_group.updated", principal.actor, patch)
    session.commit()
    return group_out(load_menu(session, org_id), g)


@router.post("/option-groups/{group_id}/options", status_code=201)
def create_option(group_id: uuid.UUID, body: OptionIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    g = _group(session, org_id, group_id)
    opt = _new_option(org_id, g, body)
    session.add(opt)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise conflict(f"{body.name} already exists in {g.name}") from exc
    service.audit(session, org_id, "option", opt.id, "option.created", principal.actor, option_out(opt))
    session.commit()
    return option_out(opt)


class OptionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool | None = None  # staff: e.g. out of shrimp
    name: str | None = Field(default=None, min_length=1, max_length=64)
    aliases: list[str] | None = Field(default=None, max_length=20)
    alias_notes: dict[str, str] | None = Field(default=None, max_length=20)
    price_delta: str | int | None = None
    is_default: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=10000)

    @field_validator("price_delta", mode="before")
    @classmethod
    def _p(cls, v: Any) -> Any:
        return None if v in (None, "") else format(orders._price(v, "price_delta"), "f")


@router.patch("/options/{option_id}")
def patch_option(option_id: uuid.UUID, body: OptionPatch, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    opt = session.get(CafeOption, option_id)
    if opt is None or opt.organization_id != org_id:
        raise not_found("Option")
    patch = body.model_dump(exclude_none=True)
    if set(patch) - {"available"} and not principal.is_admin:
        raise AppError(403, "FORBIDDEN", "Only an administrator can change an option's name or price")
    for k, v in patch.items():
        if k == "price_delta":
            opt.price_delta = Decimal(str(v))
        elif k == "aliases":
            opt.aliases = [a.strip()[:64] for a in v if a.strip()]
        elif k == "alias_notes":
            opt.alias_notes = _clean_notes(v)
        else:
            setattr(opt, k, v)
    service.audit(session, org_id, "option", opt.id, "option.updated", principal.actor, {k: str(v) for k, v in patch.items()})
    session.commit()
    return option_out(opt)


# ---- endpoints: tables and carts ----------------------------------------------------------------------------------
class TableIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9\-]+$")
    zone: str = Field(default="", max_length=64)


@router.get("/tables")
def list_tables(principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seats = session.scalars(select(CafeSeat).where(CafeSeat.organization_id == principal.organization.id).order_by(CafeSeat.label)).all()
    return {"items": [{"id": str(s.id), "label": s.label, "zone": s.zone, "status": s.status} for s in seats]}


@router.post("/tables", status_code=201)
def create_table(body: TableIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    seat = CafeSeat(organization_id=principal.organization.id, label=body.label, zone=body.zone)
    session.add(seat)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise conflict(f"Table {body.label} already exists") from exc
    service.audit(session, seat.organization_id, "seat", seat.id, "seat.created", principal.actor, {"label": seat.label, "zone": seat.zone})
    session.commit()
    return {"id": str(seat.id), "label": seat.label, "zone": seat.zone, "status": seat.status}


@router.get("/tables/{seat_id}/cart")
def read_cart(seat_id: uuid.UUID, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    cart = get_cart(session, seat)
    session.commit()
    return cart_out(session, load_menu(session, seat.organization_id), cart, seat)


class LineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    option_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    quantity: int = Field(default=1, ge=1, le=MAX_QTY)
    note: str = Field(default="", max_length=120)


@router.post("/tables/{seat_id}/cart/lines")
def add_to_cart(seat_id: uuid.UUID, body: LineIn, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    menu = load_menu(session, seat.organization_id)
    cart = get_cart(session, seat)
    add_line(menu, cart, body.item_id, body.option_ids, body.quantity, body.note)
    session.commit()
    return cart_out(session, menu, cart, seat)


class LinePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int | None = Field(default=None, ge=1, le=MAX_QTY)
    option_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    note: str | None = Field(default=None, max_length=120)


@router.patch("/tables/{seat_id}/cart/lines/{line_id}")
def update_cart(seat_id: uuid.UUID, line_id: str, body: LinePatch, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    menu = load_menu(session, seat.organization_id)
    cart = get_cart(session, seat)
    update_line(menu, cart, line_id, quantity=body.quantity, option_ids=body.option_ids, note=body.note)
    session.commit()
    return cart_out(session, menu, cart, seat)


@router.delete("/tables/{seat_id}/cart/lines/{line_id}")
def remove_from_cart(seat_id: uuid.UUID, line_id: str, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    cart = get_cart(session, seat)
    remove_line(cart, line_id)
    session.commit()
    return cart_out(session, load_menu(session, seat.organization_id), cart, seat)


@router.delete("/tables/{seat_id}/cart")
def empty_cart(seat_id: uuid.UUID, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    cart = get_cart(session, seat)
    clear_cart(cart)
    session.commit()
    return cart_out(session, load_menu(session, seat.organization_id), cart, seat)


class AllergyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allergy: str = Field(default="", max_length=200)


@router.put("/tables/{seat_id}/cart/allergy")
def set_allergy(seat_id: uuid.UUID, body: AllergyIn, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    seat = _seat(session, principal, seat_id)
    cart = get_cart(session, seat)
    cart.allergy = body.allergy.strip()[:200]
    _bump(cart)
    session.commit()
    return cart_out(session, load_menu(session, seat.organization_id), cart, seat)


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_token: str | None = Field(default=None, max_length=80)


@router.post("/tables/{seat_id}/cart/submit", status_code=201)
def submit_order(seat_id: uuid.UUID, body: SubmitIn, principal: Principal = Depends(staff), session: Session = Depends(get_db),
                 idempotency_key: str | None = Header(default=None, max_length=128)):
    """The customer pressed Confirm on the screen. Without the token of the cart they saw, nothing is ordered."""
    seat = _seat(session, principal, seat_id)
    order = submit(session, seat, body.confirm_token, actor=principal.actor, idempotency_key=idempotency_key)
    return orders._order_out(session, order, seat.label)


# ---- endpoints: kitchen and counter -------------------------------------------------------------------------------
@router.get("/orders")
def list_orders(status: Literal["open", "today", "all"] = "open", limit: int = Query(default=100, ge=1, le=300),
                tz_offset_minutes: int = Query(default=420, ge=-720, le=840),
                principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    """Kitchen: open orders, oldest first. Counter: today's orders (local day), newest first."""
    q = (select(CafeOrder, CafeSeat.label).join(CafeSeat, CafeSeat.id == CafeOrder.seat_id)
         .where(CafeOrder.organization_id == principal.organization.id))
    if status == "open":
        q = q.where(CafeOrder.status.in_(("placed", "preparing"))).order_by(CafeOrder.created_at.asc())
    else:
        if status == "today":
            start, end = _day_bounds(_local_today(tz_offset_minutes), tz_offset_minutes)
            q = q.where(CafeOrder.created_at >= start, CafeOrder.created_at < end)
        q = q.order_by(CafeOrder.created_at.desc())
    rows = session.execute(q.limit(limit)).all()
    return {"items": [orders._order_out(session, o, label) for o, label in rows]}


@router.post("/orders/{order_id}/status")
def set_status(order_id: uuid.UUID, body: orders.StatusIn, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    o = orders._order(session, principal.organization.id, order_id)
    return orders._order_out(session, orders.change_status(session, o, body.status, principal.actor))


class PaidIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["cash", "promptpay"] = "cash"


@router.post("/orders/{order_id}/paid")
def mark_paid(order_id: uuid.UUID, body: PaidIn, principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    """Staff saw the cash or the PromptPay transfer themselves. The system checks no bank and charges nothing."""
    o = orders._order(session, principal.organization.id, order_id)
    return orders._order_out(session, orders.record_payment(session, o, principal.actor, body.method))


def _local_today(tz_offset_minutes: int) -> date:
    return (datetime.now(UTC) + timedelta(minutes=tz_offset_minutes)).date()


def _day_bounds(day: date, tz_offset_minutes: int) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(minutes=tz_offset_minutes)
    return start, start + timedelta(days=1)


@router.get("/summary")
def daily_summary(day: date | None = Query(default=None, alias="date"), tz_offset_minutes: int = Query(default=420, ge=-720, le=840),
                  principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    """One local day's sales (default: today, Thailand time). Cancelled orders are counted apart and not in sales."""
    day = day or _local_today(tz_offset_minutes)
    start, end = _day_bounds(day, tz_offset_minutes)
    rows = session.scalars(select(CafeOrder).where(CafeOrder.organization_id == principal.organization.id,
                                                   CafeOrder.created_at >= start, CafeOrder.created_at < end)).all()
    live = [o for o in rows if o.status != "cancelled"]
    paid = [o for o in live if o.payment_status == "paid"]
    by_method: dict[str, Decimal] = {}
    for o in paid:
        by_method[o.payment_method] = by_method.get(o.payment_method, Decimal("0")) + o.total
    items: dict[str, tuple[int, Decimal]] = {}
    if live:
        for line in session.scalars(select(CafeOrderLine).where(CafeOrderLine.order_id.in_([o.id for o in live]))):
            qty, amount = items.get(line.name, (0, Decimal("0")))
            items[line.name] = (qty + line.quantity, amount + line.line_total)
    top = sorted(items.items(), key=lambda kv: (-kv[1][0], kv[0]))[:10]
    return {"date": day.isoformat(), "orders": len(live), "cancelled": len(rows) - len(live),
            "sales": money(sum((o.total for o in live), Decimal("0"))), "paid": money(sum((o.total for o in paid), Decimal("0"))),
            "unpaid": money(sum((o.total for o in live if o.payment_status != "paid"), Decimal("0"))),
            "by_method": {k: money(v) for k, v in sorted(by_method.items())},
            "top_items": [{"name": n, "quantity": q, "amount": money(a)} for n, (q, a) in top]}


# ---- endpoints: shop settings (PromptPay QR) ----------------------------------------------------------------------
QR_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$")


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    promptpay_name: str = Field(default="", max_length=128)
    promptpay_qr: str = Field(default="", max_length=600_000)

    @field_validator("promptpay_qr")
    @classmethod
    def _qr(cls, v: str) -> str:
        if v and not QR_RE.match(v):
            raise ValueError("promptpay_qr must be a PNG, JPEG or WebP picture as a data: URL")
        return v


def _settings(session: Session, org_id: uuid.UUID) -> CafeShopSettings | None:
    return session.scalar(select(CafeShopSettings).where(CafeShopSettings.organization_id == org_id))


@router.get("/settings")
def get_shop_settings(principal: Principal = Depends(staff), session: Session = Depends(get_db)):
    s = _settings(session, principal.organization.id)
    return {"promptpay_name": s.promptpay_name if s else "", "promptpay_qr": s.promptpay_qr if s else ""}


@router.put("/settings")
def put_shop_settings(body: SettingsIn, principal: Principal = Depends(admin), session: Session = Depends(get_db)):
    org_id = principal.organization.id
    s = _settings(session, org_id) or CafeShopSettings(organization_id=org_id)
    s.promptpay_name, s.promptpay_qr, s.updated_by = body.promptpay_name.strip(), body.promptpay_qr, principal.actor
    session.add(s)
    session.flush()
    service.audit(session, org_id, "shop_settings", s.id, "shop_settings.updated", principal.actor,
                  {"promptpay_name": s.promptpay_name, "promptpay_qr_set": bool(s.promptpay_qr)})
    session.commit()
    return {"promptpay_name": s.promptpay_name, "promptpay_qr": s.promptpay_qr}

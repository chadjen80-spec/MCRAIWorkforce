"""Sample made-to-order menu: 15 popular Thai à-la-carte dishes and drinks, option groups, spoken names, 7 tables.

Safe to run again: anything that already exists (by name) is left as it is, so a shop's own price edits stay.

    uv run python -m app.cafe.mto_seed --org-slug my-shop
"""
from __future__ import annotations

import argparse
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cafe.models import CafeItemOptionGroup, CafeMenuCategory, CafeMenuItem, CafeOption, CafeOptionGroup, CafeSeat

# (name, multi, required, [(option, extra price, aliases, alias_notes, is_default)])
GROUPS: list[tuple[str, bool, bool, list[tuple[str, int, list[str], dict[str, str], bool]]]] = [
    ("เนื้อสัตว์", False, True, [
        ("หมูสับ", 0, ["หมูบด"], {}, False),
        ("หมูชิ้น", 0, ["หมูหั่น"], {}, False),
        ("ไก่", 0, ["ไก่สับ", "ไก่ชิ้น"], {}, False),
        ("หมูกรอบ", 10, [], {}, False),
        ("กุ้ง", 15, [], {}, False),
        ("เนื้อ", 15, ["เนื้อวัว"], {}, False),
        ("ทะเล", 20, ["ทะเลรวม", "ซีฟู้ด", "รวมมิตรทะเล"], {}, False),
    ]),
    ("ไข่", False, False, [
        ("ไข่ดาว", 10, [], {"ไข่ดาวไม่สุก": "ไข่ไม่สุก", "ไข่ดาวยางมะตูม": "ไข่ไม่สุก", "ไข่ดาวสุก": "ไข่สุก", "ไข่ดาวกรอบ": "ไข่ดาวกรอบ"}, False),
        ("ไข่เจียว", 10, [], {}, False),
        ("ไข่ข้น", 15, [], {}, False),
    ]),
    ("ขนาด", False, True, [
        ("ธรรมดา", 0, [], {}, True),
        ("พิเศษ", 10, ["จานพิเศษ", "จานใหญ่"], {}, False),
    ]),
    ("ความเผ็ด", False, False, [
        ("ไม่เผ็ด", 0, ["ไม่ใส่พริก", "ไม่เอาพริก"], {}, False),
        ("เผ็ดน้อย", 0, ["เผ็ดนิดหน่อย", "เผ็ดนิดเดียว", "เผ็ดนิดนึง"], {}, False),
        ("เผ็ดกลาง", 0, ["เผ็ดปกติ"], {}, False),
        ("เผ็ดมาก", 0, ["เผ็ดๆ", "เผ็ดจัด", "เผ็ดเยอะ"], {}, False),
    ]),
    ("ไม่ใส่", True, False, [
        ("ไม่ใส่ผัก", 0, ["ไม่เอาผัก", "ไม่ผัก"], {}, False),
        ("ไม่ใส่ถั่ว", 0, ["ไม่เอาถั่ว"], {"ไม่ใส่ถั่วฝักยาว": "ถั่วฝักยาว", "ไม่เอาถั่วฝักยาว": "ถั่วฝักยาว",
                                             "ไม่ใส่ถั่วลิสง": "ถั่วลิสง", "ไม่เอาถั่วลิสง": "ถั่วลิสง"}, False),
        ("ไม่ใส่ผงชูรส", 0, ["ไม่เอาผงชูรส", "ไม่ใส่ชูรส", "ไม่เอาชูรส"], {}, False),
    ]),
    ("ทานที่ร้าน/กลับบ้าน", False, False, [
        ("ทานที่ร้าน", 0, ["ทานที่นี่", "กินที่ร้าน", "กินที่นี่"], {}, True),
        ("กลับบ้าน", 0, ["ใส่กล่อง", "ห่อกลับบ้าน", "ใส่ถุง", "เอากลับบ้าน"], {}, False),
    ]),
]
DISH = ["เนื้อสัตว์", "ไข่", "ขนาด", "ความเผ็ด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]
PLAIN = ["ขนาด", "ทานที่ร้าน/กลับบ้าน"]
# (category, name, price, aliases, option groups)
ITEMS: list[tuple[str, str, int, list[str], list[str]]] = [
    ("อาหารจานเดียว", "ผัดกะเพรา", 50, ["กะเพรา", "กระเพรา", "ผัดกระเพรา", "กะเพา", "ผัดกะเพา"], DISH),
    ("อาหารจานเดียว", "ข้าวผัด", 50, [], ["เนื้อสัตว์", "ไข่", "ขนาด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]),
    ("อาหารจานเดียว", "ผัดพริกแกง", 50, ["พริกแกง"], DISH),
    ("อาหารจานเดียว", "ผัดพริกเผา", 50, ["พริกเผา"], DISH),
    ("อาหารจานเดียว", "ผัดกระเทียมพริกไทย", 50, ["กระเทียมพริกไทย", "ผัดกระเทียม", "กระเทียม"], ["เนื้อสัตว์", "ไข่", "ขนาด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]),
    ("อาหารจานเดียว", "ผัดผงกะหรี่", 55, ["ผงกะหรี่", "ผัดผงกระหรี่"], DISH),
    ("อาหารจานเดียว", "ผัดคะน้า", 50, ["คะน้า"], DISH),
    ("อาหารจานเดียว", "ผัดซีอิ๊ว", 50, ["ซีอิ๊ว", "ผัดซีอิ้ว", "ซีอิ้ว"], ["เนื้อสัตว์", "ไข่", "ขนาด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]),
    ("อาหารจานเดียว", "ราดหน้า", 50, ["ราดหน้าเส้นใหญ่"], ["เนื้อสัตว์", "ขนาด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]),
    ("อาหารจานเดียว", "สุกี้แห้ง", 55, [], DISH),
    ("อาหารจานเดียว", "ต้มยำ", 60, ["ต้มยำน้ำข้น", "ต้มยำน้ำใส"], ["เนื้อสัตว์", "ขนาด", "ความเผ็ด", "ไม่ใส่", "ทานที่ร้าน/กลับบ้าน"]),
    ("อาหารจานเดียว", "ข้าวไข่เจียว", 35, ["ไข่เจียวราดข้าว"], PLAIN),
    ("เครื่องดื่ม", "น้ำเปล่า", 10, ["น้ำดื่ม"], ["ทานที่ร้าน/กลับบ้าน"]),
    ("เครื่องดื่ม", "ชาเย็น", 25, ["ชาไทย", "ชานมเย็น"], ["ทานที่ร้าน/กลับบ้าน"]),
    ("เครื่องดื่ม", "โค้ก", 20, ["โคล่า", "coke"], ["ทานที่ร้าน/กลับบ้าน"]),
]
TABLES = [("T1", "ในร้าน"), ("T2", "ในร้าน"), ("T3", "ในร้าน"), ("T4", "ในร้าน"), ("T5", "ในร้าน"), ("T6", "ในร้าน"), ("TA", "กลับบ้าน")]


def seed(session: Session, org_id: uuid.UUID, *, tables: bool = True) -> dict[str, Any]:
    """Create what is missing. Returns ids by name (for tests and the demo)."""
    created = 0
    groups: dict[str, CafeOptionGroup] = {g.name: g for g in session.scalars(
        select(CafeOptionGroup).where(CafeOptionGroup.organization_id == org_id))}
    options: dict[str, CafeOption] = {}
    for sort, (gname, multi, required, opts) in enumerate(GROUPS):
        g = groups.get(gname)
        if g is None:
            g = CafeOptionGroup(organization_id=org_id, name=gname, multi=multi, required=required, sort=sort)
            session.add(g)
            session.flush()
            groups[gname] = g
            created += 1
        have = {o.name: o for o in session.scalars(select(CafeOption).where(CafeOption.group_id == g.id))}
        for n, (oname, extra, aliases, notes, default) in enumerate(opts):
            o = have.get(oname)
            if o is None:
                o = CafeOption(organization_id=org_id, group_id=g.id, name=oname, aliases=aliases, alias_notes=notes,
                               price_delta=Decimal(extra), is_default=default, available=True, sort=n)
                session.add(o)
                created += 1
            options[oname] = o
    cats: dict[str, CafeMenuCategory] = {c.name: c for c in session.scalars(
        select(CafeMenuCategory).where(CafeMenuCategory.organization_id == org_id))}
    items: dict[str, CafeMenuItem] = {i.name: i for i in session.scalars(select(CafeMenuItem).where(CafeMenuItem.organization_id == org_id))}
    for sort, (cname, iname, price, aliases, gnames) in enumerate(ITEMS):
        cat = cats.get(cname)
        if cat is None:
            cat = CafeMenuCategory(organization_id=org_id, name=cname, sort=len(cats), active=True)
            session.add(cat)
            session.flush()
            cats[cname] = cat
            created += 1
        item = items.get(iname)
        if item is None:
            item = CafeMenuItem(organization_id=org_id, category_id=cat.id, name=iname, description="", aliases=aliases, price=Decimal(price),
                                available=True, sort=sort)
            session.add(item)
            session.flush()
            items[iname] = item
            created += 1
            for n, gname in enumerate(gnames):
                session.add(CafeItemOptionGroup(organization_id=org_id, item_id=item.id, group_id=groups[gname].id, sort=n))
    seats: dict[str, CafeSeat] = {s.label: s for s in session.scalars(select(CafeSeat).where(CafeSeat.organization_id == org_id))}
    if tables:
        for label, zone in TABLES:
            if label not in seats:
                seats[label] = CafeSeat(organization_id=org_id, label=label, zone=zone)
                session.add(seats[label])
                created += 1
    session.flush()
    return {"created": created, "items": {k: str(v.id) for k, v in items.items()}, "options": {k: str(v.id) for k, v in options.items()},
            "groups": {k: str(v.id) for k, v in groups.items()}, "tables": {k: str(v.id) for k, v in seats.items()}}


def main() -> None:
    from app.db import session_scope
    from app.models import Organization

    parser = argparse.ArgumentParser(description="Add the sample made-to-order menu to one organisation")
    parser.add_argument("--org-slug", required=True)
    parser.add_argument("--no-tables", action="store_true")
    args = parser.parse_args()
    with session_scope() as session:
        org = session.scalar(select(Organization).where(Organization.slug == args.org_slug))
        if org is None:
            raise SystemExit(f"No organisation with slug {args.org_slug!r}")
        result = seed(session, org.id, tables=not args.no_tables)
    print(f"Made-to-order sample menu: {result['created']} rows added, {len(result['items'])} dishes, {len(result['tables'])} tables")


if __name__ == "__main__":
    main()

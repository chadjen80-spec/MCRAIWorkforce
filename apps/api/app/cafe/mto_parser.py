"""Read a spoken Thai made-to-order request against the shop's own menu. No AI, no prices, no guessing.

"กะเพราหมูสับไข่ดาว เผ็ดน้อย ไม่ใส่ถั่วฝักยาว แล้วก็ข้าวผัดกุ้งอีกจานกลับบ้าน" ->
    ผัดกะเพรา x1 [หมูสับ, ไข่ดาว, เผ็ดน้อย, ไม่ใส่ถั่ว] note "ถั่วฝักยาว"
    ข้าวผัด  x1 [กุ้ง, กลับบ้าน]

How: speech-to-text spaces Thai words unpredictably, so text and names are compared with spaces removed. Dish names and
their spoken names are found first (longest first, no overlaps); each dish owns the text up to the next dish, and its
options are looked up only in that text and only among the option groups that dish offers. A required choice that was
not said (meat for กะเพรา) is left missing, for Mira to ask about. What is not on the menu is never filled in.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.cafe.models import CafeMenuItem, CafeOption, CafeOptionGroup

Action = Literal["add", "remove", "update", "read", "clear", "submit", "search", "none"]

THAI_NUM = {"หนึ่ง": 1, "นึง": 1, "เดียว": 1, "สอง": 2, "สาม": 3, "สี่": 4, "ห้า": 5, "หก": 6, "เจ็ด": 7, "แปด": 8, "เก้า": 9, "สิบ": 10}
_NUM = r"(\d{1,2}|" + "|".join(sorted(THAI_NUM, key=len, reverse=True)) + ")"
_UNIT = r"(?:จาน|ที่|ห่อ|กล่อง|ถุง|ชาม|ถ้วย|แก้ว|ขวด|กระป๋อง|ชุด|อัน)"
QTY_AFTER = re.compile(_NUM + _UNIT)  # "2จาน", "สองจาน"
QTY_UNIT_FIRST = re.compile(_UNIT + _NUM)  # "จานนึง", "แก้วนึง"
QTY_BEFORE = re.compile(r"(\d{1,2}|" + "|".join(k for k in THAI_NUM if k not in ("นึง", "เดียว")) + r")" + _UNIT + r"?$")

ALLERGY = re.compile(r"(?<!ไม่)แพ้(?:อาหาร(?!ทะเล))?\s*([^,.!?\n]{0,40})")
ALLERGY_STOP = re.compile(r"(?:\s|แล้วก็|แล้ว|นะ|ครับ|ค่ะ|คะ|ค่า|จ้า|ด้วย|เลย|ขอ|เอา|สั่ง|ไม่).*$")
NEG = re.compile(r"ไม่(?:ใส่|เอา)([^|]{1,24})")
FILLER = re.compile(r"(?:ใส่|เอา|แบบ|ขอ|เป็น|ด้วย|นะ|ครับ|คับ|ค่ะ|คะ|และ|กับ)*")  # words that may sit between options
PARTICLES = re.compile(r"(แล้วก็|แล้ว|ด้วย|นะ|ครับ|คับ|ค่ะ|คะ|ค่า|จ้า|เลย|หน่อย|อีก|กับ|และ|ด้วยนะ)+$")

SUBMIT = re.compile(r"ยืนยัน|สั่งเลย|ส่งออเดอร์|คอนเฟิร์ม|ตกลงสั่ง|สั่งได้เลย|confirm|place(the)?order")
READ = re.compile(r"สรุป|ทวน|เท่าไหร่|เท่าไร|กี่บาท|ในตะกร้า|สั่งอะไรไปบ้าง|มีอะไรบ้างในตะกร้า|ราคารวม|ยอดรวม|total|howmuch")
CLEAR = re.compile(r"ยกเลิกทั้งหมด|ล้างตะกร้า|เริ่มใหม่|ไม่เอาแล้วทั้งหมด|ยกเลิกหมด|เคลียร์ตะกร้า|clearcart|startover")
MENU_Q = re.compile(r"มีเมนูอะไร|มีอะไรบ้าง|มีอะไรกิน|เมนูมีอะไร|แนะนำ|whatdoyouhave|menu")
REMOVE_BEFORE = re.compile(r"(ยกเลิก|ไม่เอา|เอาออก|ลบ|ตัด)(ตัว|เมนู|รายการ)?$")
REMOVE_AFTER = re.compile(r"^.{0,12}?(เอาออก|ออกไป|ออก|ยกเลิก|ไม่เอาแล้ว|ไม่เอา$|ไม่เอานะ|ไม่เอาครับ|ไม่เอาค่ะ)")
UPDATE = re.compile(r"เปลี่ยน|แก้เป็น|แก้ให้เป็น|เปลี่ยนเป็น|ขอเปลี่ยน")
PRICE_Q = re.compile(r"ราคา|เท่าไหร่|เท่าไร|กี่บาท|howmuch|price")
ZERO_WIDTH = re.compile(r"[\s​‌‍﻿]+")


def norm(text: str) -> str:
    return ZERO_WIDTH.sub("", text.lower())


@dataclass
class Dish:
    item: CafeMenuItem
    quantity: int = 1
    quantity_said: bool = False
    options: list[CafeOption] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    conflicts: list[CafeOptionGroup] = field(default_factory=list)  # one-choice groups where two options were said
    unplaced: list[str] = field(default_factory=list)  # option words said for this dish that it does not offer
    remove: bool = False
    update: bool = False


@dataclass
class Parsed:
    action: Action
    dishes: list[Dish] = field(default_factory=list)
    loose_options: list[CafeOption] = field(default_factory=list)  # options said without a dish: an answer to Mira's question
    loose_notes: list[str] = field(default_factory=list)
    allergy: str = ""


class MenuIndex:
    """Normalised names of a menu snapshot, built once per request."""

    def __init__(self, items: list[CafeMenuItem], groups: dict[uuid.UUID, CafeOptionGroup], options: list[CafeOption],
                 item_groups: dict[uuid.UUID, list[uuid.UUID]]):
        self.items = items
        self.groups = groups
        self.options = options
        self.item_groups = item_groups
        self.item_names = sorted(((norm(n), i) for i in items for n in [i.name, *(i.aliases or [])] if len(norm(n)) >= 2),
                                 key=lambda x: len(x[0]), reverse=True)
        # (spoken, option, note)
        self.option_names: list[tuple[str, CafeOption, str]] = sorted(
            [(norm(n), o, "") for o in options for n in [o.name, *(o.aliases or [])] if norm(n)]
            + [(norm(k), o, v) for o in options for k, v in (o.alias_notes or {}).items() if norm(k)],
            key=lambda x: len(x[0]), reverse=True)

    def options_for(self, item: CafeMenuItem) -> list[tuple[str, CafeOption, str]]:
        offered = set(self.item_groups.get(item.id, []))
        return [x for x in self.option_names if x[1].group_id in offered]


def _find(text: str, names: Sequence[tuple[Any, ...]], taken: list[bool], start: int = 0,
          end: int | None = None) -> list[tuple[int, int, tuple]]:
    """Longest-first, non-overlapping matches of names inside text[start:end]. Marks the characters it takes."""
    end = len(text) if end is None else end
    found = []
    for entry in names:
        name = entry[0]
        pos = start
        while (at := text.find(name, pos, end)) >= 0:
            stop = at + len(name)
            pos = at + 1
            if any(taken[at:stop]):
                continue
            for k in range(at, stop):
                taken[k] = True
            found.append((at, stop, entry))
            pos = stop
    return sorted(found, key=lambda f: f[0])


def _num(word: str) -> int:
    return int(word) if word.isdigit() else THAI_NUM[word]


def _blank(text: str, taken: list[bool]) -> str:
    return "".join("|" if taken[i] else c for i, c in enumerate(text))


def _neg_notes(segment: str) -> list[str]:
    """Unmatched "ไม่ใส่X" / "ไม่เอาX" phrases become kitchen notes (an option already took the known ones)."""
    out = []
    for m in NEG.finditer(segment):
        what = PARTICLES.sub("", QTY_AFTER.sub("", m.group(1))).strip()
        if what and not REMOVE_AFTER.match("ไม่เอา" + what) and what not in ("แล้ว",):
            out.append(f"ไม่ใส่{what}")
    return out


def extract_allergy(raw: str, index: MenuIndex | None = None) -> tuple[str, str]:
    """("แพ้กุ้ง", the text without that phrase). Kept as said; nothing here decides what it rules out."""
    m = ALLERGY.search(raw)
    if not m:
        return "", raw
    said = m.group(1)
    what = ALLERGY_STOP.sub("", said.lstrip())
    if index is not None:  # "แพ้กุ้งกะเพราหมูสับ": the allergy ends where a dish name starts
        low = what.lower()
        cut = min((low.find(name) for name, _ in index.item_names if name and low.find(name) > 0), default=-1)
        if cut > 0:
            what = what[:cut]
    what = what.strip()
    end = m.start(1) + (len(said) - len(said.lstrip())) + len(what) if what else m.start(1)
    return (f"แพ้{what}" if what else "แพ้อาหาร")[:200], raw[:m.start()] + " " + raw[end:]


def _best_item(t: str, at: int, seg_end: int, index: MenuIndex) -> tuple[CafeMenuItem, int]:
    """Of the dishes whose name starts at `at`, the one that explains most of what follows (its name plus the options it
    offers), so "กะเพราหมูสับไข่ดาว" goes to the dish with meat and egg choices rather than to another dish that only
    shares the words "กะเพราหมู". Ties: the dish's own name before an alias, then the longer name."""
    best: tuple[tuple[int, bool, int], CafeMenuItem, int] | None = None
    for name, item in index.item_names:
        stop = at + len(name)
        if stop > seg_end or not t.startswith(name, at):
            continue
        # only the options that follow the name without unexplained words in between ("ข้าวผัดหมูกลับบ้าน" stays the
        # dish "ข้าวผัดหมู": for the dish "ข้าวผัด" the word "หมู" would be left over)
        reach = stop
        for a, b, _ in _find(t, index.options_for(item), [False] * len(t), stop, seg_end):
            if not FILLER.fullmatch(t[reach:a]):
                break
            reach = b
        score = (reach - at, norm(item.name) == name, len(name))
        if best is None or score > best[0]:
            best = (score, item, stop)
    assert best is not None  # the longest-first pass found a name here
    return best[1], best[2]


def parse(text: str, index: MenuIndex) -> Parsed:
    allergy, raw = extract_allergy(text, index)
    t = norm(raw)
    taken = [False] * len(t)
    spans = _find(t, index.item_names, taken)  # type: ignore[arg-type]
    dishes: list[Dish] = []
    seen_end = 0
    for n, (at, longest_stop, _entry) in enumerate(spans):
        seg_end = spans[n + 1][0] if n + 1 < len(spans) else len(t)
        item, stop = _best_item(t, at, seg_end, index)
        for k in range(stop, longest_stop):
            taken[k] = False
        dish = Dish(item=item)
        # options in this dish's own text
        opt_taken = list(taken)
        found = _find(t, index.options_for(item), opt_taken, stop, seg_end)  # type: ignore[arg-type]
        by_group: dict[uuid.UUID, list[CafeOption]] = {}
        for _, _, (_, opt, note) in found:  # type: ignore[misc]
            if opt in by_group.get(opt.group_id, []):
                if note:
                    dish.notes.append(note)
                continue
            by_group.setdefault(opt.group_id, []).append(opt)
            if note and note != opt.name:
                dish.notes.append(note)
        for gid, opts in by_group.items():
            group = index.groups.get(gid)
            if group is not None and not group.multi and len(opts) > 1:
                dish.conflicts.append(group)
            dish.options.extend(opts)
        # option words of other dishes ("กุ้ง", "กลับบ้าน" after a dish without those choices) are reported, never dropped
        # silently; "ไม่ใส่…" phrases become kitchen notes below instead
        offered = set(index.item_groups.get(item.id, []))
        for _, _, (spoken, opt, _n) in _find(t, index.option_names, list(opt_taken), stop, seg_end):  # type: ignore[misc]
            if opt.group_id not in offered and not spoken.startswith("ไม่") and opt.name not in dish.unplaced:
                dish.unplaced.append(opt.name)
        rest = _blank(t, opt_taken)[stop:seg_end]
        dish.notes.extend(_neg_notes(rest))
        # quantity: "2จาน" / "จานนึง" in its own text, or a number just before its name ("สองกะเพรา")
        q_text = rest.replace("|", " ")
        if (m := QTY_AFTER.search(q_text)) or (m := QTY_UNIT_FIRST.search(q_text)):
            dish.quantity, dish.quantity_said = max(1, min(_num(m.group(1)), 20)), True
        elif m := QTY_BEFORE.search(_blank(t, taken)[seen_end:at].replace("|", "")):
            dish.quantity, dish.quantity_said = max(1, min(_num(m.group(1)), 20)), True
        before = t[seen_end:at]
        before = re.sub(r"(ครับ|ค่ะ|คะ|นะ|ขอ|ช่วย|แล้วก็|แล้ว|อีก)+$", "", before)
        dish.remove = bool(REMOVE_BEFORE.search(before) or REMOVE_AFTER.match(rest.replace("|", "")))
        dish.update = not dish.remove and bool(UPDATE.search(before + rest))
        dishes.append(dish)
        seen_end = seg_end
    whole = norm(text)
    if dishes:
        if all(d.remove for d in dishes):
            action: Action = "remove"
        elif any(d.update for d in dishes):
            action = "update"
        elif PRICE_Q.search(whole) and not re.search(r"สั่ง|ขอ|เอา", whole):
            action = "search"
        else:
            action = "add"
        return Parsed(action, dishes, allergy=allergy)
    # no dish named: an answer to Mira's question, a command about the cart, or not understood
    loose_taken = [False] * len(t)
    loose = [entry[1] for _, _, entry in _find(t, index.option_names, loose_taken)]  # type: ignore[arg-type]
    loose_notes = [entry[2] for _, _, entry in _find(t, index.option_names, [False] * len(t)) if entry[2]]  # type: ignore[arg-type]
    loose_notes += _neg_notes(_blank(t, loose_taken))
    if CLEAR.search(whole):
        action = "clear"
    elif loose:
        action = "add"
    elif SUBMIT.search(whole):
        action = "submit"
    elif READ.search(whole):
        action = "read"
    elif MENU_Q.search(whole):
        action = "search"
    else:
        action = "none"
    return Parsed(action, [], loose_options=list(dict.fromkeys(loose)), loose_notes=loose_notes, allergy=allergy)

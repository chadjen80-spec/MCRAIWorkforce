"""Mira's AI-team commands ("ให้ทีม AI ประชุมเรื่อง …", "ประชุมถึงไหนแล้ว", "สรุปการประชุมล่าสุด", "หยุดประชุม").

Same contract as the Quote-to-Cash and café assistants: the text is classified with fixed rules (no AI, no cost), questions
are answered from real meeting records, and anything that spends money or changes state (starting a meeting, stopping
one, creating a starter team) comes back as `confirm` and runs only after a person says yes. `intent: null` means
"not a meeting command" (or the feature is off): Mira then carries on with her other flows.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import Principal
from app.errors import AppError
from app.meetings import api as meetings_api
from app.meetings.models import AiTeam, Meeting, MeetingMessage, MeetingStatus
from app.models import AuditLog

router = APIRouter(prefix="/v1/ai-team", tags=["ai-team"])

Intent = Literal["start_meeting", "meeting_status", "meeting_minutes", "stop_meeting", "list_teams"]

# ---- classification (fixed rules) ---------------------------------------------------------------------------------
_TEAM_TH = r"ทีม(?:ai|เอไอ|เอเจนต์|agent|เอเจ้นท์)|(?:ai|เอไอ)เอเจนต์|เอเจนต์"
_TEAM_EN = r"\bai[- ]?(?:team|agents?)\b|\bteam of (?:ai )?agents\b"
# A request to *make* something (a document of minutes, a poster for a meeting) is creative work, not this.
_CREATIVE = re.compile(r"สร้าง(?!ทีม)|เขียน|โปสเตอร์|pdf|docx|แคปชัน|วิดีโอ|\b(?:create|write|draft|poster|caption|video)\b", re.I)

_RULES_TH: list[tuple[Intent, re.Pattern[str]]] = [
    ("stop_meeting", re.compile(r"(?:หยุด|ยุติ|จบ|ปิด|ยกเลิก)(?:การ)?ประชุม")),
    ("meeting_minutes", re.compile(r"(?:สรุป|รายงาน|มติ|บันทึก)(?:ผล)?(?:การ|ของ|ที่)?ประชุม|ประชุม.{0,20}(?:สรุป|มติ|ตกลงอะไร|ได้ข้อสรุป)")),
    ("meeting_status", re.compile(r"ประชุม.{0,20}(?:ถึงไหน|คืบหน้า|สถานะ|เสร็จ(?:หรือ)?ยัง|เป็นไง|เป็นยังไง|อยู่ไหน)|สถานะ(?:การ)?ประชุม")),
    ("list_teams", re.compile(rf"(?:{_TEAM_TH}).{{0,20}}(?:มีใคร|ใครบ้าง|สมาชิก)|สมาชิก(?:{_TEAM_TH})")),
    ("start_meeting", re.compile(rf"(?:{_TEAM_TH}).{{0,30}}ประชุม|ประชุม(?:{_TEAM_TH})|^(?:เริ่ม|เปิด|จัด|ขอ)?(?:การ)?ประชุม.{{0,10}}(?:เรื่อง|หัวข้อ)")),
]
_RULES_EN: list[tuple[Intent, re.Pattern[str]]] = [
    ("stop_meeting", re.compile(r"\b(?:stop|end|close|cancel)\b.{0,15}\bmeeting\b")),
    ("meeting_minutes", re.compile(r"\bminutes\b|\bmeeting summary\b"
                                   r"|\bsummari[sz]e (?:the |that |our )?(?:last |latest )?meeting\b"
                                   r"|\bwhat did (?:the )?(?:ai )?team (?:decide|agree)")),
    ("meeting_status", re.compile(r"\bmeeting status\b|\bhow(?:'s| is) the meeting\b"
                                  r"|\bis the meeting (?:done|over|finished)\b|\bwhere is the meeting\b")),
    ("list_teams", re.compile(rf"(?:{_TEAM_EN}).{{0,20}}\b(?:members|who)\b|\bwho(?:'s| is) (?:in|on) the (?:ai )?team\b")),
    ("start_meeting", re.compile(rf"(?:{_TEAM_EN}).{{0,30}}\bmeet|\bteam meeting\b"
                                 r"|\b(?:hold|start|run|have|call) (?:a|an|the) (?:ai )?(?:team )?meeting\b")),
]
_TOPIC = re.compile(r"(?:เรื่อง|หัวข้อ|ในประเด็น|เกี่ยวกับ|\babout\b|\bon the topic of\b|\bregarding\b|\bon\b|:)\s*(.+)$", re.I | re.S)


def classify(text: str) -> tuple[Intent | None, str]:
    """(intent, topic). The topic is the words after "เรื่อง / หัวข้อ / about / on", as said."""
    low = text.strip().lower()
    th = re.sub(r"\s+", "", low)
    en = re.sub(r"\s+", " ", low)
    intent: Intent | None = None
    for name, rx in _RULES_TH:
        if rx.search(th):
            intent = name
            break
    if intent is None:
        for name, rx in _RULES_EN:
            if rx.search(en):
                intent = name
                break
    if intent is None:
        return None, ""
    if intent in ("meeting_minutes", "meeting_status", "start_meeting") and _CREATIVE.search(low) and not re.search(_TEAM_TH, th) \
            and not re.search(_TEAM_EN, en):
        return None, ""  # "สร้างเอกสารสรุปการประชุมผู้ถือหุ้น PDF" is a creative job
    topic = ""
    if intent == "start_meeting":
        m = _TOPIC.search(text.strip())
        topic = m.group(1).strip(" .,!?\"'“”") if m else ""
        topic = re.sub(r"(?:\s*(?:ให้หน่อย|หน่อย|ด้วย|นะ|ค่ะ|คะ|ครับ|จ้ะ|จ้า|please))+\s*$", "", topic, flags=re.I).strip()
    return intent, topic[:300]


# ---- schemas ----------------------------------------------------------------------------------------------------------------
class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    language: Literal["th", "en"] = "th"


class AssistantOut(BaseModel):
    intent: str | None
    reply: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    confirm: dict[str, Any] | None = None


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start_meeting", "stop_meeting", "create_starter_team"]
    payload: dict[str, Any]
    language: Literal["th", "en"] = "th"
    idempotency_key: str | None = Field(default=None, max_length=128)


def _t(lang: str, th: str, en: str) -> str:
    return th if lang == "th" else en


def _link(m: Meeting) -> str:
    return f"/team/meetings/{m.id}"


STATUS_TH = {"queued": "รอเริ่ม", "running": "กำลังประชุม", "completed": "ประชุมเสร็จแล้ว", "stopped": "หยุดแล้ว", "failed": "ล้มเหลว"}


def _status_word(m: Meeting, lang: str) -> str:
    return STATUS_TH.get(m.status, m.status) if lang == "th" else m.status


# ---- helpers ------------------------------------------------------------------------------------------------------------------
def _teams(session: Session, org_id: uuid.UUID) -> list[tuple[AiTeam, list]]:
    teams = session.scalars(select(AiTeam).where(AiTeam.organization_id == org_id).order_by(AiTeam.created_at)).all()
    return [(t, meetings_api._team_agents(session, t)) for t in teams]


def _pick_team(session: Session, org_id: uuid.UUID, text: str) -> tuple[AiTeam, list] | None:
    """The team named in the text; else the one used last; else the first team with at least two members."""
    usable = [(t, a) for t, a in _teams(session, org_id) if len(a) >= 2]
    if not usable:
        return None
    low = re.sub(r"\s+", "", text.lower())
    named = [(t, a) for t, a in usable if re.sub(r"\s+", "", t.name.lower()) in low]
    if named:
        return max(named, key=lambda x: len(x[0].name))
    last = session.scalar(select(Meeting).where(Meeting.organization_id == org_id).order_by(Meeting.created_at.desc()))
    if last is not None:
        for t, a in usable:
            if t.id == last.team_id:
                return t, a
    return usable[0]


def _latest(session: Session, org_id: uuid.UUID, *, active: bool = False, with_minutes: bool = False) -> Meeting | None:
    q = select(Meeting).where(Meeting.organization_id == org_id)
    if active:
        q = q.where(Meeting.status.in_(MeetingStatus.ACTIVE))
    if with_minutes:
        q = q.where(Meeting.minutes.is_not(None))
    return session.scalar(q.order_by(Meeting.created_at.desc()))


def _short(text: str, n: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


# ---- endpoints ----------------------------------------------------------------------------------------------------------------
@router.post("/assistant", response_model=AssistantOut, summary="Mira: is this an AI-team command? (rules, no AI cost)")
def assistant(body: AssistantIn, principal: Principal = Depends(meetings_api.person), session: Session = Depends(get_db)):
    if not get_settings().ai_meetings_enabled:
        return AssistantOut(intent=None)
    intent, topic = classify(body.text)
    if intent is None:
        return AssistantOut(intent=None)
    org_id, lang = principal.organization.id, body.language

    if intent == "list_teams":
        teams = _teams(session, org_id)
        if not teams:
            return _no_team(lang)
        items = [{"title": f"{t.name}: " + ", ".join(f"{a.name} ({a.role})" for a in agents), "link": "/team"} for t, agents in teams]
        first, agents = teams[0]
        names = ", ".join(f"{a.name} {a.role}" for a in agents) or _t(lang, "ยังไม่มีสมาชิก", "no members yet")
        reply = _t(lang, f"{first.name} มี {len(agents)} คนค่ะ: {names}", f"{first.name} has {len(agents)} members: {names}.")
        if len(teams) > 1:
            reply += _t(lang, f" และยังมีอีก {len(teams) - 1} ทีมค่ะ", f" There are {len(teams) - 1} more teams.")
        return AssistantOut(intent=intent, reply=reply, data={"items": items, "link": "/team"})

    if intent == "start_meeting":
        picked = _pick_team(session, org_id, body.text)
        if picked is None:
            return _no_team(lang)
        team, agents = picked
        if len(topic) < 3:
            return AssistantOut(intent=intent, data={"needs": "topic", "link": "/team"}, reply=_t(
                lang, "จะให้ทีมประชุมเรื่องอะไรคะ ลองพูดว่า “ให้ทีม AI ประชุมเรื่อง โปรโมชันปีใหม่”",
                "What should the team meet about? Try “AI team, hold a meeting about the New Year promotion”."))
        s = get_settings()
        names = ", ".join(a.name for a in agents)
        budget = float(s.meeting_default_budget_usd)
        reply = _t(lang, f"ให้{team.name} ประชุมเรื่อง “{topic}” ใช่ไหมคะ ผู้เข้าประชุม: {names} ประชุมไม่เกิน 3 รอบ งบไม่เกิน ${budget:.2f}",
                   f"Start a meeting of {team.name} on “{topic}”? Attendees: {names}. Up to 3 rounds, at most ${budget:.2f}.")
        return AssistantOut(intent=intent, reply=reply,
                            data={"team": team.name, "topic": topic, "link": "/team",
                                  "items": [{"title": f"{a.avatar} {a.name} · {a.role}"} for a in agents]},
                            confirm={"action": "start_meeting", "payload": {"team_id": str(team.id), "topic": topic,
                                                                            "attendee_ids": [str(a.id) for a in agents]}})

    if intent == "stop_meeting":
        m = _latest(session, org_id, active=True)
        if m is None or m.stop_requested:
            return AssistantOut(intent=intent, reply=_t(lang, "ตอนนี้ไม่มีการประชุมที่กำลังดำเนินอยู่ค่ะ", "No meeting is running right now."))
        started = m.status == MeetingStatus.RUNNING
        return AssistantOut(intent=intent, data={"link": _link(m)},
                            reply=_t(lang, f"หยุดการประชุมเรื่อง “{m.topic}” ใช่ไหมคะ "
                                           + ("ระบบจะสรุปรายงานจากที่คุยไปแล้วให้" if started else "การประชุมยังไม่เริ่ม จะยกเลิกเลยค่ะ"),
                                     f"Stop the meeting on “{m.topic}”? "
                                     + ("I'll still write minutes from what was said." if started
                                        else "It hasn't started, so it will be cancelled.")),
                            confirm={"action": "stop_meeting", "payload": {"meeting_id": str(m.id)}})

    if intent == "meeting_status":
        m = _latest(session, org_id, active=True) or _latest(session, org_id)
        if m is None:
            return AssistantOut(intent=intent, data={"link": "/team"}, reply=_t(lang, "ยังไม่มีการประชุมค่ะ", "There are no meetings yet."))
        last = session.scalar(select(MeetingMessage).where(MeetingMessage.meeting_id == m.id, MeetingMessage.kind.in_(("agent", "facilitator")))
                              .order_by(MeetingMessage.seq.desc()))
        if m.status in MeetingStatus.ACTIVE:
            reply = _t(lang, f"การประชุมเรื่อง “{m.topic}” {_status_word(m, lang)} รอบที่ {min(m.rounds_done + 1, m.max_rounds)} จาก {m.max_rounds}",
                       f"The meeting on “{m.topic}” is {m.status}: round {min(m.rounds_done + 1, m.max_rounds)} of {m.max_rounds}.")
            if last is not None:
                reply += _t(lang, f" ล่าสุด{last.speaker}พูดว่า “{_short(last.content)}”", f" Latest, {last.speaker}: “{_short(last.content)}”")
        else:
            reply = _t(lang, f"การประชุมล่าสุดเรื่อง “{m.topic}” {_status_word(m, lang)} ใช้ไป ${float(m.cost_usd):.4f}",
                       f"The latest meeting, on “{m.topic}”, is {m.status}. It cost ${float(m.cost_usd):.4f}.")
            if m.minutes:
                reply += _t(lang, " ถามได้เลยค่ะว่า “สรุปการประชุมล่าสุด”", " Ask me “summarise the last meeting” for the minutes.")
        return AssistantOut(intent=intent, reply=reply, data={"link": _link(m), "status": m.status, "meeting_id": str(m.id)})

    # meeting_minutes
    m = _latest(session, org_id, with_minutes=True)
    if m is None or not m.minutes:
        running = _latest(session, org_id, active=True)
        return AssistantOut(intent=intent, data={"link": _link(running) if running else "/team"}, reply=_t(
            lang, "ยังไม่มีรายงานการประชุมค่ะ" + (" การประชุมยังไม่จบ" if running else ""),
            "There are no minutes yet." + (" A meeting is still running." if running else "")))
    mins = m.minutes
    decisions = [d for d in mins.get("decisions", [])][:3]
    actions = mins.get("action_items", [])
    reply = _t(lang, f"สรุปการประชุมเรื่อง “{m.topic}”: {_short(mins.get('summary', ''), 300)}",
               f"Minutes of “{m.topic}”: {_short(mins.get('summary', ''), 300)}")
    if decisions:
        reply += _t(lang, " มติ: ", " Decisions: ") + "; ".join(_short(d, 120) for d in decisions)
    if actions:
        reply += _t(lang, f" มีงานที่ต้องทำต่อ {len(actions)} ข้อ ดูและสั่งเป็นงานได้ที่หน้าประชุมค่ะ",
                    f" There are {len(actions)} action items; open the meeting to turn them into work.")
    items = [{"title": f"{a.get('owner', '')}: {a.get('title', '')}", "link": _link(m)} for a in actions]
    return AssistantOut(intent=intent, reply=reply, data={"link": _link(m), "items": items, "meeting_id": str(m.id)})


def _no_team(lang: str) -> AssistantOut:
    return AssistantOut(intent="list_teams", data={"link": "/team"}, reply=_t(
        lang, "ยังไม่มีทีม AI ค่ะ สร้างทีมการตลาดตั้งต้น 4 คนให้เลยไหมคะ",
        "There is no AI team yet. Shall I create a four-member starter marketing team?"),
        confirm={"action": "create_starter_team", "payload": {}})


def _already_started(session: Session, org_id: uuid.UUID, key: str) -> Meeting | None:
    rows = session.scalars(select(AuditLog).where(AuditLog.organization_id == org_id, AuditLog.action == "meeting.created")
                           .order_by(AuditLog.created_at.desc()).limit(50))
    for row in rows:
        if (row.detail or {}).get("idempotency_key") == key:
            return session.get(Meeting, uuid.UUID(row.detail["meeting_id"]))
    return None


@router.post("/assistant/confirm", response_model=AssistantOut, summary="Mira: a person said yes; run the proposal")
def assistant_confirm(body: ConfirmIn, principal: Principal = Depends(meetings_api.person), session: Session = Depends(get_db),
                      idempotency_key: str | None = Header(default=None, max_length=128)):
    meetings_api._enabled()
    lang, org_id = body.language, principal.organization.id
    key = body.idempotency_key or idempotency_key
    if body.action == "create_starter_team":
        team = meetings_api.create_starter(meetings_api.StarterIn(language=lang), principal, session)
        names = ", ".join(f"{a.name} {a.role}" for a in team.agents)
        return AssistantOut(intent="create_starter_team", data={"link": "/team", "team_id": str(team.id)}, reply=_t(
            lang, f"สร้าง{team.name} แล้วค่ะ: {names} สั่งให้ประชุมได้เลย เช่น “ให้ทีม AI ประชุมเรื่อง โปรโมชันปีใหม่”",
            f"Created {team.name}: {names}. You can now say “AI team, hold a meeting about the New Year promotion”."))
    if body.action == "stop_meeting":
        try:
            mid = uuid.UUID(str(body.payload.get("meeting_id")))
        except ValueError as exc:
            raise AppError(422, "VALIDATION_ERROR", "meeting_id is required") from exc
        out = meetings_api.stop_meeting(mid, principal, session)
        reply = (_t(lang, "ยกเลิกการประชุมแล้วค่ะ", "The meeting is cancelled.") if out.status == MeetingStatus.STOPPED
                 else _t(lang, "สั่งหยุดแล้วค่ะ จะจบหลังคนที่กำลังพูดอยู่ แล้วสรุปรายงานให้", "Stopping after the current speaker; minutes will follow."))
        return AssistantOut(intent="stop_meeting", data={"link": f"/team/meetings/{out.id}", "status": out.status}, reply=reply)
    # start_meeting
    if key and (existing := _already_started(session, org_id, key)) is not None:
        return AssistantOut(intent="start_meeting", data={"link": _link(existing), "meeting_id": str(existing.id)},
                            reply=_t(lang, "เริ่มประชุมไปแล้วค่ะ", "That meeting has already started."))
    try:
        req = meetings_api.MeetingIn(team_id=uuid.UUID(str(body.payload.get("team_id"))), topic=str(body.payload.get("topic", "")),
                                     attendee_ids=[uuid.UUID(str(x)) for x in body.payload.get("attendee_ids", [])], language=lang)
    except (ValueError, TypeError) as exc:
        raise AppError(422, "VALIDATION_ERROR", f"Invalid meeting proposal: {exc}") from exc
    out = meetings_api.start_meeting(req, principal, session, idempotency_key=key)
    return AssistantOut(intent="start_meeting", data={"link": f"/team/meetings/{out.id}", "meeting_id": str(out.id)}, reply=_t(
        lang, f"เริ่มประชุมเรื่อง “{out.topic}” แล้วค่ะ กดเปิดดูเพื่อตามการประชุมสดได้เลย ถามฉันได้ว่า “ประชุมถึงไหนแล้ว”",
        f"The meeting on “{out.topic}” has started. Open it to watch live, or ask me “how is the meeting going?”."))

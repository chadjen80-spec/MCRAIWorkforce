"""AI team and meeting API (/v1/ai-team). Signed-in people only: meetings spend money and turn into work."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.config import get_settings
from app.db import get_db, utcnow
from app.deps import Principal, get_principal, rate_limited
from app.errors import AppError, conflict, forbidden, not_found
from app.meetings import engine
from app.meetings.models import AiTeam, AiTeamAgent, Meeting, MeetingMessage, MeetingStatus
from app.models import Job
from app.providers.config import resolve_openai
from app.services import orchestrator
from app.services.budget import committed_this_month


def _enabled() -> None:
    if not get_settings().ai_meetings_enabled:
        raise AppError(404, "FEATURE_DISABLED", "AI team meetings are not enabled on this server")


def person(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.user is None:
        raise forbidden("AI team meetings are available to signed-in people only")
    return principal


router = APIRouter(prefix="/v1/ai-team", tags=["ai-team"], dependencies=[Depends(_enabled)])

COLORS = ("cyan", "violet", "amber", "emerald", "rose", "sky", "lime", "orange")


# ---- schemas -----------------------------------------------------------------------------------------------
class AgentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=120)
    persona: str = Field(default="", max_length=3000)
    model: str = Field(default="", max_length=64)
    avatar: str = Field(default="", max_length=16)
    color: str = Field(default="", max_length=16)

    @field_validator("name", "role", "persona", "avatar")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class AgentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    role: str | None = Field(default=None, min_length=1, max_length=120)
    persona: str | None = Field(default=None, max_length=3000)
    model: str | None = Field(default=None, max_length=64)
    avatar: str | None = Field(default=None, max_length=16)
    color: str | None = Field(default=None, max_length=16)


class AgentOut(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    role: str
    persona: str
    model: str
    avatar: str
    color: str


class TeamIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    agents: list[AgentIn] = Field(default_factory=list, max_length=12)


class TeamPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class TeamOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    agents: list[AgentOut]
    meetings: int
    created_at: datetime


class StarterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["th", "en"] = "th"


class MeetingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_id: uuid.UUID
    topic: str = Field(min_length=3, max_length=300)
    agenda: str = Field(default="", max_length=4000)
    attendee_ids: list[uuid.UUID] = Field(min_length=2, max_length=8)
    language: Literal["th", "en"] = "th"
    max_rounds: int = Field(default=3, ge=1)
    max_tokens: int | None = Field(default=None, ge=2000)
    budget_usd: Decimal | None = Field(default=None, gt=0)
    facilitator_model: str = Field(default="", max_length=64)

    @field_validator("topic", "agenda")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class CommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=1500)


class ActionJobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool  # must be true: the person has seen and accepted the work order
    command: str = Field(min_length=5, max_length=4000)
    agents: list[Literal["content", "image", "document", "video"]] = Field(min_length=1, max_length=4)
    language: Literal["th", "en"] = "th"


class MessageOut(BaseModel):
    seq: int
    round: int
    kind: str
    agent_id: uuid.UUID | None
    speaker: str
    content: str
    tokens: int
    cost_usd: float
    created_at: datetime


class MeetingOut(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    team_name: str
    topic: str
    agenda: str
    language: str
    attendees: list[dict[str, Any]]
    facilitator_model: str
    status: str
    stop_requested: bool
    max_rounds: int
    max_tokens: int
    budget_usd: float
    rounds_done: int
    tokens_used: int
    cost_usd: float
    end_reason: str | None
    is_demo: bool
    minutes: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    messages: list[MessageOut] = []


class MeetingList(BaseModel):
    items: list[MeetingOut]
    total: int


# ---- helpers -------------------------------------------------------------------------------------------------
def _agent_out(a: AiTeamAgent) -> AgentOut:
    return AgentOut(id=a.id, team_id=a.team_id, name=a.name, role=a.role, persona=a.persona, model=a.model,
                    avatar=a.avatar, color=a.color)


def _team(session: Session, org_id: uuid.UUID, team_id: uuid.UUID) -> AiTeam:
    team = session.scalar(select(AiTeam).where(AiTeam.id == team_id, AiTeam.organization_id == org_id))
    if team is None:
        raise not_found("Team")
    return team


def _team_agents(session: Session, team: AiTeam) -> list[AiTeamAgent]:
    return list(session.scalars(select(AiTeamAgent).where(
        AiTeamAgent.team_id == team.id, AiTeamAgent.organization_id == team.organization_id, AiTeamAgent.archived.is_(False))
        .order_by(AiTeamAgent.sort, AiTeamAgent.created_at)))


def _team_out(session: Session, team: AiTeam) -> TeamOut:
    n = session.scalar(select(func.count()).select_from(Meeting).where(Meeting.team_id == team.id)) or 0
    return TeamOut(id=team.id, name=team.name, description=team.description,
                   agents=[_agent_out(a) for a in _team_agents(session, team)], meetings=n, created_at=team.created_at)


def allowed_models(session: Session, org_id: uuid.UUID) -> tuple[list[str], str]:
    """Models a team member may use: those with a known price (so cost limits are exact) plus the configured default."""
    s = get_settings()
    cfg = resolve_openai(session, org_id)
    default = cfg.model if cfg else s.openai_model
    extra = [cfg.content_model] if cfg and cfg.content_model else []
    return list(dict.fromkeys([default, *extra, *s.llm_model_prices])), default


def _check_model(session: Session, org_id: uuid.UUID, model: str) -> str:
    model = model.strip()
    if model and model not in allowed_models(session, org_id)[0]:
        raise AppError(422, "VALIDATION_ERROR", f"Unknown model '{model}'. Choose one from the list.",
                       {"fields": [{"field": "model", "message": "unknown model"}]})
    return model


def _color(index: int, wanted: str) -> str:
    return wanted if wanted in COLORS else COLORS[index % len(COLORS)]


def _add_agent(session: Session, team: AiTeam, body: AgentIn, index: int) -> AiTeamAgent:
    if session.scalar(select(AiTeamAgent).where(AiTeamAgent.team_id == team.id, AiTeamAgent.name == body.name,
                                                AiTeamAgent.archived.is_(False))):
        raise conflict(f"The team already has a member named '{body.name}'")
    agent = AiTeamAgent(organization_id=team.organization_id, team_id=team.id, name=body.name, role=body.role,
                        persona=body.persona, model=_check_model(session, team.organization_id, body.model),
                        avatar=body.avatar or body.name[:1].upper(), color=_color(index, body.color), sort=index)
    session.add(agent)
    session.flush()
    return agent


def meeting_out(session: Session, m: Meeting, *, after_seq: int | None = None, with_messages: bool = True) -> MeetingOut:
    team = session.get(AiTeam, m.team_id)
    msgs: list[MeetingMessage] = []
    if with_messages:
        q = select(MeetingMessage).where(MeetingMessage.meeting_id == m.id, MeetingMessage.organization_id == m.organization_id)
        if after_seq is not None:
            q = q.where(MeetingMessage.seq > after_seq)
        msgs = list(session.scalars(q.order_by(MeetingMessage.seq)))
    return MeetingOut(
        id=m.id, team_id=m.team_id, team_name=team.name if team else "", topic=m.topic, agenda=m.agenda, language=m.language,
        attendees=m.attendees, facilitator_model=m.facilitator_model, status=m.status, stop_requested=m.stop_requested,
        max_rounds=m.max_rounds, max_tokens=m.max_tokens, budget_usd=float(m.budget_usd), rounds_done=m.rounds_done,
        tokens_used=m.tokens_used, cost_usd=float(m.cost_usd), end_reason=m.end_reason, is_demo=m.is_demo, minutes=m.minutes,
        error_code=m.error_code, error_message=m.error_message, created_at=m.created_at, started_at=m.started_at,
        finished_at=m.finished_at,
        messages=[MessageOut(seq=x.seq, round=x.round, kind=x.kind, agent_id=x.agent_id, speaker=x.speaker, content=x.content,
                             tokens=x.tokens, cost_usd=float(x.cost_usd), created_at=x.created_at) for x in msgs],
    )


def _meeting(session: Session, org_id: uuid.UUID, meeting_id: uuid.UUID) -> Meeting:
    m = session.scalar(select(Meeting).where(Meeting.id == meeting_id, Meeting.organization_id == org_id))
    if m is None:
        raise not_found("Meeting")
    return m


# ---- configuration ---------------------------------------------------------------------------------------------
@router.get("/config", summary="Models and limits for teams and meetings")
def config(principal: Principal = Depends(person), session: Session = Depends(get_db)) -> dict[str, Any]:
    s = get_settings()
    models, default = allowed_models(session, principal.organization.id)
    return {
        "enabled": True, "models": models, "default_model": default,
        "provider_configured": resolve_openai(session, principal.organization.id) is not None, "demo_mode": s.demo_mode,
        "limits": {"max_rounds": s.meeting_max_rounds_limit, "max_tokens": s.meeting_max_tokens_limit,
                   "max_budget_usd": float(s.meeting_max_budget_usd), "max_attendees": 8},
        "defaults": {"max_rounds": 3, "max_tokens": s.meeting_default_max_tokens,
                     "budget_usd": float(s.meeting_default_budget_usd)},
    }


# ---- teams -----------------------------------------------------------------------------------------------------
@router.get("/teams", response_model=list[TeamOut])
def list_teams(principal: Principal = Depends(person), session: Session = Depends(get_db)):
    teams = session.scalars(select(AiTeam).where(AiTeam.organization_id == principal.organization.id).order_by(AiTeam.created_at))
    return [_team_out(session, t) for t in teams]


@router.post("/teams", response_model=TeamOut, status_code=201)
def create_team(body: TeamIn, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    org = principal.organization
    if session.scalar(select(AiTeam).where(AiTeam.organization_id == org.id, AiTeam.name == body.name.strip())):
        raise conflict(f"A team named '{body.name.strip()}' already exists")
    team = AiTeam(organization_id=org.id, name=body.name.strip(), description=body.description.strip())
    session.add(team)
    session.flush()
    for i, a in enumerate(body.agents):
        _add_agent(session, team, a, i)
    orchestrator.audit(session, org.id, "ai_team.created", principal.actor,
                       detail={"team_id": str(team.id), "agents": [a.name for a in body.agents]})
    session.commit()
    return _team_out(session, team)


STARTER: dict[str, dict[str, Any]] = {
    "th": {
        "name": "ทีมการตลาด AI", "description": "ทีมตั้งต้นสำหรับวางแผนแคมเปญและโปรโมชันของร้าน",
        "agents": [
            ("ฟ้า", "นักวางแผนการตลาด", "🧭", "วางแผนแคมเปญจากเป้าหมายธุรกิจ เลือกกลุ่มเป้าหมายและช่องทาง (Facebook, LINE OA, TikTok) คิดเป็นขั้นตอนและวัดผลได้"),
            ("ต้น", "นักเขียนคอนเทนต์", "✍️", "เขียนแคปชันและข้อความโฆษณาภาษาไทยที่เป็นธรรมชาติ เสนอไอเดียคอนเทนต์ที่ลูกค้าคนไทยอยากอ่านและแชร์"),
            ("พลอย", "นักวิเคราะห์การเงิน", "📊", "ดูต้นทุน งบประมาณ และผลตอบแทน ถามหาตัวเลขที่ต้องใช้ตัดสินใจ เตือนเมื่อแผนเสี่ยงขาดทุน"),
            ("เก่ง", "ผู้ตรวจสอบคุณภาพ (QA)", "🛡️", "ตรวจว่าแผนและข้อความถูกต้อง ไม่เกินจริง ไม่ผิดกฎโฆษณาและ PDPA และตรงกับข้อมูลธุรกิจจริง"),
        ],
    },
    "en": {
        "name": "AI Marketing Team", "description": "A starter team for planning campaigns and promotions",
        "agents": [
            ("Nova", "Marketing planner", "🧭",
             "Plans campaigns from business goals; picks audiences and channels (Facebook, LINE OA, TikTok); thinks in measurable steps."),
            ("Max", "Copywriter", "✍️",
             "Writes natural Thai and English captions and ad copy; proposes content ideas customers want to read and share."),
            ("Pim", "Finance analyst", "📊",
             "Looks at cost, budget and return; asks for the numbers a decision needs; warns when a plan risks a loss."),
            ("Kai", "QA reviewer", "🛡️",
             "Checks that plans and copy are accurate, not exaggerated, compliant with advertising rules and PDPA, and true to the business facts."),
        ],
    },
}


@router.post("/teams/starter", response_model=TeamOut, status_code=201, summary="Create a ready-made four-member team")
def create_starter(body: StarterIn, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    spec = STARTER[body.language]
    org = principal.organization
    name = spec["name"]
    n = 2
    while session.scalar(select(AiTeam).where(AiTeam.organization_id == org.id, AiTeam.name == name)):
        name = f"{spec['name']} {n}"
        n += 1
    agents = [AgentIn(name=a[0], role=a[1], avatar=a[2], persona=a[3]) for a in spec["agents"]]
    return create_team(TeamIn(name=name, description=spec["description"], agents=agents), principal, session)


@router.patch("/teams/{team_id}", response_model=TeamOut)
def update_team(team_id: uuid.UUID, body: TeamPatch, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    team = _team(session, principal.organization.id, team_id)
    if body.name is not None and body.name.strip() != team.name:
        if session.scalar(select(AiTeam).where(AiTeam.organization_id == team.organization_id, AiTeam.name == body.name.strip())):
            raise conflict(f"A team named '{body.name.strip()}' already exists")
        team.name = body.name.strip()
    if body.description is not None:
        team.description = body.description.strip()
    orchestrator.audit(session, team.organization_id, "ai_team.updated", principal.actor, detail={"team_id": str(team.id)})
    session.commit()
    return _team_out(session, team)


@router.delete("/teams/{team_id}", status_code=204)
def delete_team(team_id: uuid.UUID, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    team = _team(session, principal.organization.id, team_id)
    if session.scalar(select(func.count()).select_from(Meeting).where(Meeting.team_id == team.id)):
        raise conflict("This team has meetings on record; it cannot be deleted")
    orchestrator.audit(session, team.organization_id, "ai_team.deleted", principal.actor,
                       detail={"team_id": str(team.id), "name": team.name})
    session.delete(team)
    session.commit()


@router.post("/teams/{team_id}/agents", response_model=AgentOut, status_code=201)
def add_agent(team_id: uuid.UUID, body: AgentIn, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    team = _team(session, principal.organization.id, team_id)
    current = _team_agents(session, team)
    if len(current) >= 12:
        raise conflict("A team can have at most 12 members")
    agent = _add_agent(session, team, body, len(current))
    orchestrator.audit(session, team.organization_id, "ai_team.agent_added", principal.actor,
                       detail={"team_id": str(team.id), "agent_id": str(agent.id), "name": agent.name, "role": agent.role})
    session.commit()
    return _agent_out(agent)


def _agent(session: Session, org_id: uuid.UUID, agent_id: uuid.UUID) -> AiTeamAgent:
    a = session.scalar(select(AiTeamAgent).where(AiTeamAgent.id == agent_id, AiTeamAgent.organization_id == org_id,
                                                 AiTeamAgent.archived.is_(False)))
    if a is None:
        raise not_found("Team member")
    return a


@router.patch("/agents/{agent_id}", response_model=AgentOut)
def update_agent(agent_id: uuid.UUID, body: AgentPatch, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    agent = _agent(session, principal.organization.id, agent_id)
    patch = body.model_dump(exclude_unset=True)
    if "model" in patch:
        patch["model"] = _check_model(session, agent.organization_id, patch["model"] or "")
    if "name" in patch:
        patch["name"] = patch["name"].strip()
        if patch["name"] != agent.name and session.scalar(select(AiTeamAgent).where(
                AiTeamAgent.team_id == agent.team_id, AiTeamAgent.name == patch["name"], AiTeamAgent.archived.is_(False))):
            raise conflict(f"The team already has a member named '{patch['name']}'")
    if "color" in patch and patch["color"] not in COLORS:
        patch["color"] = agent.color
    for k, v in patch.items():
        setattr(agent, k, v.strip() if isinstance(v, str) and k != "model" else v)
    orchestrator.audit(session, agent.organization_id, "ai_team.agent_updated", principal.actor,
                       detail={"agent_id": str(agent.id), "fields": sorted(patch)})
    session.commit()
    return _agent_out(agent)


@router.delete("/agents/{agent_id}", status_code=204)
def remove_agent(agent_id: uuid.UUID, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    agent = _agent(session, principal.organization.id, agent_id)
    agent.archived = True  # past meetings keep their attendee snapshot
    orchestrator.audit(session, agent.organization_id, "ai_team.agent_removed", principal.actor, detail={"agent_id": str(agent.id)})
    session.commit()


# ---- meetings -----------------------------------------------------------------------------------------------------
@router.get("/meetings", response_model=MeetingList)
def list_meetings(limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0),
                  team_id: uuid.UUID | None = None, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    where = [Meeting.organization_id == principal.organization.id]
    if team_id:
        where.append(Meeting.team_id == team_id)
    total = session.scalar(select(func.count()).select_from(Meeting).where(*where)) or 0
    rows = session.scalars(select(Meeting).where(*where).order_by(Meeting.created_at.desc()).limit(limit).offset(offset))
    return MeetingList(items=[meeting_out(session, m, with_messages=False) for m in rows], total=total)


@router.post("/meetings", response_model=MeetingOut, status_code=202, summary="Start a meeting")
def start_meeting(body: MeetingIn, principal: Principal = Depends(person), session: Session = Depends(get_db),
                  idempotency_key: str | None = Header(default=None, max_length=128)):
    s = get_settings()
    org = principal.organization
    rate_limited(f"meetings:{org.id}", 10)
    team = _team(session, org.id, body.team_id)
    members = {a.id: a for a in _team_agents(session, team)}
    ids = list(dict.fromkeys(body.attendee_ids))
    missing = [str(i) for i in ids if i not in members]
    if missing:
        raise AppError(422, "VALIDATION_ERROR", "Every attendee must be a current member of the team", {"missing": missing})
    if len(ids) < 2:
        raise AppError(422, "VALIDATION_ERROR", "A meeting needs at least two attendees")
    if body.max_rounds > s.meeting_max_rounds_limit:
        raise AppError(422, "VALIDATION_ERROR", f"At most {s.meeting_max_rounds_limit} rounds")
    max_tokens = body.max_tokens or s.meeting_default_max_tokens
    if max_tokens > s.meeting_max_tokens_limit:
        raise AppError(422, "VALIDATION_ERROR", f"At most {s.meeting_max_tokens_limit} tokens")
    budget = body.budget_usd or s.meeting_default_budget_usd
    if budget > s.meeting_max_budget_usd:
        raise AppError(422, "VALIDATION_ERROR", f"A meeting budget is at most ${s.meeting_max_budget_usd}")
    facilitator_model = _check_model(session, org.id, body.facilitator_model)
    if committed_this_month(session, org.id) >= org.monthly_budget_usd > 0:
        raise AppError(402, "BUDGET_EXCEEDED", "The organization's monthly budget is exhausted")
    active = session.scalar(select(func.count()).select_from(Meeting).where(
        Meeting.organization_id == org.id, Meeting.status.in_(MeetingStatus.ACTIVE))) or 0
    if active >= s.meeting_max_active_per_org:
        raise conflict(f"{active} meetings are already running; wait for one to finish or stop it")
    attendees = [{"id": str(a.id), "name": a.name, "role": a.role, "persona": a.persona, "model": a.model,
                  "avatar": a.avatar, "color": a.color} for a in (members[i] for i in ids)]
    m = Meeting(organization_id=org.id, team_id=team.id, created_by_user_id=principal.user.id if principal.user else None,
                topic=body.topic, agenda=body.agenda, language=body.language, attendees=attendees,
                facilitator_model=facilitator_model, max_rounds=body.max_rounds, max_tokens=max_tokens, budget_usd=budget,
                status=MeetingStatus.QUEUED, lease_expires_at=utcnow() + timedelta(seconds=s.task_queue_redelivery_seconds))
    session.add(m)
    session.flush()
    orchestrator.audit(session, org.id, "meeting.created", principal.actor,
                       detail={"meeting_id": str(m.id), "team_id": str(team.id), "attendees": [a["name"] for a in attendees],
                               "max_rounds": m.max_rounds, "max_tokens": m.max_tokens, "budget_usd": str(budget),
                               **({"idempotency_key": idempotency_key} if idempotency_key else {})})
    session.commit()
    engine.send_meeting(m.id)
    session.refresh(m)
    return meeting_out(session, m)


@router.get("/meetings/{meeting_id}", response_model=MeetingOut)
def get_meeting(meeting_id: uuid.UUID, after_seq: int | None = Query(default=None, ge=0),
                principal: Principal = Depends(person), session: Session = Depends(get_db)):
    return meeting_out(session, _meeting(session, principal.organization.id, meeting_id), after_seq=after_seq)


@router.post("/meetings/{meeting_id}/comments", response_model=MessageOut, status_code=201,
             summary="Add a person's comment; the next speakers read it")
def add_comment(meeting_id: uuid.UUID, body: CommentIn, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    m = _meeting(session, principal.organization.id, meeting_id)
    if m.status not in MeetingStatus.ACTIVE or m.stop_requested:
        raise conflict("The meeting has ended; comments can no longer be added")
    assert principal.user is not None
    who = principal.user.full_name or principal.user.email.split("@")[0]
    msg = engine.add_message(session, m, kind="user", speaker=who, content=body.text, round_no=m.rounds_done + 1)
    orchestrator.audit(session, m.organization_id, "meeting.comment", principal.actor, detail={"meeting_id": str(m.id), "seq": msg.seq})
    session.commit()
    return MessageOut(seq=msg.seq, round=msg.round, kind=msg.kind, agent_id=None, speaker=msg.speaker, content=msg.content,
                      tokens=0, cost_usd=0.0, created_at=msg.created_at)


@router.post("/meetings/{meeting_id}/stop", response_model=MeetingOut, summary="Stop the meeting after the current turn")
def stop_meeting(meeting_id: uuid.UUID, principal: Principal = Depends(person), session: Session = Depends(get_db)):
    m = _meeting(session, principal.organization.id, meeting_id)
    if m.status in MeetingStatus.TERMINAL:
        return meeting_out(session, m)
    m.stop_requested = True
    if m.status == MeetingStatus.QUEUED and m.started_at is None:
        # Never started: nothing to summarise.
        m.status, m.end_reason, m.finished_at, m.lease_expires_at = MeetingStatus.STOPPED, "stopped_by_user", utcnow(), None
    orchestrator.audit(session, m.organization_id, "meeting.stop_requested", principal.actor, detail={"meeting_id": str(m.id)})
    session.commit()
    return meeting_out(session, m)


@router.post("/meetings/{meeting_id}/action-items/{item_id}/job", status_code=201,
             summary="Turn a confirmed action item into a creative job (needs confirm=true)")
def action_item_to_job(meeting_id: uuid.UUID, item_id: str, body: ActionJobIn, principal: Principal = Depends(person),
                       session: Session = Depends(get_db)) -> dict[str, Any]:
    if not body.confirm:
        raise AppError(422, "CONFIRMATION_REQUIRED", "Confirm the work order before it becomes a job")
    org = principal.organization
    m = _meeting(session, org.id, meeting_id)
    items = list((m.minutes or {}).get("action_items") or [])
    item = next((i for i in items if i.get("id") == item_id), None)
    if item is None:
        raise not_found("Action item")
    if item.get("job_id"):
        job = session.get(Job, uuid.UUID(item["job_id"]))
        return {"job_id": item["job_id"], "status": job.status if job else None, "created": False}
    if committed_this_month(session, org.id) >= org.monthly_budget_usd > 0:
        raise AppError(402, "BUDGET_EXCEEDED", "The organization's monthly budget is exhausted")
    job, _created = orchestrator.create_job(
        session, org, command=body.command.strip(), agents=list(dict.fromkeys(body.agents)),
        budget_limit_usd=Decimal(org.default_job_budget_usd), language=body.language, aspect_ratio="16:9",
        require_approval=True, data_classification="internal", project=orchestrator.default_project(session, org),
        auto_start=True, idempotency_key=f"meeting:{m.id}:{item_id}", user_id=principal.user.id if principal.user else None,
        actor=principal.actor, options={"source": {"meeting_id": str(m.id), "action_item_id": item_id}},
    )
    item["job_id"] = str(job.id)
    m.minutes = {**(m.minutes or {}), "action_items": items}
    flag_modified(m, "minutes")
    orchestrator.audit(session, org.id, "meeting.action_item_to_job", principal.actor, job_id=job.id,
                       detail={"meeting_id": str(m.id), "action_item_id": item_id, "title": item.get("title", "")[:200]})
    session.commit()
    return {"job_id": str(job.id), "status": job.status, "created": True}

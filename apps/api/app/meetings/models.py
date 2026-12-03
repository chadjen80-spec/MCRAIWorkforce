"""AI team and meeting tables. Every row carries organization_id and every query filters on it."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UtcDateTime, utcnow

Money = Numeric(14, 6)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class MeetingStatus:
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"  # the facilitator closed the meeting (or the round limit was reached)
    STOPPED = "stopped"  # a person stopped it, or a cost/token limit ended it early
    FAILED = "failed"

    ACTIVE = frozenset({QUEUED, RUNNING})
    TERMINAL = frozenset({COMPLETED, STOPPED, FAILED})


class AiTeam(Base):
    __tablename__ = "ai_teams"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_ai_team_org_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class AiTeamAgent(Base):
    """One member of an AI team: who it is (name, role, persona) and which model it thinks with."""

    __tablename__ = "ai_team_agents"
    # Names are unique among a team's current members (checked in the API; removed members are archived).
    __table_args__ = (Index("ix_ai_team_agents_org_team", "organization_id", "team_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_teams.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(120))
    persona: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(64), default="")  # "" = the organization's default chat model
    avatar: Mapped[str] = mapped_column(String(16), default="")  # one emoji (or short text) shown beside its name
    color: Mapped[str] = mapped_column(String(16), default="")  # accent key for the UI (e.g. "cyan")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class Meeting(Base):
    __tablename__ = "ai_meetings"
    __table_args__ = (
        Index("ix_ai_meetings_org_created", "organization_id", "created_at"),
        Index("ix_ai_meetings_status_lease", "status", "lease_expires_at"),
        CheckConstraint("max_rounds >= 1", name="ck_ai_meeting_rounds"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_teams.id", ondelete="RESTRICT"), index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    topic: Mapped[str] = mapped_column(String(300))
    agenda: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(8), default="th")
    # The attendees as they were when the meeting started (a later edit of an agent does not rewrite history).
    attendees: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    facilitator_model: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default=MeetingStatus.QUEUED)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # Limits: rounds (each attendee speaks once per round), tokens (input + output) and money.
    max_rounds: Mapped[int] = mapped_column(Integer, default=3)
    max_tokens: Mapped[int] = mapped_column(Integer, default=60000)
    budget_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.5"))
    rounds_done: Mapped[int] = mapped_column(Integer, default=0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    minutes: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Liveness: the runner extends the lease after every turn; the reaper resumes a meeting whose runner died.
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class MeetingMessage(Base):
    """One utterance in the transcript: an attendee, the facilitator, a person's comment or a system note."""

    __tablename__ = "ai_meeting_messages"
    __table_args__ = (UniqueConstraint("meeting_id", "seq", name="uq_ai_meeting_message_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    meeting_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_meetings.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    round: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(16))  # agent | facilitator | user | system
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    speaker: Mapped[str] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)

"""AI team meetings: attendees talk in turns, a facilitator keeps them on the agenda, and the meeting ends with minutes.

How a meeting runs (one Celery message on the maintenance queue, `mcr.run_meeting`):

1. The facilitator opens: restates the topic and agenda and asks the first question.
2. Rounds: every attendee speaks once per round, in order. Each one sees the conversation so far (and any
   comment a person added) and answers from its own role and persona.
3. After every round the facilitator reviews: steers the next round, or concludes when the agenda is covered.
4. Minutes: summary, key points, decisions and action items with an owner each.

Limits are hard: rounds (`max_rounds`), tokens (`max_tokens`) and money (`budget_usd`, plus the organization's
monthly budget). Before every discussion turn the runner checks that the turn *and* the minutes still fit, so a
meeting cut short by a limit still ends with minutes. If even the minutes no longer fit, minutes are assembled
without AI from the transcript.

Durability follows the job orchestrator: state lives in the database, every turn is committed, the runner extends
a lease after each turn and the reaper (`mcr.reap`) re-queues a meeting whose runner died. A resumed meeting
continues from the last committed turn.

Cost tracking reuses the platform's: every AI call is one `UsageEvent` (agent "meeting"), costed with the
per-model price table, so meetings appear in usage and count against the monthly budget.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import MAINTENANCE_QUEUE, get_settings
from app.db import new_session, utcnow
from app.errors import AgentError
from app.meetings.models import AiTeam, Meeting, MeetingMessage, MeetingStatus
from app.models import Organization, UsageEvent
from app.providers.config import OpenAIConfig, resolve_openai
from app.providers.openai_client import LLMUsage
from app.services.budget import committed_this_month
from app.services.orchestrator import audit
from app.services.router import make_openai

log = logging.getLogger("mcr.meetings")

USAGE_AGENT = "meeting"
MAX_ATTEMPTS = 3
TRANSCRIPT_CHARS = 14000  # how much of the conversation each speaker reads (the opening is always kept)
SPEECH_OUTPUT_TOKENS = 700
FACILITATOR_OUTPUT_TOKENS = 600
MINUTES_OUTPUT_TOKENS = 1800

FACILITATOR = {"th": "ผู้ดำเนินการประชุม", "en": "Facilitator"}
OWNER = {"th": "เจ้าของธุรกิจ", "en": "Business owner"}
LANGUAGE_NAME = {"th": "Thai (ภาษาไทย)", "en": "English"}
WORK_TYPES = ("none", "content", "image", "document", "video")


# ---- structured outputs ----------------------------------------------------------------------------
class Speech(BaseModel):
    message: str = Field(min_length=1, max_length=3000)


class FacilitatorTurn(BaseModel):
    message: str = Field(min_length=1, max_length=3000)
    conclude: bool = False
    reason: str = Field(default="", max_length=500)


class MinutesActionItem(BaseModel):
    title: str = Field(min_length=1, max_length=400)
    owner: str = Field(default="", max_length=120)
    due: str = Field(default="", max_length=80)
    work_type: Literal["none", "content", "image", "document", "video"] = "none"
    job_command: str = Field(default="", max_length=1500)


class MinutesModel(BaseModel):
    summary: str = Field(default="", max_length=3000)
    key_points: list[str] = Field(default_factory=list, max_length=15)
    decisions: list[str] = Field(default_factory=list, max_length=15)
    action_items: list[MinutesActionItem] = Field(default_factory=list, max_length=15)
    open_questions: list[str] = Field(default_factory=list, max_length=10)


# ---- helpers ------------------------------------------------------------------------------------------
def estimate_tokens(text: str) -> int:
    """A deliberately high estimate (Thai text uses more tokens per character than English)."""
    return len(text) // 2 + 50


def price_for(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    return LLMUsage(input_tokens, output_tokens, model).cost_usd


def send_meeting(meeting_id: uuid.UUID) -> None:
    from app.worker.celery_app import run_meeting_task

    run_meeting_task.apply_async(args=[str(meeting_id)], queue=MAINTENANCE_QUEUE)


def next_seq(session: Session, meeting_id: uuid.UUID) -> int:
    return int(session.scalar(select(func.coalesce(func.max(MeetingMessage.seq), 0)).where(MeetingMessage.meeting_id == meeting_id)) or 0) + 1


def add_message(session: Session, meeting: Meeting, *, kind: str, speaker: str, content: str, round_no: int,
                agent_id: uuid.UUID | None = None, tokens: int = 0, cost: Decimal = Decimal("0")) -> MeetingMessage:
    msg = MeetingMessage(organization_id=meeting.organization_id, meeting_id=meeting.id, seq=next_seq(session, meeting.id),
                         round=round_no, kind=kind, agent_id=agent_id, speaker=speaker[:120], content=content.strip(),
                         tokens=tokens, cost_usd=cost)
    session.add(msg)
    session.flush()
    return msg


def _limit_hit(meeting: Meeting) -> str | None:
    if meeting.tokens_used >= meeting.max_tokens:
        return "token_limit"
    if meeting.cost_usd >= meeting.budget_usd:
        return "budget_limit"
    return None


@dataclass
class Turn:
    """What a speaker produced: text plus what it cost."""

    text: str
    tokens: int = 0
    cost: Decimal = Decimal("0")
    data: Any = None


class LimitReached(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---- the runner ----------------------------------------------------------------------------------------
class MeetingRunner:
    def __init__(self, session: Session, meeting: Meeting, org: Organization, team: AiTeam, cfg: OpenAIConfig | None):
        self.s = session
        self.m = meeting
        self.org = org
        self.team = team
        self.cfg = cfg
        self.demo = cfg is None
        self.settings = get_settings()
        self.lang = meeting.language if meeting.language in ("th", "en") else "th"

    # -- names ------------------------------------------------------------------------------
    @property
    def facilitator_name(self) -> str:
        return FACILITATOR[self.lang]

    def model_for(self, attendee: dict[str, Any] | None) -> str:
        assert self.cfg is not None
        if attendee is None:
            return self.m.facilitator_model or self.cfg.model
        return attendee.get("model") or self.cfg.model

    # -- persistence -----------------------------------------------------------------------
    def messages(self) -> list[MeetingMessage]:
        return list(self.s.scalars(select(MeetingMessage).where(MeetingMessage.meeting_id == self.m.id).order_by(MeetingMessage.seq)))

    def refresh(self) -> None:
        self.s.refresh(self.m)

    def heartbeat(self) -> None:
        self.m.lease_expires_at = utcnow() + timedelta(seconds=self.settings.task_lease_seconds)
        self.s.commit()

    def stop_requested(self) -> bool:
        return bool(self.s.scalar(select(Meeting.stop_requested).where(Meeting.id == self.m.id)))

    # -- prompts -------------------------------------------------------------------------------
    def transcript(self) -> str:
        lines = [f"[{m.speaker}{' (' + OWNER[self.lang] + ')' if m.kind == 'user' else ''}]: {m.content}"
                 for m in self.messages() if m.kind != "system"]
        if not lines:
            return "(no one has spoken yet)"
        head, rest = lines[0], lines[1:]
        body = "\n\n".join(rest)
        if len(body) > TRANSCRIPT_CHARS:
            body = "…(earlier discussion omitted)…\n\n" + body[-TRANSCRIPT_CHARS:]
        return head + ("\n\n" + body if body else "")

    def owner_comments_since_facilitator(self) -> list[str]:
        out: list[str] = []
        for m in self.messages():
            if m.kind == "facilitator":
                out = []
            elif m.kind == "user":
                out.append(m.content)
        return out

    def roster(self) -> str:
        return "\n".join(f"- {a['name']}: {a['role']}" for a in self.m.attendees)

    def context_block(self) -> str:
        facts = (self.org.business_context or "").strip()
        return (
            f"Today's date: {utcnow().date().isoformat()} (Thai Buddhist year {utcnow().year + 543})\n"
            f"Organization: {self.org.name}\n"
            + (f"Verified business facts (the only facts you may state as true):\n{facts[:3000]}\n" if facts else "")
            + f"Meeting topic: {self.m.topic}\n"
            + (f"Agenda:\n{self.m.agenda.strip()}\n" if self.m.agenda.strip() else "")
            + f"Facilitator: {self.facilitator_name}\nAttendees:\n{self.roster()}\n"
        )

    def common_rules(self) -> str:
        return (
            f"- Write in {LANGUAGE_NAME[self.lang]} only, naturally, like a colleague in a real meeting.\n"
            "- Do not invent facts, figures, prices or results about the business. When you need a number you do not "
            "have, say it is an assumption or propose how to find out.\n"
            "- No markdown headings or tables; short paragraphs or a few dashes are fine.\n"
            f"- If the {OWNER[self.lang]} has commented, take the comment seriously and respond to it.\n"
        )

    # -- calls -----------------------------------------------------------------------------------
    def _call(self, *, speaker: str, system: str, developer: str, user: str, schema: type[BaseModel], model: str,
              output_tokens: int, temperature: float, reserve_for_minutes: bool) -> tuple[BaseModel, int, Decimal]:
        """One AI call within the meeting's and the organization's limits; records the usage event."""
        est_in = estimate_tokens(system + developer + user) + 400  # + the JSON schema note
        est_cost = price_for(model, est_in, output_tokens)
        reserve_tokens, reserve_cost = (self.minutes_estimate() if reserve_for_minutes else (0, Decimal("0")))
        if self.m.tokens_used + est_in + output_tokens + reserve_tokens > self.m.max_tokens:
            raise LimitReached("token_limit")
        if self.m.cost_usd + est_cost + reserve_cost > self.m.budget_usd:
            raise LimitReached("budget_limit")
        if committed_this_month(self.s, self.org.id) + est_cost > self.org.monthly_budget_usd:
            raise LimitReached("monthly_budget")
        assert self.cfg is not None
        client = make_openai(self.cfg)
        last: AgentError | None = None
        for attempt in range(2):
            try:
                out, usage = client.complete_json(system, user, schema, developer=developer, model=model, temperature=temperature)
                break
            except AgentError as exc:
                last = exc
                if not exc.retryable or attempt == 1:
                    raise
                time.sleep(2)
        else:  # pragma: no cover - loop always breaks or raises
            raise last or AgentError("LLM_FAILED", "AI call failed")
        tokens = usage.input_tokens + usage.output_tokens
        cost = usage.cost_usd
        self.s.add(UsageEvent(
            organization_id=self.org.id, agent=USAGE_AGENT, provider="openai", operation="chat",
            units={"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens, "model": usage.model,
                   "meeting_id": str(self.m.id), "speaker": speaker[:80]},
            cost_usd=cost,
        ))
        self.m.tokens_used += tokens
        self.m.cost_usd = Decimal(str(self.m.cost_usd)) + cost
        return out, tokens, cost

    def minutes_estimate(self) -> tuple[int, Decimal]:
        if self.cfg is None:
            return 0, Decimal("0")
        prompt = estimate_tokens(self.transcript()) + 1500
        model = self.model_for(None)
        return prompt + MINUTES_OUTPUT_TOKENS, price_for(model, prompt, MINUTES_OUTPUT_TOKENS)

    # -- turns ---------------------------------------------------------------------------------------
    def opening(self) -> Turn:
        if self.demo:
            return Turn(self._demo_text(
                f"เปิดประชุมเรื่อง “{self.m.topic}” ขอให้แต่ละท่านเสนอมุมมองจากบทบาทของตัวเองค่ะ",
                f"Let's open the meeting on “{self.m.topic}”. Each of you, please share your view from your role."))
        out, tokens, cost = self._call(
            speaker=self.facilitator_name,
            system=f"You are {self.facilitator_name}, the meeting facilitator of the AI team “{self.team.name}”. "
                   "You run focused, practical business meetings for a Thai SME.",
            developer=self.common_rules()
            + "- Open the meeting in 2–4 sentences: restate the goal, list the agenda points briefly, and ask the first "
              "concrete question. Do not answer the question yourself.\n",
            user=self.context_block() + "\nOpen the meeting now.",
            schema=Speech, model=self.model_for(None), output_tokens=FACILITATOR_OUTPUT_TOKENS, temperature=0.4,
            reserve_for_minutes=True,
        )
        assert isinstance(out, Speech)
        return Turn(out.message, tokens, cost)

    def speak(self, attendee: dict[str, Any], round_no: int) -> Turn:
        if self.demo:
            return Turn(self._demo_text(
                f"ในมุมของ{attendee['role']} รอบที่ {round_no}: เสนอให้เริ่มจากสิ่งที่ทำได้เร็วและวัดผลได้",
                f"As {attendee['role']}, round {round_no}: start with what we can do quickly and measure."))
        comments = self.owner_comments_since_facilitator()
        final = round_no >= self.m.max_rounds
        out, tokens, cost = self._call(
            speaker=attendee["name"],
            system=f"You are {attendee['name']}, the {attendee['role']} in the AI team “{self.team.name}”."
                   + (f"\nYour persona and instructions:\n{attendee.get('persona', '').strip()[:2000]}" if attendee.get("persona") else ""),
            developer=self.common_rules()
            + "- Speak only for yourself, from your role's expertise. Build on, question or disagree with what others said, "
              "naming them. Do not repeat points already made.\n"
              "- Be concrete: proposals, numbers to check, risks, next steps. 2–6 sentences (at most about 120 words).\n"
              "- Never write lines for other attendees and never act as the facilitator.\n"
            + ("- This is the final round: state your recommendation clearly.\n" if final else ""),
            user=self.context_block()
            + f"\nConversation so far:\n{self.transcript()}\n\n"
            + (f"New comment(s) from the {OWNER[self.lang]}: " + " | ".join(comments) + "\n\n" if comments else "")
            + f"Round {round_no} of at most {self.m.max_rounds}. It is your turn, {attendee['name']}.",
            schema=Speech, model=self.model_for(attendee), output_tokens=SPEECH_OUTPUT_TOKENS, temperature=0.7,
            reserve_for_minutes=True,
        )
        assert isinstance(out, Speech)
        return Turn(out.message, tokens, cost)

    def review(self, round_no: int) -> Turn:
        final = round_no >= self.m.max_rounds
        if self.demo:
            return Turn(self._demo_text("สรุปรอบนี้แล้ว ขอปิดการประชุมค่ะ", "That covers it; let's close the meeting."),
                        data=FacilitatorTurn(message="-", conclude=True))
        comments = self.owner_comments_since_facilitator()
        out, tokens, cost = self._call(
            speaker=self.facilitator_name,
            system=f"You are {self.facilitator_name}, the meeting facilitator of the AI team “{self.team.name}”. "
                   "You keep the discussion on the agenda and decide when it has reached a conclusion.",
            developer=self.common_rules()
            + "- Review the round that just ended in 2–4 sentences: what is agreed, what is still open.\n"
              "- If every agenda point has a clear outcome (or nothing useful is being added), set conclude=true and say "
              "you are closing the meeting. Otherwise set conclude=false and give the next round one concrete focus "
              "question, pulling anyone who drifted back to the agenda.\n"
              "- Do not set conclude=true just to be polite: only when the agenda is really covered.\n"
            + ("- This was the final round allowed: set conclude=true and close.\n" if final else ""),
            user=self.context_block()
            + f"\nConversation so far:\n{self.transcript()}\n\n"
            + (f"Comment(s) from the {OWNER[self.lang]} to address: " + " | ".join(comments) + "\n\n" if comments else "")
            + f"Round {round_no} of at most {self.m.max_rounds} just ended. Review it.",
            schema=FacilitatorTurn, model=self.model_for(None), output_tokens=FACILITATOR_OUTPUT_TOKENS, temperature=0.3,
            reserve_for_minutes=True,
        )
        assert isinstance(out, FacilitatorTurn)
        return Turn(out.message, tokens, cost, data=out)

    def write_minutes(self, *, use_ai: bool = True) -> dict[str, Any]:
        names = [a["name"] for a in self.m.attendees]
        if use_ai and not self.demo and _limit_hit(self.m) is None:
            try:
                out, _tokens, _cost = self._call(
                    speaker=f"{self.facilitator_name} (minutes)",
                    system=f"You are {self.facilitator_name}. You write accurate, useful meeting minutes for a Thai SME.",
                    developer=f"- Write in {LANGUAGE_NAME[self.lang]} only.\n"
                    "- Use only what was actually said in the transcript. No new ideas, facts or numbers.\n"
                    "- summary: 2–4 sentences. key_points: the main points raised. decisions: only what was actually agreed.\n"
                    f"- action_items: concrete next steps. owner must be exactly one of: {', '.join(names)}, or "
                    f"“{OWNER[self.lang]}” for work a person must do. due: a relative deadline if one was discussed, else empty.\n"
                    "- work_type: 'content' (captions, copy, scripts), 'image' (images or posters), 'document' (a PDF/DOCX "
                    "document such as a proposal or plan) or 'video' when the action item is creative work the AI workforce "
                    "can produce; otherwise 'none'. job_command: for those, a complete one-paragraph work order in the "
                    "meeting's language that the AI workforce could run as-is; empty for 'none'.\n"
                    "- open_questions: what is still unresolved.\n",
                    user=self.context_block() + f"\nTranscript:\n{self.transcript()}\n\nWrite the minutes.",
                    schema=MinutesModel, model=self.model_for(None), output_tokens=MINUTES_OUTPUT_TOKENS, temperature=0.2,
                    reserve_for_minutes=False,
                )
                assert isinstance(out, MinutesModel)
                return self._minutes_dict(out, generated_by="ai")
            except LimitReached:
                pass
            except AgentError as exc:
                log.warning("meeting minutes fell back: %s", exc.message, extra={"meeting_id": str(self.m.id)})
        return self._minutes_dict(self._fallback_minutes(), generated_by="demo" if self.demo else "fallback")

    def _minutes_dict(self, mm: MinutesModel, *, generated_by: str) -> dict[str, Any]:
        by_name = {a["name"].strip().lower(): a for a in self.m.attendees}
        items = []
        for it in mm.action_items:
            agent = by_name.get(it.owner.strip().lower())
            work = it.work_type if it.work_type in WORK_TYPES else "none"
            items.append({
                "id": uuid.uuid4().hex[:12], "title": it.title.strip(), "owner": it.owner.strip() or OWNER[self.lang],
                "owner_agent_id": agent["id"] if agent else None, "due": it.due.strip(), "work_type": work,
                "job_command": it.job_command.strip() if work != "none" else "", "job_id": None,
            })
        return {
            "summary": mm.summary.strip(), "key_points": [p.strip() for p in mm.key_points if p.strip()],
            "decisions": [d.strip() for d in mm.decisions if d.strip()], "action_items": items,
            "open_questions": [q.strip() for q in mm.open_questions if q.strip()], "generated_by": generated_by,
        }

    def _fallback_minutes(self) -> MinutesModel:
        """Minutes without AI: the facilitator's last review as the summary and each attendee's last word as a point."""
        msgs = [m for m in self.messages() if m.kind in ("agent", "facilitator")]
        last_fac = next((m.content for m in reversed(msgs) if m.kind == "facilitator"), "")
        last_by: dict[str, str] = {}
        for m in msgs:
            if m.kind == "agent":
                last_by[m.speaker] = m.content
        return MinutesModel(
            summary=last_fac[:3000],
            key_points=[f"{who}: {text[:400]}" for who, text in list(last_by.items())[:15]],
            decisions=[], action_items=[],
            open_questions=[self._demo_text("ตรวจทานบันทึกนี้ เพราะสรุปโดยไม่ใช้ AI",
                                            "Review these minutes: they were assembled without AI")] if not self.demo else [],
        )

    def _demo_text(self, th: str, en: str) -> str:
        return "[DEMO] " + (th if self.lang == "th" else en)

    # -- the meeting --------------------------------------------------------------------------------------
    def run(self) -> None:
        m = self.m
        attendees = list(m.attendees)
        msgs = self.messages()
        end_reason: str | None = None
        try:
            if not any(x.kind == "facilitator" and x.round == 0 for x in msgs):
                if self.stop_requested():
                    raise LimitReached("stopped_by_user")
                t = self.opening()
                add_message(self.s, m, kind="facilitator", speaker=self.facilitator_name, content=t.text, round_no=0,
                            tokens=t.tokens, cost=t.cost)
                self.heartbeat()
            while True:
                round_no = m.rounds_done + 1
                if round_no > m.max_rounds:
                    end_reason = "max_rounds"
                    break
                spoken = {x.agent_id for x in self.messages() if x.kind == "agent" and x.round == round_no}
                for a in attendees:
                    if uuid.UUID(a["id"]) in spoken:
                        continue
                    if self.stop_requested():
                        raise LimitReached("stopped_by_user")
                    t = self.speak(a, round_no)
                    add_message(self.s, m, kind="agent", speaker=a["name"], agent_id=uuid.UUID(a["id"]), content=t.text,
                                round_no=round_no, tokens=t.tokens, cost=t.cost)
                    self.heartbeat()
                if self.stop_requested():
                    raise LimitReached("stopped_by_user")
                t = self.review(round_no)
                add_message(self.s, m, kind="facilitator", speaker=self.facilitator_name, content=t.text,
                            round_no=round_no, tokens=t.tokens, cost=t.cost)
                m.rounds_done = round_no
                self.heartbeat()
                if isinstance(t.data, FacilitatorTurn) and t.data.conclude:
                    end_reason = "concluded"
                    break
        except LimitReached as stop:
            self.s.rollback()
            self.refresh()
            end_reason = stop.reason
            if stop.reason != "stopped_by_user":
                add_message(self.s, m, kind="system", speaker="system", round_no=m.rounds_done + 1,
                            content=stop.reason)
        self.finish(MeetingStatus.STOPPED if end_reason == "stopped_by_user" else MeetingStatus.COMPLETED, end_reason or "concluded")

    def finish(self, status: str, end_reason: str, error: AgentError | None = None) -> None:
        m = self.m
        has_talk = any(x.kind == "agent" for x in self.messages())
        # After a provider error, minutes are assembled without AI (another call would most likely fail too).
        m.minutes = self.write_minutes(use_ai=error is None) if has_talk else None
        m.status = status
        m.end_reason = end_reason
        m.is_demo = self.demo
        m.finished_at = utcnow()
        m.lease_expires_at = None
        if error is not None:
            m.error_code, m.error_message = error.code, error.message[:2000]
        audit(self.s, m.organization_id, f"meeting.{status}", "worker",
              detail={"meeting_id": str(m.id), "end_reason": end_reason, "rounds": m.rounds_done,
                      "tokens": m.tokens_used, "cost_usd": str(m.cost_usd)})
        self.s.commit()


# ---- entry points ----------------------------------------------------------------------------------------
def claim(session: Session, meeting_id: uuid.UUID) -> Meeting | None:
    now = utcnow()
    settings = get_settings()
    claimed = session.execute(
        update(Meeting).where(Meeting.id == meeting_id, Meeting.status == MeetingStatus.QUEUED)
        .values(status=MeetingStatus.RUNNING, attempt=Meeting.attempt + 1,
                lease_expires_at=now + timedelta(seconds=settings.task_lease_seconds),
                started_at=func.coalesce(Meeting.started_at, now))
    ).rowcount  # type: ignore[attr-defined]
    session.commit()
    if not claimed:
        return None
    return session.get(Meeting, meeting_id)


def run_meeting(meeting_id: uuid.UUID) -> None:
    session = new_session()
    try:
        meeting = claim(session, meeting_id)
        if meeting is None:
            log.info("meeting not claimable (duplicate message or already finished)", extra={"meeting_id": str(meeting_id)})
            return
        org = session.get(Organization, meeting.organization_id)
        team = session.get(AiTeam, meeting.team_id)
        assert org is not None and team is not None
        cfg = resolve_openai(session, org.id)
        settings = get_settings()
        runner = MeetingRunner(session, meeting, org, team, cfg)
        if cfg is None and not settings.demo_mode:
            runner.finish(MeetingStatus.FAILED, "error", AgentError(
                "PROVIDER_NOT_CONFIGURED",
                "No cloud LLM provider is configured. Configure one (Settings → Providers) or enable DEMO_MODE explicitly."))
            return
        try:
            runner.run()
        except AgentError as exc:
            session.rollback()
            runner.refresh()
            log.warning("meeting failed: %s", exc.message, extra={"meeting_id": str(meeting_id), "error_code": exc.code})
            runner.finish(MeetingStatus.FAILED, "error", exc)
        except Exception as exc:  # noqa: BLE001 - unknown errors end the meeting with what was said so far
            session.rollback()
            runner.refresh()
            log.exception("meeting crashed", extra={"meeting_id": str(meeting_id)})
            runner.finish(MeetingStatus.FAILED, "error", AgentError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}"))
    finally:
        session.close()


def reap_meetings(session: Session) -> dict[str, int]:
    """Resume meetings whose runner died (running, lease expired) and re-send lost messages (queued, lease expired)."""
    settings = get_settings()
    if not settings.ai_meetings_enabled:
        return {}
    now = utcnow()
    stats = {"meetings_resumed": 0, "meetings_failed": 0}
    resend: list[uuid.UUID] = []
    rows = list(session.scalars(
        select(Meeting).where(Meeting.status.in_(MeetingStatus.ACTIVE), Meeting.lease_expires_at < now).limit(50)))
    for meeting in rows:
        if meeting.status == MeetingStatus.RUNNING and meeting.attempt >= MAX_ATTEMPTS:
            meeting.status = MeetingStatus.FAILED
            meeting.end_reason = "error"
            meeting.error_code = "LEASE_EXPIRED"
            meeting.error_message = "The meeting runner stopped responding too many times"
            meeting.finished_at = now
            meeting.lease_expires_at = None
            audit(session, meeting.organization_id, "meeting.failed", "system", detail={"meeting_id": str(meeting.id)})
            stats["meetings_failed"] += 1
            continue
        meeting.status = MeetingStatus.QUEUED
        meeting.lease_expires_at = now + timedelta(seconds=settings.task_queue_redelivery_seconds)
        audit(session, meeting.organization_id, "meeting.resumed", "system",
              detail={"meeting_id": str(meeting.id), "attempt": meeting.attempt})
        resend.append(meeting.id)
        stats["meetings_resumed"] += 1
    session.commit()
    for mid in resend:
        send_meeting(mid)
    return stats

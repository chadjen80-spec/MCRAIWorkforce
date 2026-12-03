"""AI team meetings: teams, turn-taking, facilitator, limits, comments, stop, minutes and action items → jobs.

The LLM is faked at the HTTP level (the real OpenAI adapter, cost tracking and budget checks run)."""
from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.db import session_scope, utcnow
from app.meetings import engine
from app.meetings.models import Meeting, MeetingMessage, MeetingStatus
from app.models import AuditLog, Job, UsageEvent
from app.services import router as hybrid_router

TEAM = {
    "name": "Launch team",
    "agents": [
        {"name": "Nova", "role": "Marketing planner", "persona": "Thinks in channels and audiences."},
        {"name": "Max", "role": "Copywriter", "persona": "Writes punchy Thai copy.", "model": "gpt-4.1"},
        {"name": "Pim", "role": "Finance analyst", "persona": "Asks for costs and margins."},
    ],
}


class FakeMeetingLLM:
    """Plays every part of a meeting. Concludes after `conclude_after` rounds (None: never)."""

    def __init__(self, conclude_after: int | None = 2, on_call=None):
        self.conclude_after = conclude_after
        self.calls: list[dict] = []
        self.on_call = on_call

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        user = body["messages"][-1]["content"]
        developer = next((m["content"] for m in body["messages"] if m["role"] == "developer"), "")
        self.calls.append({"model": body["model"], "system": system, "developer": developer, "user": user})
        if self.on_call:
            self.on_call(self, body)
        if "Write the minutes" in user:
            out = {
                "summary": "The team agreed a two-week LINE OA promotion.",
                "key_points": ["LINE OA reaches existing customers", "Keep the discount under 15%"],
                "decisions": ["Run a two-week LINE OA promotion"],
                "action_items": [
                    {"title": "Write three LINE broadcast messages", "owner": "Max", "due": "next week",
                     "work_type": "content", "job_command": "Write 3 Thai LINE OA broadcast messages for the promotion"},
                    {"title": "Check the margin at 15% off", "owner": "Pim", "work_type": "none"},
                    {"title": "Approve the budget", "owner": "Business owner", "work_type": "none"},
                ],
                "open_questions": ["Which branch goes first?"],
            }
        elif "Open the meeting now" in user:
            out = {"message": "Welcome. Today: the promotion plan. Nova, which channel first?"}
        elif "just ended. Review it" in user:
            round_no = int(re.search(r"Round (\d+) of at most", user)[1])
            done = self.conclude_after is not None and round_no >= self.conclude_after
            out = {"message": f"Review of round {round_no}." + (" Closing the meeting." if done else " Next: the budget."),
                   "conclude": done}
        else:
            name = re.match(r"You are (\w+),", system)[1]
            round_no = int(re.search(r"Round (\d+) of at most", user)[1])
            out = {"message": f"{name} speaking in round {round_no}."}
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(out)}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
        })


@pytest.fixture
def llm(fresh_state):
    fake = FakeMeetingLLM()
    fresh_state.openai_api_key = "sk-test"
    hybrid_router.TRANSPORTS["openai"] = httpx.MockTransport(fake)
    return fake


def make_team(client, auth) -> dict:
    resp = client.post("/v1/ai-team/teams", json=TEAM, headers=auth)
    assert resp.status_code == 201, resp.text
    return resp.json()


def start(client, auth, team, **extra) -> dict:
    body = {"team_id": team["id"], "topic": "Plan the December promotion", "agenda": "1. Channel\n2. Budget",
            "attendee_ids": [a["id"] for a in team["agents"]], "language": "en", **extra}
    resp = client.post("/v1/ai-team/meetings", json=body, headers=auth)
    assert resp.status_code == 202, resp.text
    return resp.json()


def get(client, auth, meeting_id) -> dict:
    resp = client.get(f"/v1/ai-team/meetings/{meeting_id}", headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---- teams -------------------------------------------------------------------------------------------------
def test_create_a_team_of_agents_and_a_starter_team(client, auth, llm):
    team = make_team(client, auth)
    assert [a["name"] for a in team["agents"]] == ["Nova", "Max", "Pim"]
    assert team["agents"][1]["model"] == "gpt-4.1"
    assert all(a["color"] and a["avatar"] for a in team["agents"])

    starter = client.post("/v1/ai-team/teams/starter", json={"language": "th"}, headers=auth).json()
    assert len(starter["agents"]) == 4 and starter["name"] == "ทีมการตลาด AI"
    again = client.post("/v1/ai-team/teams/starter", json={"language": "th"}, headers=auth).json()
    assert again["name"] == "ทีมการตลาด AI 2"

    bad = client.post(f"/v1/ai-team/teams/{team['id']}/agents", json={"name": "Q", "role": "QA", "model": "made-up"}, headers=auth)
    assert bad.status_code == 422
    dup = client.post(f"/v1/ai-team/teams/{team['id']}/agents", json={"name": "Nova", "role": "QA"}, headers=auth)
    assert dup.status_code == 409
    added = client.post(f"/v1/ai-team/teams/{team['id']}/agents", json={"name": "Kai", "role": "QA reviewer"}, headers=auth)
    assert added.status_code == 201
    patched = client.patch(f"/v1/ai-team/agents/{added.json()['id']}", json={"persona": "Strict about claims"}, headers=auth)
    assert patched.json()["persona"] == "Strict about claims"
    assert client.delete(f"/v1/ai-team/agents/{added.json()['id']}", headers=auth).status_code == 204
    teams = client.get("/v1/ai-team/teams", headers=auth).json()
    assert len(next(t for t in teams if t["id"] == team["id"])["agents"]) == 3

    cfg = client.get("/v1/ai-team/config", headers=auth).json()
    assert "gpt-4.1" in cfg["models"] and cfg["provider_configured"] is True


# ---- a full meeting ------------------------------------------------------------------------------------------------
def test_meeting_runs_in_turns_and_ends_with_saved_minutes(client, auth, llm, org_a):
    team = make_team(client, auth)
    m = start(client, auth, team, max_rounds=4)
    m = get(client, auth, m["id"])
    assert m["status"] == "completed" and m["end_reason"] == "concluded" and m["rounds_done"] == 2

    order = [(x["kind"], x["speaker"], x["round"]) for x in m["messages"]]
    assert order == [
        ("facilitator", "Facilitator", 0),
        ("agent", "Nova", 1), ("agent", "Max", 1), ("agent", "Pim", 1), ("facilitator", "Facilitator", 1),
        ("agent", "Nova", 2), ("agent", "Max", 2), ("agent", "Pim", 2), ("facilitator", "Facilitator", 2),
    ]
    # Each speaker saw the conversation so far, from its own role, with its own model.
    max_round2 = next(c for c in llm.calls if c["system"].startswith("You are Max") and "Round 2" in c["user"])
    assert "Nova speaking in round 2." in max_round2["user"] and "Review of round 1." in max_round2["user"]
    assert "Copywriter" in max_round2["system"] and "Writes punchy Thai copy." in max_round2["system"]
    assert max_round2["model"] == "gpt-4.1"
    assert next(c for c in llm.calls if c["system"].startswith("You are Nova"))["model"] == "gpt-4o-mini"

    minutes = m["minutes"]
    assert minutes["generated_by"] == "ai"
    assert minutes["decisions"] == ["Run a two-week LINE OA promotion"]
    owners = {i["owner"]: i for i in minutes["action_items"]}
    assert owners["Max"]["owner_agent_id"] == team["agents"][1]["id"] and owners["Max"]["work_type"] == "content"
    assert owners["Business owner"]["owner_agent_id"] is None
    assert owners["Pim"]["job_command"] == ""

    # Every AI call is a usage event and the meeting's cost is their sum.
    with session_scope() as s:
        events = s.scalars(select(UsageEvent).where(UsageEvent.agent == "meeting")).all()
        assert len(events) == len(llm.calls) == 10  # opening + 6 turns + 2 reviews + minutes
        assert sum(e.cost_usd for e in events) == pytest.approx(Decimal(str(m["cost_usd"])), abs=Decimal("0.000001"))
        assert all(e.units["meeting_id"] == m["id"] for e in events)
        actions = {a.action for a in s.scalars(select(AuditLog).where(AuditLog.organization_id == org_a["org_id"]))}
        assert {"ai_team.created", "meeting.created", "meeting.completed"} <= actions
    assert m["tokens_used"] == 10 * 1100

    listing = client.get("/v1/ai-team/meetings", headers=auth).json()
    assert listing["total"] == 1 and listing["items"][0]["messages"] == []
    # Live view polls only what is new.
    tail = client.get(f"/v1/ai-team/meetings/{m['id']}?after_seq=7", headers=auth).json()
    assert [x["seq"] for x in tail["messages"]] == [8, 9]


def test_round_limit_ends_the_meeting(client, auth, llm):
    llm.conclude_after = None
    m = get(client, auth, start(client, auth, make_team(client, auth), max_rounds=2)["id"])
    assert m["status"] == "completed" and m["end_reason"] == "max_rounds" and m["rounds_done"] == 2
    final_review = [c for c in llm.calls if "just ended. Review it" in c["user"]][-1]
    assert "final round" in final_review["developer"]
    assert m["minutes"]["generated_by"] == "ai"


def test_budget_limit_stops_early_but_keeps_minutes(client, auth, llm):
    llm.conclude_after = None
    # gpt-4o-mini: 1000 in + 100 out ≈ $0.00021 a call; the turn estimate is higher, so only a few turns fit.
    m = get(client, auth, start(client, auth, make_team(client, auth), max_rounds=6, budget_usd="0.004")["id"])
    assert m["status"] == "completed" and m["end_reason"] == "budget_limit"
    assert m["cost_usd"] <= 0.004
    assert m["messages"][-1]["kind"] == "system" and m["messages"][-1]["content"] == "budget_limit"
    assert m["minutes"] is not None and m["rounds_done"] < 6


def test_token_limit_stops_early_with_fallback_minutes(client, auth, llm):
    llm.conclude_after = None
    m = get(client, auth, start(client, auth, make_team(client, auth), max_rounds=6, max_tokens=9000)["id"])
    assert m["end_reason"] == "token_limit" and m["tokens_used"] <= 9000
    assert m["minutes"] is not None
    assert not any("Write the minutes" in c["user"] for c in llm.calls) or m["minutes"]["generated_by"] == "ai"


def test_limits_are_validated(client, auth, llm):
    team = make_team(client, auth)
    base = {"team_id": team["id"], "topic": "Plan", "attendee_ids": [a["id"] for a in team["agents"]]}
    assert client.post("/v1/ai-team/meetings", json={**base, "max_rounds": 99}, headers=auth).status_code == 422
    assert client.post("/v1/ai-team/meetings", json={**base, "budget_usd": "500"}, headers=auth).status_code == 422
    assert client.post("/v1/ai-team/meetings", json={**base, "attendee_ids": [team["agents"][0]["id"]]}, headers=auth).status_code == 422
    other = str(uuid.uuid4())
    assert client.post("/v1/ai-team/meetings", json={**base, "attendee_ids": [team["agents"][0]["id"], other]},
                       headers=auth).status_code == 422


# ---- people in the loop: comments and stop ---------------------------------------------------------------------------
def test_a_comment_reaches_the_next_speakers(client, auth, llm, monkeypatch):
    monkeypatch.setattr(engine, "send_meeting", lambda _id: None)  # run it by hand below
    team = make_team(client, auth)
    m = start(client, auth, team)
    resp = client.post(f"/v1/ai-team/meetings/{m['id']}/comments", json={"text": "Keep it under 5,000 baht please"}, headers=auth)
    assert resp.status_code == 201 and resp.json()["kind"] == "user"
    engine.run_meeting(uuid.UUID(m["id"]))
    first_speaker = next(c for c in llm.calls if c["system"].startswith("You are Nova"))
    assert "Keep it under 5,000 baht please" in first_speaker["user"]
    review = next(c for c in llm.calls if "just ended. Review it" in c["user"])
    assert "Keep it under 5,000 baht please" in review["user"]
    done = get(client, auth, m["id"])
    assert done["status"] == "completed"
    assert client.post(f"/v1/ai-team/meetings/{m['id']}/comments", json={"text": "late"}, headers=auth).status_code == 409


def test_stop_ends_the_meeting_after_the_current_turn_with_minutes(client, auth, llm, monkeypatch):
    monkeypatch.setattr(engine, "send_meeting", lambda _id: None)
    team = make_team(client, auth)
    m = start(client, auth, team, max_rounds=5)
    llm.conclude_after = None

    def stop_on_second_speaker(fake, body):
        if sum(c["system"].startswith("You are") and "Round" in c["user"] for c in fake.calls) == 2:
            assert client.post(f"/v1/ai-team/meetings/{m['id']}/stop", headers=auth).status_code == 200

    llm.on_call = stop_on_second_speaker
    engine.run_meeting(uuid.UUID(m["id"]))
    done = get(client, auth, m["id"])
    assert done["status"] == "stopped" and done["end_reason"] == "stopped_by_user"
    spoken = [x["speaker"] for x in done["messages"] if x["kind"] == "agent"]
    assert spoken == ["Nova", "Max"]
    assert done["minutes"]["generated_by"] == "ai"


def test_stopping_a_meeting_that_never_started(client, auth, llm, monkeypatch):
    monkeypatch.setattr(engine, "send_meeting", lambda _id: None)
    m = start(client, auth, make_team(client, auth))
    stopped = client.post(f"/v1/ai-team/meetings/{m['id']}/stop", headers=auth).json()
    assert stopped["status"] == "stopped" and stopped["minutes"] is None
    engine.run_meeting(uuid.UUID(m["id"]))  # a late message is harmless
    assert llm.calls == []


# ---- action items become work only when a person confirms ------------------------------------------------------------
def test_action_item_becomes_a_job_only_after_confirmation(client, auth, llm):
    m = get(client, auth, start(client, auth, make_team(client, auth))["id"])
    item = next(i for i in m["minutes"]["action_items"] if i["work_type"] == "content")
    url = f"/v1/ai-team/meetings/{m['id']}/action-items/{item['id']}/job"
    payload = {"command": item["job_command"], "agents": ["content"], "language": "en"}
    with session_scope() as s:
        jobs_before = len(s.scalars(select(Job)).all())
    assert client.post(url, json={**payload, "confirm": False}, headers=auth).status_code == 422
    assert client.post(url, json=payload, headers=auth).status_code == 422  # confirm is required
    with session_scope() as s:
        assert len(s.scalars(select(Job)).all()) == jobs_before

    first = client.post(url, json={**payload, "confirm": True}, headers=auth)
    assert first.status_code == 201 and first.json()["created"] is True
    again = client.post(url, json={**payload, "confirm": True}, headers=auth).json()
    assert again["job_id"] == first.json()["job_id"] and again["created"] is False
    with session_scope() as s:
        job = s.get(Job, uuid.UUID(first.json()["job_id"]))
        assert job.command == item["job_command"] and job.requested_agents == ["content"] and job.require_approval
        assert job.options["source"] == {"meeting_id": m["id"], "action_item_id": item["id"]}
        assert s.scalar(select(AuditLog).where(AuditLog.action == "meeting.action_item_to_job")) is not None
    stored = get(client, auth, m["id"])["minutes"]["action_items"]
    assert next(i for i in stored if i["id"] == item["id"])["job_id"] == first.json()["job_id"]
    missing = client.post(f"/v1/ai-team/meetings/{m['id']}/action-items/nope/job", json={**payload, "confirm": True}, headers=auth)
    assert missing.status_code == 404


# ---- providers, demo mode, failures, recovery ---------------------------------------------------------------------------
def test_without_a_provider_the_meeting_fails_clearly(client, auth, fresh_state):
    m = get(client, auth, start(client, auth, make_team(client, auth))["id"])
    assert m["status"] == "failed" and m["error_code"] == "PROVIDER_NOT_CONFIGURED"


def test_demo_mode_is_labelled(client, auth, fresh_state):
    fresh_state.demo_mode = True
    m = get(client, auth, start(client, auth, make_team(client, auth))["id"])
    assert m["status"] == "completed" and m["is_demo"] is True
    assert all(x["content"].startswith("[DEMO]") for x in m["messages"] if x["kind"] in ("agent", "facilitator"))
    assert m["minutes"]["generated_by"] == "demo"


def test_provider_error_fails_the_meeting_but_keeps_what_was_said(client, auth, llm, monkeypatch):
    monkeypatch.setattr(engine.time, "sleep", lambda _s: None)

    def break_after_two_speakers(fake, body):
        if sum(c["system"].startswith("You are") and "Round" in c["user"] for c in fake.calls) >= 3:
            raise httpx.ConnectError("provider down")  # the retry fails too

    llm.on_call = break_after_two_speakers
    m = get(client, auth, start(client, auth, make_team(client, auth))["id"])
    assert m["status"] == "failed" and m["error_code"] == "PROVIDER_UNAVAILABLE"
    assert [x["speaker"] for x in m["messages"] if x["kind"] == "agent"] == ["Nova", "Max"]
    assert m["minutes"]["generated_by"] == "fallback"


def test_reaper_resumes_a_meeting_whose_runner_died(client, auth, llm, monkeypatch):
    sent: list[uuid.UUID] = []
    monkeypatch.setattr(engine, "send_meeting", lambda mid: sent.append(mid))
    m = start(client, auth, make_team(client, auth))
    mid = uuid.UUID(m["id"])
    # Simulate a runner that spoke the opening and the first attendee, then died.
    with session_scope() as s:
        meeting = s.get(Meeting, mid)
        meeting.status, meeting.attempt, meeting.started_at = MeetingStatus.RUNNING, 1, utcnow()
        meeting.lease_expires_at = utcnow() - timedelta(seconds=1)
        engine.add_message(s, meeting, kind="facilitator", speaker="Facilitator", content="Opening", round_no=0)
        nova = meeting.attendees[0]
        engine.add_message(s, meeting, kind="agent", speaker=nova["name"], agent_id=uuid.UUID(nova["id"]), content="Nova r1", round_no=1)
    with session_scope() as s:
        assert engine.reap_meetings(s) == {"meetings_resumed": 1, "meetings_failed": 0}
    assert sent == [mid, mid]  # started, then re-sent by the reaper
    engine.run_meeting(mid)
    done = get(client, auth, m["id"])
    assert done["status"] == "completed"
    seq = [(x["speaker"], x["round"]) for x in done["messages"]]
    assert seq.count(("Facilitator", 0)) == 1 and seq.count(("Nova", 1)) == 1  # nothing repeated
    assert not any("Open the meeting now" in c["user"] for c in llm.calls)


# ---- access ----------------------------------------------------------------------------------------------------------------
def test_tenant_isolation_and_people_only(client, auth, llm, org_a, org_b):
    m = get(client, auth, start(client, auth, make_team(client, auth))["id"])
    login_b = client.post("/v1/auth/login", json={"email": org_b["email"], "password": "correct-horse-battery"}).json()
    auth_b = {"Authorization": f"Bearer {login_b['access_token']}"}
    assert client.get(f"/v1/ai-team/meetings/{m['id']}", headers=auth_b).status_code == 404
    assert client.get("/v1/ai-team/teams", headers=auth_b).json() == []
    assert client.post(f"/v1/ai-team/meetings/{m['id']}/stop", headers=auth_b).status_code == 404
    assert client.get("/v1/ai-team/teams", headers={"X-API-Key": org_a["api_key"]}).status_code == 403
    with session_scope() as s:
        assert s.scalars(select(MeetingMessage).where(MeetingMessage.organization_id == org_b["org_id"])).all() == []


def test_feature_flag_off_hides_everything(client, auth, fresh_state):
    fresh_state.ai_meetings_enabled = False
    resp = client.get("/v1/ai-team/teams", headers=auth)
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "FEATURE_DISABLED"

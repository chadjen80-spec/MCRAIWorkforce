"""Mira's AI-team commands: fixed-rule classification, answers from real meeting records, and proposals that run only on yes."""
from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import select

from app.db import session_scope
from app.meetings import engine
from app.meetings.assistant import classify
from app.meetings.models import Meeting
from app.services import router as hybrid_router
from tests.test_meetings import FakeMeetingLLM, get, make_team, start


@pytest.fixture
def llm(fresh_state):
    fake = FakeMeetingLLM()
    fresh_state.openai_api_key = "sk-test"
    hybrid_router.TRANSPORTS["openai"] = httpx.MockTransport(fake)
    return fake


# ---- classification ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,intent,topic", [
    ("ให้ทีม AI ประชุมเรื่อง โปรโมชันปีใหม่ หน่อยค่ะ", "start_meeting", "โปรโมชันปีใหม่"),
    ("ประชุมเรื่อง งบการตลาด", "start_meeting", "งบการตลาด"),
    ("ให้ทีมเอไอประชุมกัน", "start_meeting", ""),
    ("ประชุมถึงไหนแล้ว", "meeting_status", ""),
    ("สรุปการประชุมล่าสุด", "meeting_minutes", ""),
    ("หยุดประชุม", "stop_meeting", ""),
    ("ทีม AI มีใครบ้าง", "list_teams", ""),
    ("AI team, hold a meeting about the New Year promotion", "start_meeting", "the New Year promotion"),
    ("how is the meeting going?", "meeting_status", ""),
    ("summarize the last meeting", "meeting_minutes", ""),
    ("stop the meeting", "stop_meeting", ""),
    ("who is on the AI team", "list_teams", ""),
])
def test_meeting_commands_are_recognised(text, intent, topic):
    assert classify(text) == (intent, topic)


@pytest.mark.parametrize("text", [
    "สร้างเอกสารสรุปการประชุมผู้ถือหุ้น PDF",     # a document job
    "write a poster for the team meeting",          # a creative job
    "เปิดใบเสนอราคา", "ยอดขายวันนี้", "สั่งอาหาร", "ทำโปสเตอร์ลดราคา",  # other flows
])
def test_other_requests_are_not_meeting_commands(text):
    assert classify(text) == (None, "")


# ---- endpoints ------------------------------------------------------------------------------------------------------------
def ask(client, auth, text, language="en") -> dict:
    resp = client.post("/v1/ai-team/assistant", json={"text": text, "language": language}, headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()


def confirm(client, auth, proposal: dict, key: str | None = None, language="en"):
    return client.post("/v1/ai-team/assistant/confirm", headers=auth,
                       json={**proposal, "language": language, "idempotency_key": key or uuid.uuid4().hex})


def test_no_team_offers_a_starter_team_only_on_yes(client, auth, llm):
    out = ask(client, auth, "ทีม AI มีใครบ้าง", "th")
    assert out["intent"] == "list_teams" and out["confirm"]["action"] == "create_starter_team"
    assert client.get("/v1/ai-team/teams", headers=auth).json() == []  # nothing made yet
    made = confirm(client, auth, out["confirm"], language="th")
    assert made.status_code == 200, made.text
    teams = client.get("/v1/ai-team/teams", headers=auth).json()
    assert len(teams) == 1 and len(teams[0]["agents"]) == 4
    listed = ask(client, auth, "ทีม AI มีใครบ้าง", "th")
    assert listed["confirm"] is None and "4" in listed["reply"]


def test_start_a_meeting_is_proposed_then_runs_once_on_yes(client, auth, llm, monkeypatch):
    sent: list[uuid.UUID] = []
    monkeypatch.setattr(engine, "send_meeting", sent.append)
    team = make_team(client, auth)

    needs = ask(client, auth, "AI team, hold a meeting")
    assert needs["intent"] == "start_meeting" and needs["confirm"] is None and needs["data"]["needs"] == "topic"

    out = ask(client, auth, "AI team, hold a meeting about the New Year promotion")
    assert out["confirm"]["action"] == "start_meeting"
    assert out["confirm"]["payload"]["team_id"] == team["id"]
    assert len(out["data"]["items"]) == 3 and "Nova" in out["reply"]
    with session_scope() as s:
        assert s.scalars(select(Meeting)).all() == []  # a proposal starts nothing
    assert llm.calls == []

    key = uuid.uuid4().hex
    first = confirm(client, auth, out["confirm"], key)
    again = confirm(client, auth, out["confirm"], key)
    assert first.status_code == again.status_code == 200, first.text
    mid = first.json()["data"]["meeting_id"]
    assert again.json()["data"]["meeting_id"] == mid
    assert first.json()["data"]["link"] == f"/team/meetings/{mid}"
    with session_scope() as s:
        assert len(s.scalars(select(Meeting)).all()) == 1
    assert sent == [uuid.UUID(mid)]
    assert get(client, auth, mid)["topic"] == "the New Year promotion"


def test_status_minutes_and_stop(client, auth, llm, monkeypatch):
    assert ask(client, auth, "how is the meeting going?")["reply"] == "There are no meetings yet."
    assert ask(client, auth, "summarize the last meeting")["data"]["link"] == "/team"
    assert ask(client, auth, "stop the meeting")["confirm"] is None

    team = make_team(client, auth)
    done = start(client, auth, team)  # runs to the end in tests (eager worker)
    status = ask(client, auth, "how is the meeting going?")
    assert "completed" in status["reply"] and status["data"]["meeting_id"] == done["id"]
    minutes = ask(client, auth, "summarize the last meeting")
    assert "two-week LINE OA promotion" in minutes["reply"] and len(minutes["data"]["items"]) == 3
    assert minutes["data"]["items"][0]["title"].startswith("Max:")

    monkeypatch.setattr(engine, "send_meeting", lambda _id: None)
    running = start(client, auth, team)
    status = ask(client, auth, "ประชุมถึงไหนแล้ว", "th")
    assert status["data"]["meeting_id"] == running["id"] and "รอเริ่ม" in status["reply"]
    stop = ask(client, auth, "หยุดประชุม", "th")
    assert stop["confirm"] == {"action": "stop_meeting", "payload": {"meeting_id": running["id"]}}
    assert get(client, auth, running["id"])["status"] == "queued"  # nothing stopped until yes
    assert "ยังไม่เริ่ม" in stop["reply"]  # a queued meeting is cancelled, not summarised
    stopped = confirm(client, auth, stop["confirm"], language="th")
    assert stopped.status_code == 200 and stopped.json()["reply"] == "ยกเลิกการประชุมแล้วค่ะ"
    assert get(client, auth, running["id"])["status"] == "stopped"


def test_other_text_and_feature_off_answer_null(client, auth, llm, fresh_state):
    assert ask(client, auth, "เปิดใบเสนอราคา", "th")["intent"] is None
    fresh_state.ai_meetings_enabled = False
    assert ask(client, auth, "ทีม AI มีใครบ้าง", "th")["intent"] is None
    blocked = client.post("/v1/ai-team/assistant/confirm", json={"action": "create_starter_team", "payload": {}}, headers=auth)
    assert blocked.status_code == 404


def test_people_only_and_tenant_isolated(client, auth, llm, org_a, org_b, monkeypatch):
    monkeypatch.setattr(engine, "send_meeting", lambda _id: None)
    m = start(client, auth, make_team(client, auth))
    assert client.post("/v1/ai-team/assistant", json={"text": "stop the meeting"},
                       headers={"X-API-Key": org_a["api_key"]}).status_code == 403
    login_b = client.post("/v1/auth/login", json={"email": org_b["email"], "password": "correct-horse-battery"}).json()
    auth_b = {"Authorization": f"Bearer {login_b['access_token']}"}
    assert ask(client, auth_b, "stop the meeting")["confirm"] is None
    forged = confirm(client, auth_b, {"action": "stop_meeting", "payload": {"meeting_id": m["id"]}})
    assert forged.status_code == 404

import { describe, expect, it } from "vitest";
import type { QtcSummary } from "@/components/qtc/QtcDashboard";
import type { Meeting, Team } from "./meetings";
import {
  activeMeeting,
  canLoadBigModels,
  creativeStatuses,
  currentSpeaker,
  deskSlots,
  officeAgents,
  officeRooms,
  placeAgents,
  qtcWaiting,
  roomById,
  tableSeats,
} from "./office";
import type { Job, Task } from "./types";

function job(id: string, status: Job["status"]): Job {
  return { id, status } as Job;
}
function task(job_id: string, agent: Task["agent"], status: Task["status"]): Task {
  return { id: `${job_id}-${agent}`, job_id, agent, status } as Task;
}
function meeting(status: Meeting["status"], attendeeIds: string[] = ["a1"]): Meeting {
  return {
    id: "m1",
    team_id: "t1",
    status,
    attendees: attendeeIds.map((id) => ({ id, name: id.toUpperCase(), role: "r", persona: "", model: "", avatar: "", color: "violet" })),
    messages: [],
  } as unknown as Meeting;
}
const fig = (count: number) => ({ count, amount: "0.00" });
const qtc = {
  pipeline: fig(5),
  awaiting_approval: fig(2),
  accepted_this_month: fig(0),
  outstanding: fig(3),
  overdue: fig(1),
  cash_received: fig(0),
} as unknown as QtcSummary;
const teams: Team[] = [
  {
    id: "t1",
    name: "Team",
    description: "",
    meetings: 0,
    created_at: "",
    agents: [
      { id: "a1", team_id: "t1", name: "Ann", role: "Lead", persona: "", model: "", avatar: "🦊", color: "amber" },
      { id: "a2", team_id: "t1", name: "Bo", role: "Writer", persona: "", model: "", avatar: "", color: "nope" },
    ],
  },
];

describe("rooms", () => {
  it("shows the café counter only when the café is on", () => {
    expect(officeRooms(false).map((r) => r.id)).not.toContain("cafe");
    expect(officeRooms(true).map((r) => r.id)).toContain("cafe");
    expect(roomById("sales").href).toBe("/qtc");
  });

  it("keeps desks and seats inside their room", () => {
    for (const room of officeRooms(true)) {
      for (const [x, z] of [...deskSlots(room, 7), ...tableSeats(room, 6)]) {
        expect(x).toBeGreaterThan(room.x0);
        expect(x).toBeLessThan(room.x1);
        expect(z).toBeGreaterThan(room.z0);
        expect(z).toBeLessThan(room.z1);
      }
    }
    expect(deskSlots(roomById("creative"), 6)).toHaveLength(6);
  });
});

describe("creativeStatuses", () => {
  it("marks agents with queued or running tasks as working and QA as reviewing", () => {
    const s = creativeStatuses(
      [job("j1", "running")],
      { j1: [task("j1", "image", "running"), task("j1", "content", "succeeded"), task("j1", "qa", "queued"), task("j1", "video", "pending")] },
    );
    expect(s.image).toEqual({ status: "working", jobIds: ["j1"] });
    expect(s.qa.status).toBe("reviewing");
    expect(s.content.status).toBe("idle");
    expect(s.video.status).toBe("idle");
  });

  it("counts planning jobs for the planner and jobs awaiting approval for QA", () => {
    const s = creativeStatuses([job("j1", "planning"), job("j2", "awaiting_approval")], {});
    expect(s.planner).toEqual({ status: "working", jobIds: ["j1"] });
    expect(s.qa).toEqual({ status: "reviewing", jobIds: ["j2"] });
  });

  it("ignores tasks of finished jobs and shows queues without a worker as offline", () => {
    const s = creativeStatuses([job("j1", "completed")], { j1: [task("j1", "image", "running")] }, ["video"]);
    expect(s.image.status).toBe("idle");
    expect(s.video.status).toBe("offline");
  });
});

describe("Sales & Finance and meetings", () => {
  it("reads waiting items from the Quote-to-Cash dashboard, or null when unavailable", () => {
    expect(qtcWaiting(qtc)).toEqual({ sales_intake: 5, quotation: 2, finance: 3, collection: 1 });
    expect(qtcWaiting(null).finance).toBeNull();
  });

  it("follows the newest queued or running meeting only", () => {
    expect(activeMeeting([meeting("completed"), meeting("running")])?.status).toBe("running");
    expect(activeMeeting([meeting("failed")])).toBeNull();
  });

  it("names the agent who spoke last while the meeting runs", () => {
    const m = meeting("running");
    const msg = (kind: string, agent_id: string | null) => ({ seq: 1, round: 1, kind, agent_id, speaker: "", content: "", tokens: 0, cost_usd: 0, created_at: "" });
    expect(currentSpeaker(m, [msg("facilitator", null), msg("agent", "a1")] as Meeting["messages"])).toBe("team:a1");
    expect(currentSpeaker(m, [msg("agent", "a1"), msg("facilitator", null)] as Meeting["messages"])).toBeNull();
    expect(currentSpeaker(meeting("completed"), [msg("agent", "a1")] as Meeting["messages"])).toBeNull();
  });
});

describe("officeAgents", () => {
  it("places meeting attendees in the meeting room and everyone else at their desks", () => {
    const agents = officeAgents({ jobs: [], tasksByJob: {}, qtc, teams, meeting: meeting("running", ["a1", "gone"]) });
    const byId = Object.fromEntries(agents.map((a) => [a.id, a]));
    expect(byId["team:a1"]).toMatchObject({ room: "meeting", status: "meeting", color: "#fbbf24", avatar: "🦊" });
    expect(byId["team:a2"]).toMatchObject({ room: "team", status: "idle", avatar: "B", color: "#22d3ee" });
    // an attendee no longer in the team still sits at the table
    expect(byId["team:gone"]).toMatchObject({ room: "meeting" });
    expect(byId["qtc:quotation"]).toMatchObject({ room: "sales", status: "idle", waiting: 2 });
    expect(byId["creative:image"].room).toBe("creative");
    expect(byId.mira.room).toBe("mira");

    const spots = placeAgents(agents);
    const meetingRoom = roomById("meeting");
    const [x, z] = spots["team:a1"];
    expect(x).toBeGreaterThan(meetingRoom.x0);
    expect(z).toBeGreaterThan(meetingRoom.z0);
    expect(new Set(Object.values(spots).map((p) => p.join(","))).size).toBe(agents.length);
  });

  it("keeps everyone at their desks when no meeting runs", () => {
    const agents = officeAgents({ jobs: [], tasksByJob: {}, qtc: null, teams, meeting: null });
    expect(agents.filter((a) => a.room === "meeting")).toHaveLength(0);
  });
});

describe("canLoadBigModels", () => {
  const win = (wide: boolean, coarse: boolean, saveData = false) => ({
    matchMedia: (q: string) => ({ matches: q.includes("min-width") ? wide : coarse }) as MediaQueryList,
    navigator: { connection: { saveData } },
  });
  it("loads Mira's model on wide screens with a mouse, not on phones or with data saving", () => {
    expect(canLoadBigModels(win(true, false))).toBe(true);
    expect(canLoadBigModels(win(false, false))).toBe(false);
    expect(canLoadBigModels(win(true, true))).toBe(false);
    expect(canLoadBigModels(win(true, false, true))).toBe(false);
  });
});

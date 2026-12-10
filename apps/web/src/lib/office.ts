// Virtual Office: the floor plan and the pure rules that turn real data into what each character shows.
// No AI and no guesses: a creative agent is "working" only when one of its tasks is queued or running, an AI team
// member is "in a meeting" only when a meeting it attends is queued or running, and the Sales & Finance agents (which
// run only when asked and keep no run records) are shown as ready with the real number of items waiting.

import type { MessageKey } from "@/i18n/dictionaries";
import { ACTIVE_MEETING_STATUSES, AGENT_COLORS, type Meeting, type Team } from "./meetings";
import type { QtcSummary } from "@/components/qtc/QtcDashboard";
import { AGENTS, type Agent, type Job, type Task } from "./types";

/** The office appears only when the deployment enables it (NEXT_PUBLIC_OFFICE_ENABLED=1). */
export const OFFICE_ENABLED = process.env.NEXT_PUBLIC_OFFICE_ENABLED === "1" || process.env.NEXT_PUBLIC_OFFICE_ENABLED === "true";

export type RoomId = "creative" | "sales" | "cafe" | "team" | "mira" | "meeting";

export interface Room {
  id: RoomId;
  label: MessageKey;
  href: string;
  /** Floor rectangle in world units (x to the right, z towards the viewer). */
  x0: number;
  z0: number;
  x1: number;
  z1: number;
  /** Floor tint of the room. */
  color: string;
  /** Glass walls around the room. */
  walls: boolean;
}

// Two rows of three. The back row holds the working rooms, the front row the team, Mira and the meeting room.
const ROOMS: Room[] = [
  { id: "creative", label: "office.room.creative", href: "/jobs", x0: -15, z0: -8, x1: -5, z1: 0, color: "#3b2f5c", walls: true },
  { id: "sales", label: "office.room.sales", href: "/qtc", x0: -5, z0: -8, x1: 5, z1: 0, color: "#1f4a46", walls: true },
  { id: "cafe", label: "office.room.cafe", href: "/cafe", x0: 5, z0: -8, x1: 15, z1: 0, color: "#5a3a22", walls: false },
  { id: "team", label: "office.room.team", href: "/team", x0: -15, z0: 0, x1: -5, z1: 8, color: "#23395f", walls: false },
  { id: "mira", label: "office.room.mira", href: "/assistant", x0: -5, z0: 0, x1: 5, z1: 8, color: "#2c2f45", walls: false },
  { id: "meeting", label: "office.room.meeting", href: "/team", x0: 5, z0: 0, x1: 15, z1: 8, color: "#283a52", walls: true },
];

/** The rooms of this deployment: the café counter only when the café is switched on. */
export function officeRooms(cafeEnabled: boolean): Room[] {
  return ROOMS.filter((r) => r.id !== "cafe" || cafeEnabled);
}

export function roomById(id: RoomId): Room {
  return ROOMS.find((r) => r.id === id)!;
}

export function roomCentre(room: Room): [number, number] {
  return [(room.x0 + room.x1) / 2, (room.z0 + room.z1) / 2];
}

/** Desk spots for `n` characters in a room: rows of up to three, filled from the back, kept inside the walls. */
export function deskSlots(room: Room, n: number): [number, number][] {
  const perRow = 3;
  const rows = Math.max(1, Math.ceil(n / perRow));
  const w = room.x1 - room.x0;
  const d = room.z1 - room.z0;
  const out: [number, number][] = [];
  for (let i = 0; i < n; i++) {
    const row = Math.floor(i / perRow);
    const inRow = Math.min(perRow, n - row * perRow);
    const col = i % perRow;
    const x = room.x0 + (w * (col + 1)) / (inRow + 1);
    const z = room.z0 + (d * (row + 1)) / (rows + 1);
    out.push([round(x), round(z)]);
  }
  return out;
}

/** Seats around the round table in the middle of a room, evenly spaced, the first one at the back. */
export function tableSeats(room: Room, n: number, radius = 2.4): [number, number][] {
  const [cx, cz] = roomCentre(room);
  return Array.from({ length: n }, (_, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, n);
    return [round(cx + Math.cos(a) * radius), round(cz + Math.sin(a) * radius)];
  });
}

const round = (v: number) => Math.round(v * 100) / 100;

// ---- statuses ------------------------------------------------------------------------------------------------------

export type OfficeStatus = "working" | "reviewing" | "idle" | "offline" | "meeting";

export type OfficeAgentKind = "creative" | "qtc" | "team" | "mira";

export interface OfficeAgent {
  /** Stable id: `creative:image`, `qtc:finance`, `team:<agent id>`, `mira`. */
  id: string;
  kind: OfficeAgentKind;
  /** A dictionary key for built-in agents; a team member's own name otherwise. */
  name: { key: MessageKey } | { text: string };
  role: { key: MessageKey } | { text: string };
  room: RoomId;
  status: OfficeStatus;
  color: string;
  /** Live or waiting jobs this agent is part of (creative agents). */
  jobIds: string[];
  /** Items waiting in this agent's area (Sales & Finance agents), null when unknown. */
  waiting: number | null;
  /** Avatar letter or emoji for the text list and the badge over the character. */
  avatar: string;
}

export const CREATIVE_COLORS: Record<Agent, string> = {
  planner: "#a78bfa",
  content: "#f472b6",
  image: "#38bdf8",
  document: "#fbbf24",
  video: "#fb7185",
  qa: "#34d399",
};

export const QTC_AGENTS = ["sales_intake", "quotation", "finance", "collection"] as const;
export type QtcAgent = (typeof QTC_AGENTS)[number];

export const QTC_COLORS: Record<QtcAgent, string> = {
  sales_intake: "#2dd4bf",
  quotation: "#60a5fa",
  finance: "#a3e635",
  collection: "#fb923c",
};

const LIVE_JOB = new Set<Job["status"]>(["queued", "planning", "planned", "running", "cancelling"]);
const ACTIVE_TASK = new Set<Task["status"]>(["queued", "running"]);

/**
 * What each creative agent is doing, from live jobs and their tasks:
 * - working: one of its tasks is queued or running (the planner also while a job is being planned);
 * - reviewing: QA is checking (a QA task is queued or running), or a job waits for a person's approval;
 * - offline: nothing to do, or work waiting, but no worker serves its queue;
 * - idle: nothing to do.
 */
export function creativeStatuses(
  jobs: Job[],
  tasksByJob: Record<string, Task[]>,
  offlineQueues: string[] = [],
): Record<Agent, { status: OfficeStatus; jobIds: string[] }> {
  const out = Object.fromEntries(AGENTS.map((a) => [a, { status: "idle" as OfficeStatus, jobIds: [] as string[] }])) as Record<
    Agent,
    { status: OfficeStatus; jobIds: string[] }
  >;
  const add = (agent: Agent, jobId: string) => {
    if (!out[agent].jobIds.includes(jobId)) out[agent].jobIds.push(jobId);
  };
  for (const job of jobs) {
    if (job.status === "planning") add("planner", job.id);
    if (job.status === "awaiting_approval") add("qa", job.id);
    if (!LIVE_JOB.has(job.status)) continue;
    for (const task of tasksByJob[job.id] ?? []) {
      if (ACTIVE_TASK.has(task.status) && task.agent in out) add(task.agent, job.id);
    }
  }
  for (const agent of AGENTS) {
    const busy = out[agent].jobIds.length > 0;
    if (offlineQueues.includes(agent)) out[agent].status = "offline";
    else if (busy) out[agent].status = agent === "qa" ? "reviewing" : "working";
  }
  return out;
}

/** Items waiting in each Sales & Finance agent's area, from the Quote-to-Cash dashboard (null when unavailable). */
export function qtcWaiting(summary: QtcSummary | null | undefined): Record<QtcAgent, number | null> {
  return {
    sales_intake: summary ? summary.pipeline.count : null,
    quotation: summary ? summary.awaiting_approval.count : null,
    finance: summary ? summary.outstanding.count : null,
    collection: summary ? summary.overdue.count : null,
  };
}

/** The meeting the office follows: the newest one that is queued or running. */
export function activeMeeting(meetings: Meeting[]): Meeting | null {
  return meetings.find((m) => ACTIVE_MEETING_STATUSES.includes(m.status)) ?? null;
}

/** How many AI team members get a desk; attendees of a running meeting are always shown. */
export const MAX_TEAM_DESKS = 9;

/** Every character in the office, in a stable order. */
export function officeAgents(input: {
  jobs: Job[];
  tasksByJob: Record<string, Task[]>;
  offlineQueues?: string[];
  qtc: QtcSummary | null | undefined;
  teams: Team[];
  meeting: Meeting | null;
}): OfficeAgent[] {
  const creative = creativeStatuses(input.jobs, input.tasksByJob, input.offlineQueues);
  const waiting = qtcWaiting(input.qtc);
  const attending = new Set(input.meeting?.attendees.map((a) => a.id) ?? []);

  const agents: OfficeAgent[] = AGENTS.map((a) => ({
    id: `creative:${a}`,
    kind: "creative",
    name: { key: `agent.${a}` as MessageKey },
    role: { key: `office.role.${a}` as MessageKey },
    room: "creative",
    status: creative[a].status,
    color: CREATIVE_COLORS[a],
    jobIds: creative[a].jobIds,
    waiting: null,
    avatar: a.slice(0, 1).toUpperCase(),
  }));
  for (const a of QTC_AGENTS) {
    agents.push({
      id: `qtc:${a}`,
      kind: "qtc",
      name: { key: `office.agent.${a}` as MessageKey },
      role: { key: `office.role.${a}` as MessageKey },
      room: "sales",
      status: "idle",
      color: QTC_COLORS[a],
      jobIds: [],
      waiting: waiting[a],
      avatar: a.slice(0, 1).toUpperCase(),
    });
  }
  // Team members: everyone attending the live meeting, then the rest of the teams' members up to the desk limit.
  const seen = new Set<string>();
  const members = input.teams.flatMap((t) => t.agents);
  const attendees = members.filter((m) => attending.has(m.id));
  // A meeting snapshot may list an attendee who has since left the team: still show them at the table.
  for (const a of input.meeting?.attendees ?? []) {
    if (!attendees.some((m) => m.id === a.id)) attendees.push({ ...a, team_id: input.meeting!.team_id });
  }
  const others = members.filter((m) => !attending.has(m.id)).slice(0, Math.max(0, MAX_TEAM_DESKS - attendees.length));
  for (const m of [...attendees, ...others]) {
    if (seen.has(m.id)) continue;
    seen.add(m.id);
    agents.push({
      id: `team:${m.id}`,
      kind: "team",
      name: { text: m.name },
      role: { text: m.role },
      room: attending.has(m.id) ? "meeting" : "team",
      status: attending.has(m.id) ? "meeting" : "idle",
      color: AGENT_COLORS[m.color] ?? AGENT_COLORS.cyan,
      jobIds: [],
      waiting: null,
      avatar: m.avatar || m.name.slice(0, 1).toUpperCase(),
    });
  }
  agents.push({
    id: "mira",
    kind: "mira",
    name: { key: "office.agent.mira" },
    role: { key: "office.role.mira" },
    room: "mira",
    status: "idle",
    color: "#f0abfc",
    jobIds: [],
    waiting: null,
    avatar: "M",
  });
  return agents;
}


/** Where every character stands: desks in its room, or a seat at the meeting table. */
export function placeAgents(agents: OfficeAgent[]): Record<string, [number, number]> {
  const out: Record<string, [number, number]> = {};
  const byRoom = new Map<RoomId, OfficeAgent[]>();
  for (const a of agents) byRoom.set(a.room, [...(byRoom.get(a.room) ?? []), a]);
  for (const [roomId, list] of byRoom) {
    const room = roomById(roomId);
    const spots = roomId === "meeting" ? tableSeats(room, list.length) : roomId === "mira" ? [roomCentre(room)] : deskSlots(room, list.length);
    list.forEach((a, i) => {
      out[a.id] = spots[i] ?? roomCentre(room);
    });
  }
  return out;
}

/** The speaker of the newest line in the meeting (an attendee id), to highlight at the table. */
export function currentSpeaker(meeting: Meeting | null, messages: Meeting["messages"]): string | null {
  if (!meeting || !ACTIVE_MEETING_STATUSES.includes(meeting.status)) return null;
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.kind === "agent" && m.agent_id) return `team:${m.agent_id}`;
    if (m.kind === "facilitator" || m.kind === "user") return null;
  }
  return null;
}

/** Whether this device should load the large 3D model of Mira (8 MB): not on phones or when data saving is on. */
export function canLoadBigModels(win: { matchMedia: (query: string) => { matches: boolean }; navigator?: object }): boolean {
  const connection = (win.navigator as { connection?: { saveData?: boolean } } | undefined)?.connection;
  if (connection?.saveData) return false;
  return win.matchMedia("(min-width: 768px)").matches && !win.matchMedia("(pointer: coarse)").matches;
}

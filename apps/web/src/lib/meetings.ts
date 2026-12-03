// AI team meetings: types and pure helpers for the /team pages (API: /v1/ai-team).

export type MeetingLanguage = "th" | "en";
export type MeetingStatus = "queued" | "running" | "completed" | "stopped" | "failed";
export type MessageKind = "agent" | "facilitator" | "user" | "system";
export type WorkType = "none" | "content" | "image" | "document" | "video";

export const ACTIVE_MEETING_STATUSES: readonly MeetingStatus[] = ["queued", "running"];

export interface TeamAgent {
  id: string;
  team_id: string;
  name: string;
  role: string;
  persona: string;
  model: string;
  avatar: string;
  color: string;
}

export interface Team {
  id: string;
  name: string;
  description: string;
  agents: TeamAgent[];
  meetings: number;
  created_at: string;
}

export interface AgentInput {
  name: string;
  role: string;
  persona: string;
  model: string;
  avatar: string;
}

export interface TeamConfig {
  enabled: boolean;
  models: string[];
  default_model: string;
  provider_configured: boolean;
  demo_mode: boolean;
  limits: { max_rounds: number; max_tokens: number; max_budget_usd: number; max_attendees: number };
  defaults: { max_rounds: number; max_tokens: number; budget_usd: number };
}

export interface Attendee {
  id: string;
  name: string;
  role: string;
  persona: string;
  model: string;
  avatar: string;
  color: string;
}

export interface MeetingMessage {
  seq: number;
  round: number;
  kind: MessageKind;
  agent_id: string | null;
  speaker: string;
  content: string;
  tokens: number;
  cost_usd: number;
  created_at: string;
}

export interface ActionItem {
  id: string;
  title: string;
  owner: string;
  owner_agent_id: string | null;
  due: string;
  work_type: WorkType;
  job_command: string;
  job_id: string | null;
}

export interface Minutes {
  summary: string;
  key_points: string[];
  decisions: string[];
  action_items: ActionItem[];
  open_questions: string[];
  generated_by: "ai" | "fallback" | "demo";
}

export interface Meeting {
  id: string;
  team_id: string;
  team_name: string;
  topic: string;
  agenda: string;
  language: MeetingLanguage;
  attendees: Attendee[];
  facilitator_model: string;
  status: MeetingStatus;
  stop_requested: boolean;
  max_rounds: number;
  max_tokens: number;
  budget_usd: number;
  rounds_done: number;
  tokens_used: number;
  cost_usd: number;
  end_reason: string | null;
  is_demo: boolean;
  minutes: Minutes | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  messages: MeetingMessage[];
}

export interface MeetingList {
  items: Meeting[];
  total: number;
}

export interface StartMeetingRequest {
  team_id: string;
  topic: string;
  agenda: string;
  attendee_ids: string[];
  language: MeetingLanguage;
  max_rounds: number;
  max_tokens: number;
  budget_usd: number;
}

export function isActive(status: MeetingStatus): boolean {
  return ACTIVE_MEETING_STATUSES.includes(status);
}

/** Adds newly polled messages to what is already shown, by sequence number, without duplicates. */
export function mergeMessages(current: MeetingMessage[], incoming: MeetingMessage[]): MeetingMessage[] {
  if (incoming.length === 0) return current;
  const bySeq = new Map(current.map((m) => [m.seq, m]));
  for (const m of incoming) bySeq.set(m.seq, m);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

export function lastSeq(messages: MeetingMessage[]): number {
  return messages.length ? messages[messages.length - 1].seq : 0;
}

/** Accent colours for team members (keys match the API's COLORS). */
export const AGENT_COLORS: Record<string, string> = {
  cyan: "#22d3ee",
  violet: "#a78bfa",
  amber: "#fbbf24",
  emerald: "#34d399",
  rose: "#fb7185",
  sky: "#38bdf8",
  lime: "#a3e635",
  orange: "#fb923c",
};

export const FACILITATOR_VISUAL = { avatar: "🧭", color: "#7fb0ff" };
export const PERSON_VISUAL = { avatar: "🙋", color: "#e8eef9" };

export interface SpeakerVisual {
  avatar: string;
  color: string;
  role: string;
}

/** Avatar, colour and role for a transcript line (attendees from the meeting's own snapshot). */
export function speakerVisual(message: MeetingMessage, attendees: Attendee[]): SpeakerVisual {
  if (message.kind === "facilitator") return { ...FACILITATOR_VISUAL, role: "" };
  if (message.kind === "user") return { ...PERSON_VISUAL, role: "" };
  const a = attendees.find((x) => x.id === message.agent_id) ?? attendees.find((x) => x.name === message.speaker);
  return a ? attendeeVisual(a) : { avatar: message.speaker.slice(0, 1).toUpperCase(), color: AGENT_COLORS.cyan, role: "" };
}

export function attendeeVisual(a: Pick<Attendee, "avatar" | "name" | "color" | "role">): SpeakerVisual {
  return {
    avatar: a.avatar || a.name.slice(0, 1).toUpperCase(),
    color: AGENT_COLORS[a.color] ?? AGENT_COLORS.cyan,
    role: a.role,
  };
}

/**
 * Who speaks next while a meeting runs (for the "thinking…" line): the facilitator opens, attendees follow in order,
 * and the facilitator reviews after the last attendee. Returns null when the order cannot be told.
 */
export function nextSpeaker(messages: MeetingMessage[], attendees: Attendee[]): { kind: "facilitator" } | { kind: "agent"; attendee: Attendee } | null {
  const spoken = messages.filter((m) => m.kind === "agent" || m.kind === "facilitator");
  const last = spoken[spoken.length - 1];
  if (!last) return { kind: "facilitator" };
  if (attendees.length === 0) return null;
  if (last.kind === "facilitator") return { kind: "agent", attendee: attendees[0] };
  const i = attendees.findIndex((a) => a.id === last.agent_id);
  if (i < 0) return null;
  return i + 1 < attendees.length ? { kind: "agent", attendee: attendees[i + 1] } : { kind: "facilitator" };
}

/** Creative agents a job needs for an action item's work type. */
export function agentsForWork(work: WorkType): ("content" | "image" | "document" | "video")[] {
  return work === "none" ? ["content"] : [work];
}

/** Validates the start-meeting form; returns a message key suffix or null. */
export function validateMeeting(
  req: Pick<StartMeetingRequest, "topic" | "attendee_ids" | "max_rounds" | "budget_usd" | "max_tokens">,
  limits: TeamConfig["limits"],
): "topic" | "attendees" | "rounds" | "budget" | "tokens" | null {
  if (req.topic.trim().length < 3) return "topic";
  if (req.attendee_ids.length < 2 || req.attendee_ids.length > limits.max_attendees) return "attendees";
  if (!Number.isInteger(req.max_rounds) || req.max_rounds < 1 || req.max_rounds > limits.max_rounds) return "rounds";
  if (!(req.budget_usd > 0) || req.budget_usd > limits.max_budget_usd) return "budget";
  if (!Number.isInteger(req.max_tokens) || req.max_tokens < 2000 || req.max_tokens > limits.max_tokens) return "tokens";
  return null;
}

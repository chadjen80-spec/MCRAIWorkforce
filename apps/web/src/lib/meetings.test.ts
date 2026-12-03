import { describe, expect, it } from "vitest";
import {
  agentsForWork,
  lastSeq,
  mergeMessages,
  nextSpeaker,
  speakerVisual,
  validateMeeting,
  type Attendee,
  type MeetingMessage,
} from "./meetings";

const attendees: Attendee[] = [
  { id: "a1", name: "Nova", role: "Planner", persona: "", model: "", avatar: "🧭", color: "violet" },
  { id: "a2", name: "Max", role: "Copywriter", persona: "", model: "gpt-4.1", avatar: "", color: "nope" },
];

function msg(seq: number, kind: MeetingMessage["kind"], speaker: string, agent_id: string | null = null): MeetingMessage {
  return { seq, round: 1, kind, agent_id, speaker, content: `${speaker} ${seq}`, tokens: 0, cost_usd: 0, created_at: "2026-12-04T00:00:00Z" };
}

describe("meetings helpers", () => {
  it("merges polled messages in order without duplicates", () => {
    const a = [msg(1, "facilitator", "F"), msg(2, "agent", "Nova", "a1")];
    const merged = mergeMessages(a, [msg(2, "agent", "Nova", "a1"), msg(4, "user", "Me"), msg(3, "agent", "Max", "a2")]);
    expect(merged.map((m) => m.seq)).toEqual([1, 2, 3, 4]);
    expect(lastSeq(merged)).toBe(4);
    expect(mergeMessages(a, [])).toBe(a);
    expect(lastSeq([])).toBe(0);
  });

  it("knows who speaks next", () => {
    expect(nextSpeaker([], attendees)).toEqual({ kind: "facilitator" });
    expect(nextSpeaker([msg(1, "facilitator", "F")], attendees)).toEqual({ kind: "agent", attendee: attendees[0] });
    // A person's comment does not change the order.
    expect(nextSpeaker([msg(1, "facilitator", "F"), msg(2, "agent", "Nova", "a1"), msg(3, "user", "Me")], attendees)).toEqual({
      kind: "agent",
      attendee: attendees[1],
    });
    expect(nextSpeaker([msg(1, "facilitator", "F"), msg(2, "agent", "Nova", "a1"), msg(3, "agent", "Max", "a2")], attendees)).toEqual({
      kind: "facilitator",
    });
  });

  it("gives each speaker an avatar and colour", () => {
    expect(speakerVisual(msg(1, "agent", "Nova", "a1"), attendees)).toMatchObject({ avatar: "🧭", color: "#a78bfa", role: "Planner" });
    // no avatar and an unknown colour: initial and the default colour
    expect(speakerVisual(msg(2, "agent", "Max", "a2"), attendees)).toMatchObject({ avatar: "M", color: "#22d3ee" });
    expect(speakerVisual(msg(3, "facilitator", "Facilitator"), attendees).avatar).toBe("🧭");
    expect(speakerVisual(msg(4, "user", "Owner"), attendees).avatar).toBe("🙋");
  });

  it("validates the start form against the server's limits", () => {
    const limits = { max_rounds: 6, max_tokens: 300000, max_budget_usd: 5, max_attendees: 8 };
    const ok = { topic: "Plan December", attendee_ids: ["a1", "a2"], max_rounds: 3, budget_usd: 0.5, max_tokens: 60000 };
    expect(validateMeeting(ok, limits)).toBeNull();
    expect(validateMeeting({ ...ok, topic: " a " }, limits)).toBe("topic");
    expect(validateMeeting({ ...ok, attendee_ids: ["a1"] }, limits)).toBe("attendees");
    expect(validateMeeting({ ...ok, max_rounds: 7 }, limits)).toBe("rounds");
    expect(validateMeeting({ ...ok, budget_usd: 0 }, limits)).toBe("budget");
    expect(validateMeeting({ ...ok, budget_usd: Number.NaN }, limits)).toBe("budget");
    expect(validateMeeting({ ...ok, max_tokens: 100 }, limits)).toBe("tokens");
  });

  it("maps work types to the job agents", () => {
    expect(agentsForWork("image")).toEqual(["image"]);
    expect(agentsForWork("none")).toEqual(["content"]);
  });
});

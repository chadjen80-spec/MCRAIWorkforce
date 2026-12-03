import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.fn();
vi.mock("@/lib/api", () => ({ api: (...args: unknown[]) => api(...args) }));

import { askMeeting, confirmMeeting } from "./meetingAssistant";

describe("Mira's AI-team commands", () => {
  beforeEach(() => api.mockReset());

  it("marks a meeting answer so a yes goes back to the AI-team assistant", async () => {
    api.mockResolvedValue({
      intent: "start_meeting",
      reply: "Start a meeting?",
      data: { link: "/team" },
      confirm: { action: "start_meeting", payload: { team_id: "t1", topic: "Pricing", attendee_ids: ["a", "b"] } },
    });
    const answer = await askMeeting("AI team, hold a meeting about pricing", "en");
    expect(api).toHaveBeenCalledWith("/v1/ai-team/assistant", expect.objectContaining({ method: "POST", body: { text: "AI team, hold a meeting about pricing", language: "en" } }));
    expect(answer?.source).toBe("meeting");
    expect(answer?.confirm?.action).toBe("start_meeting");
  });

  it("answers null when it is not a meeting command, the feature is off, or the call fails", async () => {
    api.mockResolvedValueOnce({ intent: null, reply: "", data: {}, confirm: null });
    expect(await askMeeting("ใบเสนอราคา", "th")).toBeNull();
    api.mockRejectedValueOnce(new Error("404 FEATURE_DISABLED"));
    expect(await askMeeting("ประชุมถึงไหนแล้ว", "th")).toBeNull();
  });

  it("sends the yes with an idempotency key", async () => {
    api.mockResolvedValue({ intent: "start_meeting", reply: "Started.", data: { link: "/team/meetings/m1" }, confirm: null });
    const done = await confirmMeeting({ action: "start_meeting", payload: { team_id: "t1" } }, "en", "key-1");
    expect(api).toHaveBeenCalledWith("/v1/ai-team/assistant/confirm", {
      method: "POST",
      body: { action: "start_meeting", payload: { team_id: "t1" }, language: "en", idempotency_key: "key-1" },
    });
    expect(done.data.link).toBe("/team/meetings/m1");
  });
});

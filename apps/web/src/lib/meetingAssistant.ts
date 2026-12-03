// Mira's AI-team commands ("ให้ทีม AI ประชุมเรื่อง …", "ประชุมถึงไหนแล้ว", "สรุปการประชุมล่าสุด", "หยุดประชุม", "ทีม AI มีใครบ้าง").
// The server classifies the text with fixed rules (no AI, no cost) and answers from real meeting records. Starting or
// stopping a meeting, or making a starter team, comes back with `confirm` and runs only after a yes. `intent: null`, or
// any failure (feature off, network), means "not a meeting command" and Mira carries on with her other flows.

import type { Locale } from "@/i18n/dictionaries";
import { api } from "@/lib/api";
import type { QtcAnswer, QtcConfirm } from "@/lib/qtcAssistant";

type MeetingReply = Omit<QtcAnswer, "agent" | "source">;

function shape(answer: MeetingReply): QtcAnswer {
  return { ...answer, agent: "meeting", source: "meeting" };
}

export async function askMeeting(text: string, locale: Locale, signal?: AbortSignal): Promise<QtcAnswer | null> {
  try {
    const answer = await api<MeetingReply>("/v1/ai-team/assistant", { method: "POST", body: { text, language: locale }, signal });
    return answer.intent ? shape(answer) : null;
  } catch {
    return null;
  }
}

export async function confirmMeeting(confirm: QtcConfirm, locale: Locale, idempotencyKey: string): Promise<QtcAnswer> {
  const done = await api<MeetingReply>("/v1/ai-team/assistant/confirm", {
    method: "POST",
    body: { action: confirm.action, payload: confirm.payload, language: locale, idempotency_key: idempotencyKey },
  });
  return shape(done);
}

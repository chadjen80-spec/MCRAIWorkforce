// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@/i18n/I18nProvider";
import { dictionaries } from "@/i18n/dictionaries";
import type { Meeting, MeetingMessage } from "@/lib/meetings";
import { MeetingRoom } from "./MeetingRoom";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

const th = dictionaries.th;

function message(seq: number, kind: MeetingMessage["kind"], speaker: string, content: string, agent_id: string | null = null): MeetingMessage {
  return { seq, round: kind === "facilitator" && seq === 1 ? 0 : 1, kind, agent_id, speaker, content, tokens: 100, cost_usd: 0.001, created_at: "2026-12-04T03:00:00Z" };
}

const base: Meeting = {
  id: "m1",
  team_id: "t1",
  team_name: "ทีมการตลาด AI",
  topic: "โปรโมชันเดือนธันวาคม",
  agenda: "1. ช่องทาง\n2. งบประมาณ",
  language: "th",
  attendees: [
    { id: "a1", name: "ฟ้า", role: "นักวางแผนการตลาด", persona: "", model: "", avatar: "🧭", color: "violet" },
    { id: "a2", name: "ต้น", role: "นักเขียนคอนเทนต์", persona: "", model: "", avatar: "✍️", color: "amber" },
    { id: "a3", name: "พลอย", role: "นักวิเคราะห์การเงิน", persona: "", model: "", avatar: "📊", color: "emerald" },
  ],
  facilitator_model: "",
  status: "running",
  stop_requested: false,
  max_rounds: 3,
  max_tokens: 60000,
  budget_usd: 0.5,
  rounds_done: 0,
  tokens_used: 300,
  cost_usd: 0.003,
  end_reason: null,
  is_demo: false,
  minutes: null,
  error_code: null,
  error_message: null,
  created_at: "2026-12-04T03:00:00Z",
  started_at: "2026-12-04T03:00:00Z",
  finished_at: null,
  messages: [],
};

const first = [message(1, "facilitator", "ผู้ดำเนินการประชุม", "เปิดประชุมค่ะ"), message(2, "agent", "ฟ้า", "เริ่มที่ LINE OA", "a1")];
const minutes = {
  summary: "ตกลงทำโปร LINE OA สองสัปดาห์",
  key_points: ["LINE OA เข้าถึงลูกค้าเดิม"],
  decisions: ["ทำโปรสองสัปดาห์"],
  action_items: [
    { id: "i1", title: "เขียนบรอดแคสต์ 3 ข้อความ", owner: "ต้น", owner_agent_id: "a2", due: "สัปดาห์หน้า", work_type: "content" as const,
      job_command: "เขียนข้อความ LINE OA 3 ข้อความ", job_id: null },
  ],
  open_questions: [],
  generated_by: "ai" as const,
};

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** A fake server: the meeting goes on while polled, then ends with minutes. */
function server({ endAfterPolls = 2 } = {}) {
  let polls = 0;
  let stopped = false;
  const calls: { url: string; method: string; body?: unknown }[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (method === "POST" && url.endsWith("/comments")) return reply(message(9, "user", "Owner", "ขอให้งบไม่เกิน 5,000 บาท"), 201);
    if (method === "POST" && url.endsWith("/stop")) {
      stopped = true;
      return reply({ ...base, stop_requested: true });
    }
    if (method === "POST" && url.includes("/action-items/")) return reply({ job_id: "job-9", status: "queued", created: true }, 201);
    polls += 1;
    if (!url.includes("after_seq")) return reply({ ...base, messages: first });
    if (polls < endAfterPolls) return reply({ ...base, stop_requested: stopped, messages: [message(3, "agent", "ต้น", "เขียนแคปชันสั้นๆ", "a2")] });
    return reply({ ...base, status: "completed", end_reason: "concluded", rounds_done: 1, minutes, messages: [message(4, "facilitator", "ผู้ดำเนินการประชุม", "ปิดประชุมค่ะ")] });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

function renderRoom() {
  return render(
    <I18nProvider>
      <MeetingRoom id="m1" pollMs={5} />
    </I18nProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MeetingRoom", () => {
  it("shows the meeting live with names, roles and avatars, then the saved minutes", async () => {
    const { calls } = server({ endAfterPolls: 3 });
    renderRoom();
    expect(await screen.findByText("เปิดประชุมค่ะ")).toBeTruthy();
    expect(screen.getByText("เริ่มที่ LINE OA")).toBeTruthy();
    const nova = screen.getByText("เริ่มที่ LINE OA").closest("article")!;
    expect(within(nova).getByRole("img", { name: "ฟ้า" }).textContent).toBe("🧭");
    expect(within(nova).getByText("นักวางแผนการตลาด")).toBeTruthy();

    expect(await screen.findByText("เขียนแคปชันสั้นๆ")).toBeTruthy();
    expect(await screen.findByText("ปิดประชุมค่ะ")).toBeTruthy();
    expect(await screen.findByText(minutes.summary)).toBeTruthy();
    expect(screen.getByText("ทำโปรสองสัปดาห์")).toBeTruthy();
    expect(screen.getByText(th["meeting.status.completed"])).toBeTruthy();

    // Polling asked only for new lines and stopped once the meeting ended.
    const gets = calls.filter((c) => c.method === "GET");
    expect(gets[0].url).toBe("/api/proxy/v1/ai-team/meetings/m1");
    expect(gets[1].url).toBe("/api/proxy/v1/ai-team/meetings/m1?after_seq=2");
    const count = gets.length;
    await new Promise((r) => setTimeout(r, 40));
    expect(calls.filter((c) => c.method === "GET").length).toBe(count);
    // The transcript shows each line once.
    expect(screen.getAllByText("เริ่มที่ LINE OA")).toHaveLength(1);
  });

  it("lets a person add a comment and stop the meeting", async () => {
    const { calls } = server({ endAfterPolls: 1000 });
    renderRoom();
    await screen.findByText("เปิดประชุมค่ะ");
    fireEvent.change(screen.getByLabelText(th["meeting.comment.label"]), { target: { value: "  ขอให้งบไม่เกิน 5,000 บาท " } });
    fireEvent.click(screen.getByRole("button", { name: th["meeting.comment.send"] }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/comments"))).toBe(true));
    expect(calls.find((c) => c.url.endsWith("/comments"))!.body).toEqual({ text: "ขอให้งบไม่เกิน 5,000 บาท" });

    fireEvent.click(screen.getByRole("button", { name: th["meeting.stop"] }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/proxy/v1/ai-team/meetings/m1/stop" && c.method === "POST")).toBe(true));
    expect(await screen.findAllByText(th["meeting.stopping"])).not.toHaveLength(0);
  });

  it("turns an action item into a job only after the person confirms the work order", async () => {
    const { calls } = server({ endAfterPolls: 1 });
    renderRoom();
    await screen.findByText(minutes.summary);
    fireEvent.click(screen.getByRole("button", { name: th["meeting.minutes.makeJob"] }));
    expect(calls.some((c) => c.url.includes("/action-items/"))).toBe(false);
    const order = screen.getByLabelText(th["meeting.minutes.workOrder"]) as HTMLTextAreaElement;
    expect(order.value).toBe("เขียนข้อความ LINE OA 3 ข้อความ");
    fireEvent.change(order, { target: { value: "เขียนข้อความ LINE OA 3 ข้อความ โทนสนุก" } });
    fireEvent.click(screen.getByRole("button", { name: th["meeting.minutes.confirmCreate"] }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("/action-items/"))).toBe(true));
    const post = calls.find((c) => c.url.includes("/action-items/"))!;
    expect(post.url).toBe("/api/proxy/v1/ai-team/meetings/m1/action-items/i1/job");
    expect(post.body).toEqual({ confirm: true, command: "เขียนข้อความ LINE OA 3 ข้อความ โทนสนุก", agents: ["content"], language: "th" });
  });
});

// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@/i18n/I18nProvider";
import { dictionaries } from "@/i18n/dictionaries";
import type { SceneAgent } from "./OfficeScene";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/lib/office", async (original) => ({ ...(await original<typeof import("@/lib/office")>()), OFFICE_ENABLED: true }));
// jsdom has no WebGL: the scene is replaced by a list of what it was asked to draw.
vi.mock("./OfficeScene", async (original) => ({
  ...(await original<typeof import("./OfficeScene")>()),
  OfficeScene: ({ agents, onPick }: { agents: SceneAgent[]; onPick: (p: { agent: string }) => void }) => (
    <ul data-testid="scene">
      {agents.map((a) => (
        <li key={a.id} data-room={a.desk ? "desk" : "table"} data-speaking={a.speaking}>
          <button type="button" onClick={() => onPick({ agent: a.id })}>
            {a.name}: {a.statusLabel}
          </button>
        </li>
      ))}
    </ul>
  ),
}));

const { OfficeView } = await import("./OfficeView");
const th = dictionaries.th;

function reply(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

const meeting = {
  id: "m1",
  team_id: "t1",
  team_name: "ทีมการตลาด AI",
  topic: "โปรโมชันเดือนธันวาคม",
  status: "running",
  stop_requested: false,
  attendees: [{ id: "a1", name: "ฟ้า", role: "นักวางแผน", persona: "", model: "", avatar: "🧭", color: "violet" }],
  messages: [],
};
const line = { seq: 1, round: 1, kind: "agent", agent_id: "a1", speaker: "ฟ้า", content: "เริ่มที่ LINE OA", tokens: 1, cost_usd: 0, created_at: "2026-12-09T03:00:00Z" };

function server() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/v1/dashboard/summary")) return reply({ active_jobs: 1, offline_queues: ["video"], recent_artifacts: [] });
      if (url.includes("/v1/jobs/j1/tasks")) return reply({ items: [{ id: "t", job_id: "j1", agent: "image", status: "running" }] });
      if (url.includes("/v1/jobs")) return reply({ items: [{ id: "j1", status: "running", command: "ทำโปสเตอร์ลดราคา" }], total: 1, limit: 30, offset: 0 });
      if (url.includes("/v1/qtc/dashboard")) return new Response("{}", { status: 403 });
      if (url.includes("/v1/ai-team/teams")) {
        return reply([{ id: "t1", name: "ทีม", description: "", meetings: 1, created_at: "", agents: [
          { id: "a1", team_id: "t1", name: "ฟ้า", role: "นักวางแผน", persona: "", model: "", avatar: "🧭", color: "violet" },
          { id: "a2", team_id: "t1", name: "ต้น", role: "นักเขียน", persona: "", model: "", avatar: "", color: "amber" },
        ] }]);
      }
      if (url.includes("/v1/ai-team/meetings/m1")) return reply({ ...meeting, messages: [line] });
      if (url.includes("/v1/ai-team/meetings")) return reply({ items: [meeting], total: 1 });
      return new Response("{}", { status: 404 });
    }),
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("OfficeView", () => {
  it("shows statuses from real jobs and gathers a running meeting's attendees at the table with its transcript", async () => {
    server();
    render(
      <I18nProvider>
        <OfficeView />
      </I18nProvider>,
    );
    const scene = await screen.findByTestId("scene");
    await waitFor(() => expect(within(scene).getByText(`${th["agent.image"]}: ${th["office.status.working"]}`)).toBeTruthy());
    expect(within(scene).getByText(`${th["agent.video"]}: ${th["office.status.offline"]}`)).toBeTruthy();
    expect(within(scene).getByText(`${th["agent.content"]}: ${th["office.status.idle"]}`)).toBeTruthy();
    // Sales & Finance figures are not available to this account: ready, with no made-up count
    expect(within(scene).getByText(`${th["office.agent.quotation"]}: ${th["office.status.ready"]}`)).toBeTruthy();

    const fah = await within(scene).findByText(`ฟ้า: ${th["office.status.meeting"]}`);
    expect(fah.closest("li")!.dataset.room).toBe("table");
    expect(within(scene).getByText(`ต้น: ${th["office.status.idle"]}`).closest("li")!.dataset.room).toBe("desk");

    // the live transcript, and the speaker highlighted
    expect(await screen.findByText("เริ่มที่ LINE OA")).toBeTruthy();
    expect(screen.getByText("โปรโมชันเดือนธันวาคม")).toBeTruthy();
    await waitFor(() => expect(fah.closest("li")!.dataset.speaking).toBe("true"));

    // clicking an agent opens its panel with its current job
    fireEvent.click(within(scene).getByText(`${th["agent.image"]}: ${th["office.status.working"]}`));
    expect(await screen.findByText(th["office.currentWork"])).toBeTruthy();
    expect(screen.getByText("ทำโปสเตอร์ลดราคา").closest("a")!.getAttribute("href")).toBe("/jobs/j1");
  });

  it("goes full screen with the button (filling the window where the browser has no full screen) and leaves with Esc", async () => {
    server();
    render(
      <I18nProvider>
        <OfficeView />
      </I18nProvider>,
    );
    const scene = await screen.findByTestId("scene");
    const office = scene.closest("[class*='grid']")!.parentElement!;
    expect(office.className).not.toContain("fixed");

    fireEvent.click(screen.getByRole("button", { name: th["office.fullscreen"] }));
    const exit = await screen.findByRole("button", { name: th["office.exitFullscreen"] });
    expect(exit.getAttribute("aria-pressed")).toBe("true");
    expect(office.className).toContain("fixed");
    expect(within(office).getByTestId("scene")).toBeTruthy(); // the scene and the side panel stay inside
    expect(within(office).getByText(th["office.rooms"])).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(await screen.findByRole("button", { name: th["office.fullscreen"] })).toBeTruthy();
    expect(office.className).not.toContain("fixed");
  });
});

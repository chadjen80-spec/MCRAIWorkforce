"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Avatar, MeetingStatusBadge, Transcript } from "@/components/meetings/MeetingParts";
import { useMeetingLive } from "@/components/meetings/MeetingRoom";
import type { QtcSummary } from "@/components/qtc/QtcDashboard";
import { Badge, Card, EmptyState, ErrorState, LoadingBlock, PageHeader, RefreshError, buttonClass, cx, type Tone } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { api } from "@/lib/api";
import { CAFE_NAV_ENABLED } from "@/lib/cafe";
import type { Meeting, MeetingList, MeetingMessage, Team } from "@/lib/meetings";
import {
  OFFICE_ENABLED,
  activeMeeting,
  currentSpeaker,
  officeAgents,
  officeRooms,
  placeAgents,
  type OfficeAgent,
  type OfficeStatus,
  type RoomId,
} from "@/lib/office";
import { LIVE_STATUSES, fetchOpsSnapshot } from "@/lib/opsSnapshot";
import type { ItemList, Task } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useFullScreen } from "@/lib/useFullScreen";
import { OfficeScene, STATUS_COLORS, type SceneAgent, type ScenePick } from "./OfficeScene";

const POLL_MS = 8000;
const SLOW_POLL_MS = 30000;
/** Task lists are read for at most this many live jobs per refresh. */
const MAX_TASK_JOBS = 8;

const STATUS_TONE: Record<OfficeStatus, Tone> = { working: "success", reviewing: "warn", meeting: "info", idle: "neutral", offline: "danger" };

export function OfficeView() {
  const { t } = useI18n();
  if (!OFFICE_ENABLED) {
    return (
      <>
        <PageHeader title={t("office.title")} />
        <EmptyState title={t("office.disabled")} hint={t("office.disabledHint")} />
      </>
    );
  }
  return <Office />;
}

function Office() {
  const { t } = useI18n();
  const router = useRouter();
  const [selected, setSelected] = useState<string | null>(null);
  const [sceneFailed, setSceneFailed] = useState(false);
  const [live, setLive] = useState<{ meeting: Meeting; messages: MeetingMessage[] } | null>(null);

  // Real data only: jobs and their tasks, the Quote-to-Cash figures, AI teams and their meetings.
  const ops = useApi("office:ops", (signal) => fetchOpsSnapshot(signal), { interval: POLL_MS });
  const liveJobIds = (ops.data?.jobs ?? []).filter((j) => LIVE_STATUSES.includes(j.status)).slice(0, MAX_TASK_JOBS).map((j) => j.id);
  const tasks = useApi(
    liveJobIds.length ? `office:tasks:${liveJobIds.join(",")}` : null,
    async (signal) => {
      const lists = await Promise.all(liveJobIds.map((id) => api<ItemList<Task>>(`/v1/jobs/${id}/tasks`, { signal })));
      return Object.fromEntries(liveJobIds.map((id, i) => [id, lists[i].items]));
    },
    { interval: POLL_MS },
  );
  // Optional areas: a missing permission or a switched-off feature leaves that area empty instead of failing the page.
  const qtc = useApi("office:qtc", (signal) => api<QtcSummary>("/v1/qtc/dashboard", { signal }).catch(() => null), { interval: SLOW_POLL_MS });
  const teams = useApi("office:teams", (signal) => api<Team[]>("/v1/ai-team/teams", { signal }).catch(() => [] as Team[]), {
    interval: SLOW_POLL_MS,
  });
  const meetings = useApi(
    "office:meetings",
    (signal) => api<MeetingList>("/v1/ai-team/meetings", { signal, query: { limit: 5 } }).catch(() => ({ items: [], total: 0 }) as MeetingList),
    { interval: POLL_MS },
  );

  const followed = activeMeeting(meetings.data?.items ?? []);
  const followedId = followed?.id ?? null;
  // The live view of the meeting is fresher than the list; drop it once the list moves on to another (or no) meeting.
  const meeting = live && live.meeting.id === followedId ? live.meeting : followed;
  const messages = useMemo(() => (live && live.meeting.id === followedId ? live.messages : []), [live, followedId]);
  const meetingRunning = meeting && (meeting.status === "queued" || meeting.status === "running") ? meeting : null;

  const agents = useMemo(
    () =>
      officeAgents({
        jobs: ops.data?.jobs ?? [],
        tasksByJob: tasks.data ?? {},
        offlineQueues: ops.data?.summary.offline_queues ?? [],
        qtc: qtc.data,
        teams: teams.data ?? [],
        meeting: meetingRunning,
      }),
    [ops.data, tasks.data, qtc.data, teams.data, meetingRunning],
  );
  const speaking = currentSpeaker(meetingRunning, messages);
  const rooms = useMemo(() => officeRooms(CAFE_NAV_ENABLED), []);

  const text = useCallback((v: OfficeAgent["name"]) => ("key" in v ? t(v.key) : v.text), [t]);
  const statusLabel = useCallback(
    (a: OfficeAgent) => {
      if (a.kind === "qtc") return a.waiting ? t("office.status.readyWaiting", { n: a.waiting }) : t("office.status.ready");
      if (a.kind === "mira") return t("office.status.ready");
      return t(`office.status.${a.status}` as MessageKey);
    },
    [t],
  );

  const sceneRooms = useMemo(() => rooms.map((room) => ({ room, label: t(room.label) })), [rooms, t]);
  const sceneAgents = useMemo<SceneAgent[]>(() => {
    const spots = placeAgents(agents);
    return agents.map((a) => ({
      id: a.id,
      name: text(a.name),
      statusLabel: statusLabel(a),
      status: a.status,
      color: a.color,
      x: spots[a.id][0],
      z: spots[a.id][1],
      desk: a.room !== "meeting" && a.room !== "mira",
      speaking: a.id === speaking,
      selected: a.id === selected,
    }));
  }, [agents, text, statusLabel, speaking, selected]);

  const onPick = useCallback(
    (pick: ScenePick) => {
      if ("agent" in pick) setSelected(pick.agent);
      else if (pick.room === "meeting" && meetingRunning) setSelected(null);
      else router.push(rooms.find((r) => r.id === pick.room)?.href ?? "/office");
    },
    [router, rooms, meetingRunning],
  );
  const onFailed = useCallback(() => setSceneFailed(true), []);

  const selectedAgent = agents.find((a) => a.id === selected) ?? null;
  // Full screen: the office (scene and side panel) fills the screen; Esc or the button leaves it.
  const { ref: fullRef, fullScreen, windowFull, toggle: toggleFullScreen } = useFullScreen<HTMLDivElement>();

  if (ops.error && !ops.data) return <ErrorState error={ops.error} onRetry={ops.reload} />;

  return (
    <>
      <PageHeader title={t("office.title")} subtitle={t("office.subtitle")} />
      {ops.error && <RefreshError error={ops.error} onRetry={ops.reload} />}
      {followedId && <MeetingFollower key={followedId} id={followedId} onChange={setLive} />}
      <div
        ref={fullRef}
        className={cx(
          fullScreen && "flex h-full flex-col overflow-y-auto bg-bg p-3 sm:p-4",
          windowFull && "fixed inset-0 z-[60]",
        )}
      >
      <div
        className={cx(
          "grid gap-4 lg:grid-cols-[minmax(0,1fr)_24rem]",
          fullScreen && "lg:min-h-0 lg:flex-1 lg:grid-rows-[minmax(0,1fr)]",
        )}
      >
        <Card className={cx("overflow-hidden p-0", fullScreen && "flex flex-col")}>
          <div
            className={cx(
              "relative min-h-[22rem]",
              fullScreen ? "h-[80vh] lg:h-auto lg:min-h-0 lg:flex-1" : "h-[min(68vh,40rem)]",
            )}
          >
            {sceneFailed ? (
              <div className="flex h-full items-center justify-center p-6 text-center text-sm text-dim">{t("office.noWebgl")}</div>
            ) : ops.loading ? (
              <LoadingBlock className="h-full" />
            ) : (
              <OfficeScene
                rooms={sceneRooms}
                agents={sceneAgents}
                onPick={onPick}
                onFailed={onFailed}
                zoomInLabel={t("office.zoomIn")}
                zoomOutLabel={t("office.zoomOut")}
              />
            )}
            <Legend />
            <button
              type="button"
              onClick={() => void toggleFullScreen()}
              aria-pressed={fullScreen}
              aria-label={fullScreen ? t("office.exitFullscreen") : t("office.fullscreen")}
              title={fullScreen ? t("office.exitFullscreen") : t("office.fullscreen")}
              className="absolute top-3 right-3 flex size-9 items-center justify-center rounded-full bg-surface/85 text-ink shadow-sm backdrop-blur transition hover:bg-raised focus-visible:outline-2 focus-visible:outline-cyan"
            >
              <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                {fullScreen ? <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /> : <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />}
              </svg>
            </button>
          </div>
          <p className="border-t border-line px-4 py-2 text-xs text-dim">{t("office.hint")}</p>
        </Card>
        <aside className={cx("space-y-4", fullScreen && "lg:min-h-0 lg:overflow-y-auto")} aria-label={t("office.panel")}>
          {selectedAgent ? (
            <AgentPanel agent={selectedAgent} name={text(selectedAgent.name)} role={text(selectedAgent.role)} status={statusLabel(selectedAgent)} jobs={ops.data?.jobs ?? []} onClose={() => setSelected(null)} />
          ) : meetingRunning ? (
            <MeetingPanel meeting={meetingRunning} messages={messages} />
          ) : (
            <Card className="p-4">
              <h2 className="font-semibold">{t("office.noMeeting")}</h2>
              <p className="mt-1 text-sm text-dim">{t("office.noMeetingHint")}</p>
              <Link href="/team" className={cx(buttonClass("secondary", "sm"), "mt-3")}>
                {t("office.openTeam")}
              </Link>
            </Card>
          )}
          <RoomList rooms={rooms.map((r) => ({ id: r.id, label: t(r.label), href: r.href }))} agents={agents} text={text} statusLabel={statusLabel} onSelect={setSelected} selected={selected} />
        </aside>
      </div>
      </div>
    </>
  );
}

/** Follows the running meeting (only new lines are fetched) and hands it to the office. */
function MeetingFollower({ id, onChange }: { id: string; onChange: (v: { meeting: Meeting; messages: MeetingMessage[] } | null) => void }) {
  const { meeting, messages } = useMeetingLive(id);
  useEffect(() => {
    onChange(meeting ? { meeting, messages } : null);
  }, [meeting, messages, onChange]);
  return null;
}

function Legend() {
  const { t } = useI18n();
  const order: OfficeStatus[] = ["working", "reviewing", "meeting", "idle", "offline"];
  return (
    <ul className="pointer-events-none absolute top-3 left-3 flex flex-wrap gap-x-3 gap-y-1 rounded-lg bg-surface/85 px-3 py-1.5 text-xs text-dim">
      {order.map((s) => (
        <li key={s} className="flex items-center gap-1.5">
          <span className="size-2 rounded-full" style={{ background: STATUS_COLORS[s] }} aria-hidden="true" />
          {t(`office.status.${s}` as MessageKey)}
        </li>
      ))}
    </ul>
  );
}

function AgentPanel({
  agent,
  name,
  role,
  status,
  jobs,
  onClose,
}: {
  agent: OfficeAgent;
  name: string;
  role: string;
  status: string;
  jobs: { id: string; command: string; status: string }[];
  onClose: () => void;
}) {
  const { t } = useI18n();
  const mine = jobs.filter((j) => agent.jobIds.includes(j.id));
  const link =
    agent.kind === "qtc"
      ? { href: "/qtc", key: "office.openSales" as const }
      : agent.kind === "team"
        ? { href: "/team", key: "office.openTeam" as const }
        : agent.kind === "mira"
          ? { href: "/assistant", key: "office.talkToMira" as const }
          : { href: "/workforce", key: "office.giveWork" as const };
  return (
    <Card className="p-4">
      <div className="flex items-start gap-3">
        <Avatar avatar={agent.avatar} color={agent.color} label={name} />
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold">{name}</h2>
          <p className="text-sm text-dim">{role}</p>
        </div>
        <button type="button" onClick={onClose} className="rounded-md px-2 text-dim hover:text-ink" aria-label={t("common.close")}>
          ×
        </button>
      </div>
      <div className="mt-3">
        <Badge tone={agent.kind === "qtc" || agent.kind === "mira" ? "neutral" : STATUS_TONE[agent.status]}>{status}</Badge>
      </div>
      {agent.kind === "creative" && (
        <div className="mt-4">
          <h3 className="text-xs font-semibold tracking-wide text-dim uppercase">{t("office.currentWork")}</h3>
          {mine.length === 0 ? (
            <p className="mt-1 text-sm text-dim">{t("office.noWork")}</p>
          ) : (
            <ul className="mt-1 space-y-1">
              {mine.map((j) => (
                <li key={j.id}>
                  <Link href={`/jobs/${j.id}`} className="block truncate text-sm text-brand-soft hover:underline">
                    {j.command}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {agent.kind === "qtc" && <p className="mt-3 text-sm text-dim">{agent.waiting === null ? t("office.qtcUnavailable") : t("office.qtcNote")}</p>}
      <Link href={link.href} className={cx(buttonClass("primary", "sm"), "mt-4")}>
        {t(link.key)}
      </Link>
      {agent.kind !== "mira" && (
        <Link href="/assistant" className={cx(buttonClass("secondary", "sm"), "mt-4 ml-2")}>
          {t("office.askMira")}
        </Link>
      )}
    </Card>
  );
}

function MeetingPanel({ meeting, messages }: { meeting: Meeting; messages: MeetingMessage[] }) {
  const { t } = useI18n();
  return (
    <Card className="flex max-h-[70vh] flex-col p-0">
      <div className="border-b border-line p-4">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-dim">{t("office.liveMeeting")}</h2>
          <MeetingStatusBadge status={meeting.status} />
        </div>
        <p className="mt-1 font-semibold">{meeting.topic}</p>
        <p className="text-xs text-dim">{meeting.team_name}</p>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        <Transcript meeting={meeting} messages={messages} />
      </div>
      <div className="border-t border-line p-3">
        <Link href={`/team/meetings/${meeting.id}`} className={buttonClass("secondary", "sm")}>
          {t("office.openMeeting")}
        </Link>
      </div>
    </Card>
  );
}

/** The office as text: every room and who is in it. Always shown, so the page works without WebGL and with a screen reader. */
function RoomList({
  rooms,
  agents,
  text,
  statusLabel,
  onSelect,
  selected,
}: {
  rooms: { id: RoomId; label: string; href: string }[];
  agents: OfficeAgent[];
  text: (v: OfficeAgent["name"]) => string;
  statusLabel: (a: OfficeAgent) => string;
  onSelect: (id: string) => void;
  selected: string | null;
}) {
  const { t } = useI18n();
  return (
    <Card className="p-4">
      <h2 className="font-semibold">{t("office.rooms")}</h2>
      <ul className="mt-2 space-y-3">
        {rooms.map((room) => {
          const here = agents.filter((a) => a.room === room.id);
          return (
            <li key={room.id}>
              <Link href={room.href} className="text-sm font-medium text-brand-soft hover:underline">
                {room.label}
              </Link>
              {here.length > 0 && (
                <ul className="mt-1 flex flex-wrap gap-1.5">
                  {here.map((a) => (
                    <li key={a.id}>
                      <button
                        type="button"
                        onClick={() => onSelect(a.id)}
                        aria-pressed={selected === a.id}
                        className={cx(
                          "flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs",
                          selected === a.id ? "border-cyan text-ink" : "border-line text-dim hover:text-ink",
                        )}
                      >
                        <span className="size-2 rounded-full" style={{ background: STATUS_COLORS[a.status] }} aria-hidden="true" />
                        {text(a.name)}
                        <span className="sr-only">: {statusLabel(a)}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

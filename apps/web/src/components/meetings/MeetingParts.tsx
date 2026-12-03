"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, ErrorState, Spinner, cx, type Tone } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { ApiError, api, toApiError } from "@/lib/api";
import {
  FACILITATOR_VISUAL,
  PERSON_VISUAL,
  agentsForWork,
  attendeeVisual,
  nextSpeaker,
  speakerVisual,
  type ActionItem,
  type Attendee,
  type Meeting,
  type MeetingMessage,
  type MeetingStatus,
  type WorkType,
} from "@/lib/meetings";

const STATUS_TONE: Record<MeetingStatus, Tone> = {
  queued: "neutral",
  running: "info",
  completed: "success",
  stopped: "warn",
  failed: "danger",
};

export function MeetingStatusBadge({ status }: { status: MeetingStatus }) {
  const { t } = useI18n();
  return (
    <Badge tone={STATUS_TONE[status]}>
      {status === "running" && <span className="size-1.5 animate-pulse rounded-full bg-current" aria-hidden="true" />}
      {t(`meeting.status.${status}` as MessageKey)}
    </Badge>
  );
}

export function Avatar({ avatar, color, label, size = "md" }: { avatar: string; color: string; label: string; size?: "sm" | "md" }) {
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cx(
        "flex shrink-0 items-center justify-center rounded-full border-2 bg-raised font-semibold text-ink",
        size === "sm" ? "size-7 text-sm" : "size-10 text-lg",
      )}
      style={{ borderColor: color }}
    >
      {avatar}
    </span>
  );
}

function endReasonKey(reason: string): MessageKey {
  const known = ["budget_limit", "token_limit", "monthly_budget", "max_rounds", "concluded", "stopped_by_user", "error"];
  return (known.includes(reason) ? `meeting.end.${reason}` : "meeting.end.other") as MessageKey;
}

export function EndReason({ reason }: { reason: string | null }) {
  const { t } = useI18n();
  if (!reason) return null;
  return <>{t(endReasonKey(reason))}</>;
}

/** The live transcript: every line with its speaker's avatar, name and role; a person's comments stand out. */
export function Transcript({ meeting, messages }: { meeting: Meeting; messages: MeetingMessage[] }) {
  const { t, time } = useI18n();
  const endRef = useRef<HTMLDivElement>(null);
  const active = meeting.status === "queued" || meeting.status === "running";
  const next = active && !meeting.stop_requested ? nextSpeaker(messages, meeting.attendees) : null;

  useEffect(() => {
    // Follow the conversation while it runs, unless the reader scrolled away to read something earlier.
    const el = endRef.current;
    if (!el || !active || typeof el.scrollIntoView !== "function") return;
    const rect = el.getBoundingClientRect();
    if (rect.top < window.innerHeight + 400) el.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, active]);

  return (
    <div aria-live="polite" aria-relevant="additions" className="space-y-4">
      {messages.length === 0 && !active && <p className="text-sm text-dim">{t("meeting.transcript.empty")}</p>}
      {messages.map((m) => {
        if (m.kind === "system") {
          return (
            <p key={m.seq} className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-center text-xs text-warn">
              {t("meeting.limitReached")}: {t(endReasonKey(m.content))}
            </p>
          );
        }
        const v = speakerVisual(m, meeting.attendees);
        const isUser = m.kind === "user";
        const name = m.kind === "facilitator" ? t("meeting.facilitator") : m.speaker;
        const role = m.kind === "facilitator" ? t("meeting.facilitatorRole") : isUser ? t("meeting.you") : v.role;
        return (
          <article key={m.seq} className={cx("flex gap-3", isUser && "flex-row-reverse text-right")} data-kind={m.kind}>
            <Avatar avatar={v.avatar} color={v.color} label={name} />
            <div className={cx("min-w-0 max-w-[48rem] flex-1", isUser && "flex flex-col items-end")}>
              <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
                <span className="font-semibold" style={{ color: v.color }}>
                  {name}
                </span>
                {role && <span className="text-xs text-dim">{role}</span>}
                <span className="text-xs text-dim">· {time(m.created_at)}</span>
                {m.round > 0 && m.kind !== "user" && (
                  <span className="text-xs text-dim">· {t("meeting.roundN", { n: m.round })}</span>
                )}
              </p>
              <div
                className={cx(
                  "mt-1 whitespace-pre-wrap break-words rounded-2xl px-4 py-2.5 text-sm leading-relaxed text-ink",
                  isUser ? "rounded-tr-sm bg-brand/25" : m.kind === "facilitator" ? "rounded-tl-sm border border-brand/30 bg-brand/10" : "rounded-tl-sm bg-raised",
                )}
                lang={meeting.language}
              >
                {m.content}
              </div>
            </div>
          </article>
        );
      })}
      {next && (
        <div className="flex items-center gap-3 text-sm text-dim" role="status">
          {next.kind === "facilitator" ? (
            <Avatar avatar={FACILITATOR_VISUAL.avatar} color={FACILITATOR_VISUAL.color} label={t("meeting.facilitator")} size="sm" />
          ) : (
            <Avatar {...attendeeVisual(next.attendee)} label={next.attendee.name} size="sm" />
          )}
          <Spinner className="size-3" />
          {meeting.status === "queued" && messages.length === 0
            ? t("meeting.waitingToStart")
            : t("meeting.thinking", { name: next.kind === "facilitator" ? t("meeting.facilitator") : next.attendee.name })}
        </div>
      )}
      {active && meeting.stop_requested && (
        <p className="flex items-center gap-2 text-sm text-warn" role="status">
          <Spinner className="size-3" /> {t("meeting.stopping")}
        </p>
      )}
      <div ref={endRef} />
    </div>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      <ul className="mt-1.5 list-disc space-y-1 pl-5 text-sm text-ink">
        {items.map((x, i) => (
          <li key={i}>{x}</li>
        ))}
      </ul>
    </div>
  );
}

/** Minutes: summary, key points, decisions, action items with owners (each can become a job once confirmed). */
export function MinutesPanel({ meeting, onChanged }: { meeting: Meeting; onChanged: () => void }) {
  const { t } = useI18n();
  const minutes = meeting.minutes;
  if (!minutes) return <p className="text-sm text-dim">{t("meeting.minutes.none")}</p>;
  return (
    <div className="space-y-5" lang={meeting.language}>
      {minutes.generated_by !== "ai" && (
        <p className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-warn">
          {t(minutes.generated_by === "demo" ? "meeting.minutes.demo" : "meeting.minutes.fallback")}
        </p>
      )}
      {minutes.summary && <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">{minutes.summary}</p>}
      <List title={t("meeting.minutes.keyPoints")} items={minutes.key_points} />
      <List title={t("meeting.minutes.decisions")} items={minutes.decisions} />
      <div>
        <h3 className="text-sm font-semibold text-ink">{t("meeting.minutes.actionItems")}</h3>
        {minutes.action_items.length === 0 ? (
          <p className="mt-1 text-sm text-dim">{t("meeting.minutes.noActions")}</p>
        ) : (
          <ul className="mt-2 space-y-2">
            {minutes.action_items.map((item) => (
              <ActionItemRow key={item.id} meeting={meeting} item={item} onChanged={onChanged} />
            ))}
          </ul>
        )}
      </div>
      <List title={t("meeting.minutes.openQuestions")} items={minutes.open_questions} />
    </div>
  );
}

const WORK_TYPES: WorkType[] = ["content", "image", "document", "video"];

export function ActionItemRow({ meeting, item, onChanged }: { meeting: Meeting; item: ActionItem; onChanged: () => void }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [command, setCommand] = useState(item.job_command || item.title);
  const [work, setWork] = useState<WorkType>(item.work_type === "none" ? "content" : item.work_type);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const owner: Attendee | undefined = meeting.attendees.find((a) => a.id === item.owner_agent_id);
  const v = owner ? attendeeVisual(owner) : PERSON_VISUAL;

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      await api(`/v1/ai-team/meetings/${meeting.id}/action-items/${item.id}/job`, {
        method: "POST",
        body: { confirm: true, command: command.trim(), agents: agentsForWork(work), language: meeting.language },
      });
      setOpen(false);
      onChanged();
    } catch (e) {
      setError(toApiError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="rounded-xl border border-line bg-raised/60 p-3">
      <div className="flex flex-wrap items-start gap-3">
        <Avatar avatar={v.avatar} color={v.color} label={item.owner} size="sm" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-ink">{item.title}</p>
          <p className="mt-0.5 text-xs text-dim">
            {t("meeting.minutes.owner")}: {item.owner}
            {item.due && ` · ${t("meeting.minutes.due")}: ${item.due}`}
            {item.work_type !== "none" && ` · ${t(`meeting.work.${item.work_type}` as MessageKey)}`}
          </p>
        </div>
        {item.job_id ? (
          <Link href={`/jobs/${item.job_id}`} className="text-xs font-semibold text-cyan hover:underline">
            {t("meeting.minutes.openJob")}
          </Link>
        ) : (
          !open && (
            <Button size="sm" onClick={() => setOpen(true)}>
              {t("meeting.minutes.makeJob")}
            </Button>
          )
        )}
      </div>
      {open && !item.job_id && (
        <div className="mt-3 space-y-3 border-t border-line pt-3" role="group" aria-label={t("meeting.minutes.confirmTitle")}>
          <p className="text-xs text-dim">{t("meeting.minutes.confirmHint")}</p>
          <label className="block text-xs font-medium text-ink">
            {t("meeting.minutes.workOrder")}
            <textarea
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              rows={3}
              maxLength={4000}
              className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink"
            />
          </label>
          <label className="block text-xs font-medium text-ink">
            {t("meeting.minutes.workType")}
            <select
              value={work}
              onChange={(e) => setWork(e.target.value as WorkType)}
              className="mt-1 block rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink"
            >
              {WORK_TYPES.map((w) => (
                <option key={w} value={w}>
                  {t(`meeting.work.${w}` as MessageKey)}
                </option>
              ))}
            </select>
          </label>
          {error && <ErrorState error={error} compact />}
          <div className="flex gap-2">
            <Button variant="primary" size="sm" loading={busy} disabled={command.trim().length < 5} onClick={create}>
              {t("meeting.minutes.confirmCreate")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
              {t("common.cancel")}
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}

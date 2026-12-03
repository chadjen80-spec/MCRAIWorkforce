"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Avatar, EndReason, MeetingStatusBadge, MinutesPanel, Transcript } from "@/components/meetings/MeetingParts";
import { Button, Card, DemoBadge, ErrorState, LoadingBlock, ProgressBar, RefreshError, SectionTitle } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import { ApiError, api, toApiError } from "@/lib/api";
import { attendeeVisual, isActive, lastSeq, mergeMessages, type Meeting, type MeetingMessage } from "@/lib/meetings";

export const LIVE_POLL_MS = 1500;

/** Follows a meeting: polls only messages newer than the last one shown, until the meeting has ended. */
export function useMeetingLive(id: string, pollMs = LIVE_POLL_MS) {
  const [meeting, setMeeting] = useState<Meeting | null>(null);
  const [messages, setMessages] = useState<MeetingMessage[]>([]);
  const [error, setError] = useState<ApiError | null>(null);
  const [nonce, setNonce] = useState(0);
  const seqRef = useRef(0);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    const tick = async () => {
      try {
        const m = await api<Meeting>(`/v1/ai-team/meetings/${id}`, {
          signal: controller.signal,
          query: seqRef.current ? { after_seq: seqRef.current } : undefined,
        });
        if (stopped) return;
        setMeeting(m);
        setError(null);
        setMessages((prev) => {
          const merged = mergeMessages(prev, m.messages);
          seqRef.current = lastSeq(merged);
          return merged;
        });
        if (isActive(m.status)) timer = setTimeout(tick, pollMs);
      } catch (e) {
        if (stopped || (e instanceof DOMException && e.name === "AbortError")) return;
        setError(toApiError(e));
        timer = setTimeout(tick, pollMs * 3);
      }
    };
    void tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
      controller.abort();
    };
  }, [id, pollMs, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { meeting, messages, error, reload, setMeeting };
}

function CommentBox({ meeting, onSent }: { meeting: Meeting; onSent: () => void }) {
  const { t } = useI18n();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      await api(`/v1/ai-team/meetings/${meeting.id}/comments`, { method: "POST", body: { text: text.trim() } });
      setText("");
      onSent();
    } catch (e) {
      setError(toApiError(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className="mt-4 border-t border-line pt-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (text.trim()) void send();
      }}
    >
      <label htmlFor="meeting-comment" className="block text-xs font-medium text-ink">
        {t("meeting.comment.label")}
      </label>
      <div className="mt-1 flex gap-2">
        <input
          id="meeting-comment"
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={1500}
          placeholder={t("meeting.comment.placeholder")}
          className="min-w-0 flex-1 rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink placeholder:text-dim/70"
        />
        <Button type="submit" variant="primary" loading={busy} disabled={!text.trim()}>
          {t("meeting.comment.send")}
        </Button>
      </div>
      <p className="mt-1 text-xs text-dim">{t("meeting.comment.hint")}</p>
      {error && <div className="mt-2"><ErrorState error={error} compact /></div>}
    </form>
  );
}

export function MeetingRoom({ id, pollMs }: { id: string; pollMs?: number }) {
  const { t, money, number } = useI18n();
  const live = useMeetingLive(id, pollMs);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState<ApiError | null>(null);
  const { meeting, messages, error, reload, setMeeting } = live;

  if (!meeting) return error ? <ErrorState error={error} onRetry={reload} /> : <LoadingBlock />;
  const active = isActive(meeting.status);

  const stop = async () => {
    setStopping(true);
    setStopError(null);
    try {
      const m = await api<Meeting>(`/v1/ai-team/meetings/${meeting.id}/stop`, { method: "POST" });
      setMeeting({ ...m, messages: [] });
      reload();
    } catch (e) {
      setStopError(toApiError(e));
    } finally {
      setStopping(false);
    }
  };

  return (
    <>
      <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <Link href="/team" className="text-xs text-dim hover:text-ink">
            ← {t("team.title")}
          </Link>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-ink" lang={meeting.language}>
            {meeting.topic}
          </h1>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-dim">
            <MeetingStatusBadge status={meeting.status} />
            {meeting.is_demo && <DemoBadge />}
            <span>{meeting.team_name}</span>
            {meeting.end_reason && !active && (
              <span>
                · <EndReason reason={meeting.end_reason} />
              </span>
            )}
          </p>
        </div>
        {active && (
          <Button variant="danger" loading={stopping} disabled={meeting.stop_requested} onClick={stop}>
            {meeting.stop_requested ? t("meeting.stopping") : t("meeting.stop")}
          </Button>
        )}
      </div>
      {stopError && <div className="mb-4"><ErrorState error={stopError} compact /></div>}
      {error && <RefreshError error={error} onRetry={reload} />}
      {meeting.status === "failed" && meeting.error_message && (
        <div role="alert" className="mb-4 rounded-xl border border-bad/40 bg-bad/10 px-4 py-3 text-sm text-ink">
          {meeting.error_message} <code className="ml-1 text-xs text-dim">{meeting.error_code}</code>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="space-y-6">
          <Card>
            <SectionTitle>{t("meeting.transcript")}</SectionTitle>
            {meeting.agenda && (
              <p className="mb-4 whitespace-pre-wrap rounded-lg border border-line bg-raised/40 px-3 py-2 text-sm text-dim" lang={meeting.language}>
                <span className="font-semibold text-ink">{t("meeting.start.agenda")}: </span>
                {meeting.agenda}
              </p>
            )}
            <Transcript meeting={meeting} messages={messages} />
            {active && !meeting.stop_requested && <CommentBox meeting={meeting} onSent={reload} />}
          </Card>
          {!active && (
            <Card>
              <SectionTitle>{t("meeting.minutes")}</SectionTitle>
              <MinutesPanel meeting={meeting} onChanged={reload} />
            </Card>
          )}
        </div>
        <aside className="space-y-4">
          <Card>
            <SectionTitle>{t("meeting.limits")}</SectionTitle>
            <dl className="space-y-3 text-sm">
              <div>
                <dt className="flex justify-between text-xs text-dim">
                  <span>{t("meeting.start.rounds")}</span>
                  <span>
                    {number(meeting.rounds_done)} / {number(meeting.max_rounds)}
                  </span>
                </dt>
                <dd className="mt-1">
                  <ProgressBar value={(meeting.rounds_done / meeting.max_rounds) * 100} label={t("meeting.start.rounds")} />
                </dd>
              </div>
              <div>
                <dt className="flex justify-between text-xs text-dim">
                  <span>{t("meeting.tokens")}</span>
                  <span>
                    {number(meeting.tokens_used)} / {number(meeting.max_tokens)}
                  </span>
                </dt>
                <dd className="mt-1">
                  <ProgressBar value={(meeting.tokens_used / meeting.max_tokens) * 100} label={t("meeting.tokens")} />
                </dd>
              </div>
              <div>
                <dt className="flex justify-between text-xs text-dim">
                  <span>{t("meeting.cost")}</span>
                  <span>
                    {money(meeting.cost_usd)} / {money(meeting.budget_usd)}
                  </span>
                </dt>
                <dd className="mt-1">
                  <ProgressBar value={(meeting.cost_usd / meeting.budget_usd) * 100} label={t("meeting.cost")} />
                </dd>
              </div>
            </dl>
          </Card>
          <Card>
            <SectionTitle>{t("meeting.start.attendees")}</SectionTitle>
            <ul className="space-y-2">
              {meeting.attendees.map((a) => {
                const v = attendeeVisual(a);
                return (
                  <li key={a.id} className="flex items-center gap-2 text-sm">
                    <Avatar avatar={v.avatar} color={v.color} label={a.name} size="sm" />
                    <span className="font-medium" style={{ color: v.color }}>
                      {a.name}
                    </span>
                    <span className="truncate text-xs text-dim">{a.role}</span>
                  </li>
                );
              })}
            </ul>
          </Card>
        </aside>
      </div>
    </>
  );
}

export function MeetingRoomFromRoute() {
  const params = useParams<{ id: string }>();
  return <MeetingRoom id={params.id} />;
}

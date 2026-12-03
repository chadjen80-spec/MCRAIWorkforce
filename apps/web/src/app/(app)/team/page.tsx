"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Avatar, MeetingStatusBadge } from "@/components/meetings/MeetingParts";
import {
  Button,
  Card,
  EmptyState,
  ErrorState,
  LoadingBlock,
  PageHeader,
  RefreshError,
  SectionTitle,
  cx,
} from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { ApiError, api, toApiError } from "@/lib/api";
import {
  attendeeVisual,
  validateMeeting,
  type AgentInput,
  type MeetingLanguage,
  type MeetingList,
  type Meeting,
  type StartMeetingRequest,
  type Team,
  type TeamAgent,
  type TeamConfig,
} from "@/lib/meetings";
import { useApi } from "@/lib/useApi";

const inputClass = "mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink placeholder:text-dim/70";
const labelClass = "block text-xs font-medium text-ink";
const EMPTY_AGENT: AgentInput = { name: "", role: "", persona: "", model: "", avatar: "" };

function ModelSelect({ value, onChange, config, id }: { value: string; onChange: (v: string) => void; config: TeamConfig; id?: string }) {
  const { t } = useI18n();
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)} className={inputClass}>
      <option value="">{t("team.model.default", { model: config.default_model })}</option>
      {config.models.map((m) => (
        <option key={m} value={m}>
          {m}
        </option>
      ))}
    </select>
  );
}

function AgentFields({ value, onChange, config, index }: { value: AgentInput; onChange: (v: AgentInput) => void; config: TeamConfig; index: number }) {
  const { t } = useI18n();
  const set = (k: keyof AgentInput) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  return (
    <div className="grid gap-3 sm:grid-cols-[5rem_1fr_1fr]">
      <label className={labelClass}>
        {t("team.agent.avatar")}
        <input value={value.avatar} onChange={set("avatar")} maxLength={16} placeholder="🙂" className={cx(inputClass, "text-center")} />
      </label>
      <label className={labelClass}>
        {t("team.agent.name")}
        <input value={value.name} onChange={set("name")} maxLength={80} required aria-label={`${t("team.agent.name")} ${index + 1}`} className={inputClass} />
      </label>
      <label className={labelClass}>
        {t("team.agent.role")}
        <input
          value={value.role}
          onChange={set("role")}
          maxLength={120}
          placeholder={t("team.agent.rolePlaceholder")}
          aria-label={`${t("team.agent.role")} ${index + 1}`}
          className={inputClass}
        />
      </label>
      <label className={cx(labelClass, "sm:col-span-2")}>
        {t("team.agent.persona")}
        <textarea value={value.persona} onChange={set("persona")} rows={2} maxLength={3000} placeholder={t("team.agent.personaPlaceholder")} className={inputClass} />
      </label>
      <label className={labelClass}>
        {t("team.agent.model")}
        <ModelSelect value={value.model} onChange={(model) => onChange({ ...value, model })} config={config} />
      </label>
    </div>
  );
}

function NewTeamForm({ config, onCreated, onCancel }: { config: TeamConfig; onCreated: () => void; onCancel: () => void }) {
  const { t } = useI18n();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [agents, setAgents] = useState<AgentInput[]>([{ ...EMPTY_AGENT }, { ...EMPTY_AGENT }, { ...EMPTY_AGENT }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const filled = agents.filter((a) => a.name.trim() && a.role.trim());

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api("/v1/ai-team/teams", { method: "POST", body: { name: name.trim(), description: description.trim(), agents: filled } });
      onCreated();
    } catch (e) {
      setError(toApiError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <SectionTitle>{t("team.new.title")}</SectionTitle>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className={labelClass}>
          {t("team.new.name")}
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} className={inputClass} />
        </label>
        <label className={labelClass}>
          {t("team.new.description")}
          <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} className={inputClass} />
        </label>
      </div>
      <div className="mt-4 space-y-4">
        {agents.map((a, i) => (
          <div key={i} className="rounded-xl border border-line p-3">
            <div className="mb-2 flex items-center justify-between">
              <p className="text-xs font-semibold text-dim">{t("team.new.member", { n: i + 1 })}</p>
              {agents.length > 1 && (
                <Button size="sm" variant="ghost" onClick={() => setAgents(agents.filter((_, j) => j !== i))}>
                  {t("team.agent.remove")}
                </Button>
              )}
            </div>
            <AgentFields value={a} index={i} config={config} onChange={(v) => setAgents(agents.map((x, j) => (j === i ? v : x)))} />
          </div>
        ))}
      </div>
      {error && <div className="mt-3"><ErrorState error={error} compact /></div>}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" disabled={agents.length >= 12} onClick={() => setAgents([...agents, { ...EMPTY_AGENT }])}>
          {t("team.new.addMember")}
        </Button>
        <span className="flex-1" />
        <Button variant="ghost" onClick={onCancel}>
          {t("common.cancel")}
        </Button>
        <Button variant="primary" loading={busy} disabled={!name.trim() || filled.length < 2} onClick={submit}>
          {t("team.new.create")}
        </Button>
      </div>
      {filled.length < 2 && <p className="mt-2 text-xs text-dim">{t("team.new.needTwo")}</p>}
    </Card>
  );
}

function MemberRow({ agent, config, onChanged }: { agent: TeamAgent; config: TeamConfig; onChanged: () => void }) {
  const { t } = useI18n();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<AgentInput>(agent);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const v = attendeeVisual(agent);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setEditing(false);
      onChanged();
    } catch (e) {
      setError(toApiError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="rounded-xl border border-line bg-raised/40 p-3">
      <div className="flex items-start gap-3">
        <Avatar avatar={v.avatar} color={v.color} label={agent.name} />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold" style={{ color: v.color }}>
            {agent.name} <span className="font-normal text-dim">· {agent.role}</span>
          </p>
          {agent.persona && <p className="mt-0.5 line-clamp-2 text-xs text-dim">{agent.persona}</p>}
          <p className="mt-1 text-[11px] text-dim">{agent.model || t("team.model.default", { model: config.default_model })}</p>
        </div>
        {!editing && (
          <Button size="sm" variant="ghost" onClick={() => { setDraft(agent); setEditing(true); }}>
            {t("team.agent.edit")}
          </Button>
        )}
      </div>
      {editing && (
        <div className="mt-3 border-t border-line pt-3">
          <AgentFields value={draft} index={0} config={config} onChange={setDraft} />
          {error && <div className="mt-2"><ErrorState error={error} compact /></div>}
          <div className="mt-3 flex flex-wrap gap-2">
            <Button
              variant="danger"
              size="sm"
              disabled={busy}
              onClick={() => run(() => api(`/v1/ai-team/agents/${agent.id}`, { method: "DELETE" }))}
            >
              {t("team.agent.remove")}
            </Button>
            <span className="flex-1" />
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              size="sm"
              variant="primary"
              loading={busy}
              disabled={!draft.name.trim() || !draft.role.trim()}
              onClick={() =>
                run(() =>
                  api(`/v1/ai-team/agents/${agent.id}`, {
                    method: "PATCH",
                    body: { name: draft.name, role: draft.role, persona: draft.persona, model: draft.model, avatar: draft.avatar },
                  }),
                )
              }
            >
              {t("common.save")}
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}

function AddMember({ team, config, onChanged }: { team: Team; config: TeamConfig; onChanged: () => void }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<AgentInput>({ ...EMPTY_AGENT });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  if (!open)
    return (
      <Button size="sm" onClick={() => setOpen(true)} disabled={team.agents.length >= 12}>
        {t("team.new.addMember")}
      </Button>
    );
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await api(`/v1/ai-team/teams/${team.id}/agents`, { method: "POST", body: draft });
      setDraft({ ...EMPTY_AGENT });
      setOpen(false);
      onChanged();
    } catch (e) {
      setError(toApiError(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="rounded-xl border border-dashed border-line p-3">
      <AgentFields value={draft} index={team.agents.length} config={config} onChange={setDraft} />
      {error && <div className="mt-2"><ErrorState error={error} compact /></div>}
      <div className="mt-3 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          {t("common.cancel")}
        </Button>
        <Button size="sm" variant="primary" loading={busy} disabled={!draft.name.trim() || !draft.role.trim()} onClick={save}>
          {t("team.agent.add")}
        </Button>
      </div>
    </div>
  );
}

function StartMeeting({ teams, config }: { teams: Team[]; config: TeamConfig }) {
  const { t, locale } = useI18n();
  const router = useRouter();
  const [teamId, setTeamId] = useState(teams[0]?.id ?? "");
  const team = teams.find((x) => x.id === teamId) ?? teams[0];
  const [topic, setTopic] = useState("");
  const [agenda, setAgenda] = useState("");
  // Everyone in the chosen team attends unless left out.
  const [left, setLeft] = useState<string[]>([]);
  const [language, setLanguage] = useState<MeetingLanguage>(locale);
  const [rounds, setRounds] = useState(config.defaults.max_rounds);
  const [budget, setBudget] = useState(String(config.defaults.budget_usd));
  const [tokens, setTokens] = useState(config.defaults.max_tokens);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  if (!team) return null;
  const picked = team.agents.filter((a) => !left.includes(a.id)).map((a) => a.id);
  const req: StartMeetingRequest = {
    team_id: team.id,
    topic: topic.trim(),
    agenda: agenda.trim(),
    attendee_ids: picked,
    language,
    max_rounds: rounds,
    max_tokens: tokens,
    budget_usd: Number(budget),
  };
  const invalid = validateMeeting(req, config.limits);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const m = await api<Meeting>("/v1/ai-team/meetings", { method: "POST", body: req });
      router.push(`/team/meetings/${m.id}`);
    } catch (e) {
      setError(toApiError(e));
      setBusy(false);
    }
  };

  return (
    <Card>
      <SectionTitle>{t("meeting.start.title")}</SectionTitle>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className={labelClass}>
          {t("meeting.start.team")}
          <select value={team.id} onChange={(e) => setTeamId(e.target.value)} className={inputClass}>
            {teams.map((x) => (
              <option key={x.id} value={x.id}>
                {x.name}
              </option>
            ))}
          </select>
        </label>
        <label className={labelClass}>
          {t("meeting.start.language")}
          <select value={language} onChange={(e) => setLanguage(e.target.value as MeetingLanguage)} className={inputClass}>
            <option value="th">{t("lang.th")}</option>
            <option value="en">{t("lang.en")}</option>
          </select>
        </label>
        <label className={cx(labelClass, "sm:col-span-2")}>
          {t("meeting.start.topic")}
          <input value={topic} onChange={(e) => setTopic(e.target.value)} maxLength={300} placeholder={t("meeting.start.topicPlaceholder")} className={inputClass} />
        </label>
        <label className={cx(labelClass, "sm:col-span-2")}>
          {t("meeting.start.agenda")}
          <textarea value={agenda} onChange={(e) => setAgenda(e.target.value)} rows={3} maxLength={4000} placeholder={t("meeting.start.agendaPlaceholder")} className={inputClass} />
        </label>
      </div>
      <fieldset className="mt-4">
        <legend className="text-xs font-medium text-ink">{t("meeting.start.attendees")}</legend>
        <div className="mt-2 flex flex-wrap gap-2">
          {team.agents.map((a) => {
            const on = picked.includes(a.id);
            const v = attendeeVisual(a);
            return (
              <label
                key={a.id}
                className={cx(
                  "flex cursor-pointer items-center gap-2 rounded-full border px-2 py-1 text-sm transition",
                  on ? "border-brand bg-brand/15 text-ink" : "border-line text-dim",
                )}
              >
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={on}
                  onChange={() => setLeft(on ? [...left, a.id] : left.filter((x) => x !== a.id))}
                />
                <Avatar avatar={v.avatar} color={v.color} label={a.name} size="sm" />
                <span>{a.name}</span>
                <span className="text-xs text-dim">{a.role}</span>
              </label>
            );
          })}
        </div>
        <p className="mt-1 text-xs text-dim">{t("meeting.start.facilitatorNote")}</p>
      </fieldset>
      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <label className={labelClass}>
          {t("meeting.start.rounds")}
          <input type="number" min={1} max={config.limits.max_rounds} value={rounds} onChange={(e) => setRounds(Number(e.target.value))} className={inputClass} />
        </label>
        <label className={labelClass}>
          {t("meeting.start.budget")}
          <input type="number" min={0.01} step={0.05} max={config.limits.max_budget_usd} value={budget} onChange={(e) => setBudget(e.target.value)} className={inputClass} />
        </label>
        <label className={labelClass}>
          {t("meeting.start.tokens")}
          <input type="number" min={2000} step={1000} max={config.limits.max_tokens} value={tokens} onChange={(e) => setTokens(Number(e.target.value))} className={inputClass} />
        </label>
      </div>
      {error && <div className="mt-3"><ErrorState error={error} compact /></div>}
      <div className="mt-4 flex flex-wrap items-center justify-end gap-3">
        {invalid && <p className="text-xs text-warn">{t(`meeting.start.invalid.${invalid}` as MessageKey, { max: config.limits.max_rounds })}</p>}
        <Button variant="primary" loading={busy} disabled={invalid !== null} onClick={submit}>
          {t("meeting.start.submit")}
        </Button>
      </div>
    </Card>
  );
}

export default function TeamPage() {
  const { t, money, dateTime, locale } = useI18n();
  const config = useApi<TeamConfig>("ai-team-config", (signal) => api<TeamConfig>("/v1/ai-team/config", { signal }));
  const teams = useApi<Team[]>("ai-teams", (signal) => api<Team[]>("/v1/ai-team/teams", { signal }));
  const meetings = useApi<MeetingList>("ai-meetings", (signal) => api<MeetingList>("/v1/ai-team/meetings", { signal, query: { limit: 20 } }), {
    interval: 5000,
  });
  const [creating, setCreating] = useState(false);
  const [starterBusy, setStarterBusy] = useState(false);
  const [actionError, setActionError] = useState<ApiError | null>(null);

  if (config.error?.code === "FEATURE_DISABLED") {
    return (
      <>
        <PageHeader title={t("team.title")} />
        <EmptyState title={t("team.disabled")} />
      </>
    );
  }
  if (config.error && !config.data) return <ErrorState error={config.error} onRetry={config.reload} />;
  if (!config.data || teams.loading) return <LoadingBlock />;
  const cfg = config.data;

  const starter = async () => {
    setStarterBusy(true);
    setActionError(null);
    try {
      await api("/v1/ai-team/teams/starter", { method: "POST", body: { language: locale } });
      teams.reload();
    } catch (e) {
      setActionError(toApiError(e));
    } finally {
      setStarterBusy(false);
    }
  };

  const list = teams.data ?? [];
  return (
    <>
      <PageHeader
        title={t("team.title")}
        subtitle={t("team.subtitle")}
        actions={
          <>
            <Button loading={starterBusy} onClick={starter}>
              {t("team.starter")}
            </Button>
            <Button variant="primary" onClick={() => setCreating(true)} disabled={creating}>
              {t("team.new.title")}
            </Button>
          </>
        }
      />
      {!cfg.provider_configured && (
        <p className="mb-4 rounded-xl border border-warn/40 bg-warn/10 px-4 py-3 text-sm text-warn">
          {t(cfg.demo_mode ? "team.noProvider.demo" : "team.noProvider")}
        </p>
      )}
      {actionError && <div className="mb-4"><ErrorState error={actionError} compact /></div>}
      {teams.error && teams.data && <RefreshError error={teams.error} onRetry={teams.reload} />}
      {teams.error && !teams.data && <ErrorState error={teams.error} onRetry={teams.reload} />}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="space-y-6">
          {creating && (
            <NewTeamForm
              config={cfg}
              onCancel={() => setCreating(false)}
              onCreated={() => {
                setCreating(false);
                teams.reload();
              }}
            />
          )}
          {list.length === 0 && !creating && (
            <EmptyState
              title={t("team.empty")}
              hint={t("team.emptyHint")}
              action={
                <Button variant="primary" loading={starterBusy} onClick={starter}>
                  {t("team.starter")}
                </Button>
              }
            />
          )}
          {list.map((team) => (
            <Card key={team.id}>
              <SectionTitle aside={<span className="text-xs text-dim">{t("team.meetingsCount", { n: team.meetings })}</span>}>
                {team.name}
              </SectionTitle>
              {team.description && <p className="-mt-2 mb-3 text-sm text-dim">{team.description}</p>}
              <ul className="space-y-2">
                {team.agents.map((a) => (
                  <MemberRow key={a.id} agent={a} config={cfg} onChanged={teams.reload} />
                ))}
              </ul>
              <div className="mt-3">
                <AddMember team={team} config={cfg} onChanged={teams.reload} />
              </div>
            </Card>
          ))}
        </div>

        <div className="space-y-6">
          {list.some((x) => x.agents.length >= 2) && <StartMeeting teams={list.filter((x) => x.agents.length >= 2)} config={cfg} />}
          <Card>
            <SectionTitle>{t("meeting.recent")}</SectionTitle>
            {meetings.error && !meetings.data && <ErrorState error={meetings.error} onRetry={meetings.reload} compact />}
            {meetings.data && meetings.data.items.length === 0 && <p className="text-sm text-dim">{t("meeting.none")}</p>}
            <ul className="divide-y divide-line">
              {meetings.data?.items.map((m) => (
                <li key={m.id}>
                  <Link href={`/team/meetings/${m.id}`} className="flex items-center gap-3 py-3 hover:bg-raised/40">
                    <div className="flex -space-x-2">
                      {m.attendees.slice(0, 4).map((a) => {
                        const v = attendeeVisual(a);
                        return <Avatar key={a.id} avatar={v.avatar} color={v.color} label={a.name} size="sm" />;
                      })}
                    </div>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium text-ink">{m.topic}</p>
                      <p className="text-xs text-dim">
                        {m.team_name} · {dateTime(m.created_at)} · {money(m.cost_usd)}
                      </p>
                    </div>
                    <MeetingStatusBadge status={m.status} />
                  </Link>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}

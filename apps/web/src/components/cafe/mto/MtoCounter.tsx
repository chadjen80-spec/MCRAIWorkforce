"use client";

// Counter (staff): today's orders and payment, switch dishes and options on/off, today's sales, the shop's PromptPay QR.
// No payment provider is connected: "Paid" records what staff saw themselves (cash in hand, or the transfer in the
// shop's own banking app). Nothing here charges anyone or checks a bank.

import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, ErrorState, LoadingBlock, SectionTitle, Switch, buttonClass } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { toApiError } from "@/lib/api";
import { formatBaht } from "@/lib/cafe";
import { mtoApi, shownOptions, type MtoOrder } from "@/lib/mto";
import { useApi } from "@/lib/useApi";
import { STATUS_KEY } from "./MtoKitchen";

const METHOD_KEY: Record<string, MessageKey> = { cash: "mto.method.cash", promptpay: "mto.method.promptpay", counter: "mto.method.counter" };
const MAX_QR_BYTES = 400 * 1024;

function OrdersToday({ qr, qrName }: { qr: string; qrName: string }) {
  const { t } = useI18n();
  const orders = useApi("mto-today", (s) => mtoApi.orders("today", s), { interval: 8000 });
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showQr, setShowQr] = useState<string | null>(null);
  const act = async (id: string, fn: () => Promise<MtoOrder>) => {
    setBusy(id);
    setError(null);
    try {
      await fn();
      orders.reload();
    } catch (e) {
      setError(toApiError(e).message);
    } finally {
      setBusy(null);
    }
  };
  if (orders.error && !orders.data) return <ErrorState error={orders.error} onRetry={orders.reload} />;
  if (!orders.data) return <LoadingBlock />;
  return (
    <Card>
      <SectionTitle>{t("mto.counter.orders")}</SectionTitle>
      {error && (
        <p role="alert" className="mb-2 text-sm text-bad">
          {error}
        </p>
      )}
      {orders.data.items.length === 0 ? (
        <p className="text-sm text-dim">{t("mto.counter.noOrders")}</p>
      ) : (
        <ul className="divide-y divide-line">
          {orders.data.items.map((o) => (
            <li key={o.id} className="py-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-lg font-bold text-ink">#{o.number}</span>
                <span className="text-ink">{t("mto.table", { label: o.seat_label ?? "?" })}</span>
                <span className="text-sm text-dim">{new Date(o.created_at).toLocaleTimeString()}</span>
                <Badge tone={o.status === "cancelled" ? "danger" : o.status === "delivered" ? "success" : "info"}>{t(STATUS_KEY[o.status])}</Badge>
                <Badge tone={o.payment_status === "paid" ? "success" : "warn"}>
                  {o.payment_status === "paid" ? `${t("mto.counter.paid")} · ${t(METHOD_KEY[o.payment_method] ?? "mto.method.counter")}` : t("mto.counter.unpaid")}
                </Badge>
                <span className="ml-auto text-lg font-semibold tabular-nums text-ink">{t("mto.baht", { amount: formatBaht(o.total) })}</span>
              </div>
              {o.allergy && <p className="mt-1 rounded border-l-4 border-bad bg-bad/10 px-2 text-sm font-semibold text-bad">{t("mto.allergyBanner", { allergy: o.allergy })}</p>}
              <p className="mt-1 text-sm text-dim">
                {o.lines.map((l) => `${l.quantity}× ${[l.name, ...shownOptions(l.options).map((x) => x.name)].join(" ")}`).join(", ")}
              </p>
              {o.payment_status !== "paid" && o.status !== "cancelled" && (
                <div className="mt-2 flex flex-wrap gap-2">
                  <Button size="sm" variant="primary" disabled={busy === o.id} onClick={() => void act(o.id, () => mtoApi.markPaid(o.id, "cash"))}>
                    {t("mto.counter.cash")}
                  </Button>
                  <Button size="sm" disabled={busy === o.id} onClick={() => void act(o.id, () => mtoApi.markPaid(o.id, "promptpay"))}>
                    {t("mto.counter.promptpay")}
                  </Button>
                  {qr && (
                    <Button size="sm" variant="ghost" onClick={() => setShowQr(showQr === o.id ? null : o.id)}>
                      {showQr === o.id ? t("mto.counter.hideQr") : t("mto.counter.showQr")}
                    </Button>
                  )}
                  {o.status === "placed" && (
                    <Button size="sm" variant="danger" disabled={busy === o.id} onClick={() => void act(o.id, () => mtoApi.setStatus(o.id, "cancelled"))}>
                      {t("mto.counter.cancel")}
                    </Button>
                  )}
                </div>
              )}
              {showQr === o.id && qr && (
                <figure className="mt-2 inline-block rounded-xl bg-white p-3">
                  {/* eslint-disable-next-line @next/next/no-img-element -- the shop's own uploaded data: URL */}
                  <img src={qr} alt={t("mto.qr.alt", { name: qrName })} className="size-48 object-contain" />
                  <figcaption className="text-center text-sm text-black">{t("mto.qr.scan", { amount: formatBaht(o.total) })}</figcaption>
                </figure>
              )}
            </li>
          ))}
        </ul>
      )}
      <p className="mt-3 text-xs text-dim">{t("mto.settings.hint")}</p>
    </Card>
  );
}

function Summary() {
  const { t } = useI18n();
  const summary = useApi("mto-summary", (s) => mtoApi.summary(undefined, s), { interval: 15000 });
  if (summary.error && !summary.data) return <ErrorState error={summary.error} onRetry={summary.reload} />;
  if (!summary.data) return <LoadingBlock />;
  const s = summary.data;
  const tiles: [MessageKey, string][] = [
    ["mto.summary.orders", String(s.orders)],
    ["mto.summary.sales", t("mto.baht", { amount: formatBaht(s.sales) })],
    ["mto.summary.paid", t("mto.baht", { amount: formatBaht(s.paid) })],
    ["mto.summary.unpaid", t("mto.baht", { amount: formatBaht(s.unpaid) })],
  ];
  return (
    <Card>
      <SectionTitle aside={<span className="text-sm text-dim">{s.date}</span>}>{t("mto.summary.title")}</SectionTitle>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {tiles.map(([k, v]) => (
          <div key={k} className="rounded-xl border border-line bg-raised p-3">
            <dt className="text-xs text-dim">{t(k)}</dt>
            <dd className="text-xl font-bold tabular-nums text-ink">{v}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 text-sm text-dim">
        {Object.entries(s.by_method).map(([m, v]) => `${t(METHOD_KEY[m] ?? "mto.method.counter")} ${formatBaht(v)}`).join(" · ")}
        {s.cancelled > 0 && ` · ${t("mto.summary.cancelled")} ${s.cancelled}`}
      </p>
      {s.top_items.length > 0 && (
        <>
          <h3 className="mt-3 text-sm font-semibold text-ink">{t("mto.summary.top")}</h3>
          <ol className="mt-1 list-decimal pl-5 text-sm text-ink">
            {s.top_items.map((x) => (
              <li key={x.name}>
                {x.name} × {x.quantity} · {t("mto.baht", { amount: formatBaht(x.amount) })}
              </li>
            ))}
          </ol>
        </>
      )}
    </Card>
  );
}

function MenuSwitches() {
  const { t } = useI18n();
  const menu = useApi("mto-menu-all", (s) => mtoApi.menu(true, s));
  const [error, setError] = useState<string | null>(null);
  const toggle = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      menu.reload();
    } catch (e) {
      setError(toApiError(e).message);
    }
  };
  if (menu.error && !menu.data) return <ErrorState error={menu.error} onRetry={menu.reload} />;
  if (!menu.data) return <LoadingBlock />;
  return (
    <Card>
      <SectionTitle>{t("mto.menu.manage")}</SectionTitle>
      {error && (
        <p role="alert" className="mb-2 text-sm text-bad">
          {error}
        </p>
      )}
      <div className="grid gap-x-8 gap-y-3 sm:grid-cols-2">
        {menu.data.items.map((i) => (
          <Switch
            key={i.id}
            checked={i.available}
            label={i.name}
            hint={i.available ? t("mto.menu.onSale") : t("mto.soldOut")}
            onChange={(v) => void toggle(() => mtoApi.setItemAvailable(i.id, v))}
          />
        ))}
      </div>
      <h3 className="mt-5 text-sm font-semibold text-ink">{t("mto.menu.options")}</h3>
      {menu.data.groups.map((g) => (
        <div key={g.id} className="mt-2">
          <p className="text-xs text-dim">{g.name}</p>
          <div className="mt-1 flex flex-wrap gap-2">
            {g.options.map((o) => (
              <button
                key={o.id}
                type="button"
                role="switch"
                aria-checked={o.available}
                onClick={() => void toggle(() => mtoApi.setOptionAvailable(o.id, !o.available))}
                className={buttonClass(o.available ? "secondary" : "danger", "sm")}
              >
                {o.name}
                {!o.available && ` (${t("mto.soldOut")})`}
              </button>
            ))}
          </div>
        </div>
      ))}
    </Card>
  );
}

function PromptPaySettings({ onSaved }: { onSaved: () => void }) {
  const { t } = useI18n();
  const settings = useApi("mto-settings-admin", (s) => mtoApi.settings(s));
  const [name, setName] = useState<string | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  if (!settings.data) return settings.error ? <ErrorState error={settings.error} onRetry={settings.reload} /> : <LoadingBlock />;
  const curName = name ?? settings.data.promptpay_name;
  const curQr = qr ?? settings.data.promptpay_qr;
  const pick = (file: File | undefined) => {
    if (!file) return;
    if (file.size > MAX_QR_BYTES) return setMsg(t("mto.settings.tooBig"));
    const reader = new FileReader();
    reader.onload = () => setQr(String(reader.result));
    reader.readAsDataURL(file);
  };
  const save = async () => {
    setMsg(null);
    try {
      await mtoApi.saveSettings({ promptpay_name: curName, promptpay_qr: curQr });
      setMsg(t("mto.settings.saved"));
      settings.reload();
      onSaved();
    } catch (e) {
      setMsg(toApiError(e).message);
    }
  };
  return (
    <Card>
      <SectionTitle>{t("mto.settings.title")}</SectionTitle>
      <label className="block text-sm text-ink">
        {t("mto.settings.name")}
        <input value={curName} maxLength={128} onChange={(e) => setName(e.target.value)} className="mt-1 w-full rounded-lg border border-line bg-raised px-3 py-2 text-ink" />
      </label>
      <label className="mt-3 block text-sm text-ink">
        {t("mto.settings.qr")}
        <input type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => pick(e.target.files?.[0])} className="mt-1 block text-sm text-dim" />
      </label>
      {curQr && (
        // eslint-disable-next-line @next/next/no-img-element -- preview of the uploaded data: URL
        <img src={curQr} alt={t("mto.qr.alt", { name: curName })} className="mt-2 size-40 rounded-lg bg-white object-contain p-2" />
      )}
      <div className="mt-3 flex items-center gap-3">
        <Button variant="primary" onClick={() => void save()}>
          {t("mto.settings.save")}
        </Button>
        {msg && <span className="text-sm text-dim">{msg}</span>}
      </div>
      <p className="mt-2 text-xs text-dim">{t("mto.settings.hint")}</p>
    </Card>
  );
}

export function MtoCounter() {
  const { t } = useI18n();
  const settings = useApi("mto-settings", (s) => mtoApi.settings(s));
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap gap-2">
        <Link href="/cafe/mto/order" className={buttonClass("primary")}>
          {t("mto.counter.openKiosk")}
        </Link>
        <Link href="/cafe/mto/kitchen" className={buttonClass("secondary")}>
          {t("mto.counter.openKitchen")}
        </Link>
      </div>
      <OrdersToday qr={settings.data?.promptpay_qr ?? ""} qrName={settings.data?.promptpay_name ?? ""} />
      <Summary />
      <MenuSwitches />
      <PromptPaySettings onSaved={settings.reload} />
    </div>
  );
}

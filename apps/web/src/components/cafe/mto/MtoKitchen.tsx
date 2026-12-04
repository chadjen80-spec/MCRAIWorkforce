"use client";

// Kitchen screen: open orders, oldest first, in large type. Every option and note is spelled out; an allergy is a red
// bar WITH the words "แพ้อาหาร: …" (never colour alone). Status: received -> cooking -> done.

import { useState } from "react";
import { Button, ErrorState, LoadingBlock, cx } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { toApiError } from "@/lib/api";
import { isTakeaway, mtoApi, shownOptions, type MtoOrder } from "@/lib/mto";
import { useApi } from "@/lib/useApi";

export const STATUS_KEY: Record<MtoOrder["status"], MessageKey> = {
  placed: "mto.status.placed",
  preparing: "mto.status.preparing",
  delivered: "mto.status.delivered",
  cancelled: "mto.status.cancelled",
};

function minutesAgo(iso: string, now = Date.now()): number {
  return Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60000));
}

export function KitchenTicket({ order, busy, onStatus }: { order: MtoOrder; busy?: boolean; onStatus?: (status: "preparing" | "delivered") => void }) {
  const { t } = useI18n();
  const takeaway = order.lines.every((l) => isTakeaway(l.options));
  const age = minutesAgo(order.created_at);
  return (
    <article aria-label={t("mto.kitchen.ticket", { number: String(order.number) })} className="flex flex-col rounded-2xl border-2 border-line bg-surface">
      {order.allergy && (
        <p role="alert" className="flex items-center gap-2 rounded-t-xl bg-bad px-4 py-3 text-xl font-extrabold text-white">
          <span aria-hidden="true">⚠</span>
          {t("mto.allergyBanner", { allergy: order.allergy })}
        </p>
      )}
      <header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line px-4 py-3">
        <h2 className="text-3xl font-extrabold text-ink">#{order.number}</h2>
        <p className="text-xl font-semibold text-ink">
          {t("mto.table", { label: order.seat_label ?? "?" })}
          {takeaway && <span className="ml-2 rounded bg-warn px-2 text-base text-black">{t("mto.takeaway")}</span>}
        </p>
        <p className="w-full text-sm text-dim">
          {t(STATUS_KEY[order.status])} · {age < 60
            ? t("mto.kitchen.ago", { min: String(age) })
            : t("mto.kitchen.agoHours", { h: String(Math.floor(age / 60)), min: String(age % 60) })}
        </p>
      </header>
      <ul className="flex-1 space-y-3 px-4 py-3">
        {order.lines.map((l, i) => {
          const opts = shownOptions(l.options).filter((o) => !isTakeaway([o]));
          return (
            <li key={`${l.name}-${i}`} className="border-b border-line/60 pb-2 last:border-0">
              <p className="text-2xl font-bold text-ink">
                {l.quantity} × {l.name}
                {!takeaway && isTakeaway(l.options) && <span className="ml-2 rounded bg-warn px-2 text-base text-black">{t("mto.takeaway")}</span>}
              </p>
              {opts.length > 0 && <p className="text-2xl font-semibold text-cyan">{opts.map((o) => o.name).join(" · ")}</p>}
              {l.note && <p className="text-2xl font-bold text-warn">{t("mto.kitchen.note", { note: l.note })}</p>}
            </li>
          );
        })}
      </ul>
      {onStatus && (
        <footer className="p-3">
          {order.status === "placed" ? (
            <Button variant="primary" className="min-h-14 w-full text-lg" disabled={busy} onClick={() => onStatus("preparing")}>
              {t("mto.kitchen.start")}
            </Button>
          ) : (
            <Button variant="primary" className="min-h-14 w-full text-lg" disabled={busy} onClick={() => onStatus("delivered")}>
              {t("mto.kitchen.done")}
            </Button>
          )}
        </footer>
      )}
    </article>
  );
}

export function MtoKitchen() {
  const { t } = useI18n();
  const orders = useApi("mto-kitchen", (s) => mtoApi.orders("open", s), { interval: 4000 });
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const move = async (id: string, status: "preparing" | "delivered") => {
    setBusy(id);
    setError(null);
    try {
      await mtoApi.setStatus(id, status);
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
    <div className="p-4">
      <h1 className="mb-3 text-2xl font-bold text-ink">{t("mto.kitchen.title")}</h1>
      {error && (
        <p role="alert" className="mb-3 text-bad">
          {error}
        </p>
      )}
      {orders.data.items.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-line p-10 text-center text-xl text-dim">{t("mto.kitchen.empty")}</p>
      ) : (
        <div className={cx("grid gap-4 sm:grid-cols-2 xl:grid-cols-3")}>
          {orders.data.items.map((o) => (
            <KitchenTicket key={o.id} order={o} busy={busy === o.id} onStatus={(s) => void move(o.id, s)} />
          ))}
        </div>
      )}
    </div>
  );
}

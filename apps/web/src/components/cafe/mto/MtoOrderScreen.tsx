"use client";

// Customer screen for a made-to-order table (a tablet at the table, signed in by staff). Two ways to order, each
// complete on its own: hold the button and tell Mira, or tap the picture menu. The cart stays on screen; nothing is
// ordered until the customer presses the large Confirm button. Mira cannot press it.

import Link from "next/link";
import { useCallback, useMemo, useRef, useState } from "react";
import { Badge, Button, ErrorState, LoadingBlock, cx } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import type { MessageKey } from "@/i18n/dictionaries";
import { newIdempotencyKey, toApiError } from "@/lib/api";
import { formatBaht } from "@/lib/cafe";
import { dishEmoji, mtoApi, type MtoCart, type MtoItem, type MtoMenu, type MtoOrder, type MtoSettings } from "@/lib/mto";
import { useApi } from "@/lib/useApi";
import { VoiceError, canListen, listenWhileHeld, speak, type HeldListening } from "@/lib/voice";
import { MtoCartPanel } from "./MtoCart";
import { MtoOptionSheet } from "./MtoOptionSheet";

const VOICE_ERRORS: Partial<Record<string, MessageKey>> = {
  denied: "mto.voice.denied",
  "no-microphone": "mto.voice.noMic",
  "no-speech": "mto.voice.noSpeech",
  unsupported: "mto.voice.unsupported",
};

export function TablePicker({ onPick }: { onPick: (id: string) => void }) {
  const { t } = useI18n();
  const tables = useApi("mto-tables", (s) => mtoApi.tables(s));
  if (tables.error) return <ErrorState error={tables.error} onRetry={tables.reload} />;
  if (!tables.data) return <LoadingBlock />;
  return (
    <div className="mx-auto max-w-xl p-6">
      <h1 className="mb-2 text-2xl font-bold text-ink">{t("mto.pickTable")}</h1>
      <p className="mb-4 text-dim">{t("mto.pickTable.hint")}</p>
      <div className="grid grid-cols-3 gap-3">
        {tables.data.items.map((tb) => (
          <button key={tb.id} type="button" onClick={() => onPick(tb.id)} className="min-h-20 rounded-2xl border border-line bg-raised text-2xl font-bold text-ink hover:border-cyan">
            {tb.label}
            {tb.zone && <span className="block text-xs font-normal text-dim">{tb.zone}</span>}
          </button>
        ))}
      </div>
    </div>
  );
}

export function pendingQuestion(cart: MtoCart | null, menu: MtoMenu | undefined): string | null {
  const first = cart?.pending?.queue?.[0];
  if (!first || !menu) return null;
  const item = menu.items.find((i) => i.id === first.item_id);
  const group = menu.groups.find((g) => g.id === first.group_id);
  return item && group ? `${item.name} — ${group.name}` : null;
}

export function MtoOrderScreen({ seatId, onChangeTable }: { seatId: string; onChangeTable?: () => void }) {
  const { t, locale } = useI18n();
  const menu = useApi("mto-menu", (s) => mtoApi.menu(false, s), { interval: 30000 });
  const settings = useApi<MtoSettings>("mto-settings", (s) => mtoApi.settings(s));
  const [cart, setCart] = useState<MtoCart | null>(null);
  const [category, setCategory] = useState<string | null>(null);
  const [sheet, setSheet] = useState<MtoItem | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reply, setReply] = useState<string>("");
  const [heard, setHeard] = useState("");
  const [listening, setListening] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [typed, setTyped] = useState("");
  const [placed, setPlaced] = useState<MtoOrder | null>(null);
  const [submitKey, setSubmitKey] = useState(newIdempotencyKey);
  const held = useRef<HeldListening | null>(null);
  const lang = locale === "th" ? "th-TH" : "en-US";
  const micOk = useMemo(() => canListen(), []);

  const loadCart = useCallback(async () => {
    try {
      setCart(await mtoApi.cart(seatId));
    } catch (e) {
      setError(toApiError(e).message);
    }
  }, [seatId]);
  // first load (and a slow refresh, so a second tablet at the same table stays in step)
  const served = useApi(`mto-cart-${seatId}`, (s) => mtoApi.cart(seatId, s), { interval: 15000 });
  const shownCart = cart && served.data && served.data.version <= cart.version ? cart : (served.data ?? cart);

  const run = async (fn: () => Promise<MtoCart>) => {
    setBusy(true);
    setError(null);
    try {
      setCart(await fn());
    } catch (e) {
      const err = toApiError(e);
      setError(err.message);
      void loadCart();
    } finally {
      setBusy(false);
    }
  };

  const askMira = async (text: string) => {
    if (!text.trim()) return;
    setThinking(true);
    setError(null);
    setHeard(text);
    try {
      const turn = await mtoApi.mira(seatId, text, locale === "th" ? "th" : "en");
      setCart(turn.cart);
      setReply(turn.reply);
      void speak(turn.reply, lang);
    } catch (e) {
      setError(toApiError(e).message);
    } finally {
      setThinking(false);
    }
  };

  const startTalk = () => {
    if (!micOk || held.current || thinking) return;
    setHeard("");
    setReply("");
    setListening(true);
    const h = listenWhileHeld(lang, { onInterim: setHeard });
    held.current = h;
    h.result
      .then((text) => askMira(text))
      .catch((e) => {
        if (e instanceof VoiceError && e.code !== "aborted") setReply(t(VOICE_ERRORS[e.code] ?? "mto.voice.failed"));
      })
      .finally(() => {
        held.current = null;
        setListening(false);
      });
  };
  const stopTalk = () => held.current?.stop();

  const confirm = async () => {
    if (!shownCart?.confirm_token) return;
    setBusy(true);
    setError(null);
    try {
      const order = await mtoApi.submit(seatId, shownCart.confirm_token, submitKey);
      setPlaced(order);
      setSubmitKey(newIdempotencyKey());
      setReply("");
      await loadCart();
      void speak(t("mto.done.spoken", { number: String(order.number), amount: formatBaht(order.total) }), lang);
    } catch (e) {
      const err = toApiError(e);
      setError(err.code === "CART_CHANGED" ? t("mto.error.changed") : err.message);
      await loadCart();
    } finally {
      setBusy(false);
    }
  };

  if (placed) {
    const qr = settings.data?.promptpay_qr;
    return (
      <div className="mx-auto flex max-w-xl flex-col items-center gap-4 p-6 text-center">
        <p className="text-5xl" aria-hidden="true">
          ✅
        </p>
        <h1 className="text-3xl font-bold text-ink">{t("mto.done.title", { number: String(placed.number) })}</h1>
        <p className="text-xl text-ink">{t("mto.done.total", { amount: formatBaht(placed.total) })}</p>
        {placed.allergy && (
          <p className="w-full rounded-lg border-l-8 border-bad bg-bad/15 p-3 text-left font-semibold text-bad">{t("mto.allergyBanner", { allergy: placed.allergy })}</p>
        )}
        {qr ? (
          <figure className="rounded-2xl bg-white p-4">
            {/* eslint-disable-next-line @next/next/no-img-element -- the shop's own uploaded data: URL */}
            <img src={qr} alt={t("mto.qr.alt", { name: settings.data?.promptpay_name ?? "" })} className="mx-auto size-64 object-contain" />
            <figcaption className="mt-2 text-sm text-black">
              {t("mto.qr.scan", { amount: formatBaht(placed.total) })}
              {settings.data?.promptpay_name ? ` · ${settings.data.promptpay_name}` : ""}
            </figcaption>
          </figure>
        ) : null}
        <p className="text-dim">{qr ? t("mto.done.pay") : t("mto.done.payCounter")}</p>
        <Button variant="primary" onClick={() => setPlaced(null)}>
          {t("mto.done.again")}
        </Button>
      </div>
    );
  }

  if (menu.error && !menu.data) return <ErrorState error={menu.error} onRetry={menu.reload} />;
  if (!menu.data) return <LoadingBlock />;
  const data = menu.data;
  const shown = data.items.filter((i) => !category || i.category_id === category);
  const catName = (id: string) => data.categories.find((c) => c.id === id)?.name ?? "";
  const groupsOf = (item: MtoItem) => item.option_group_ids.map((id) => data.groups.find((g) => g.id === id)).filter((g): g is NonNullable<typeof g> => Boolean(g));

  const tap = (item: MtoItem) => {
    if (!item.orderable) return;
    if (groupsOf(item).length === 0) {
      void run(() => mtoApi.addLine(seatId, { item_id: item.id, option_ids: [], quantity: 1 }));
    } else {
      setSheet(item);
    }
  };

  return (
    <div className="grid min-h-full gap-4 p-4 lg:grid-cols-[1fr_380px]">
      <div className="flex min-w-0 flex-col gap-4">
        {/* Mira */}
        <section aria-label={t("mto.mira.title")} className="flex flex-wrap items-center gap-4 rounded-2xl border border-line bg-surface p-4">
          <div aria-hidden="true" className={cx("flex size-14 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-fuchsia-500 to-blue-500 text-2xl font-bold text-white", listening && "mic-live")}>
            M
          </div>
          <div className="min-w-0 flex-1" aria-live="polite">
            <p className="text-sm text-dim">{listening ? t("mto.mira.listening") : thinking ? t("mto.mira.thinking") : heard ? t("mto.mira.heard", { text: heard }) : ""}</p>
            <p className="text-lg text-ink">{reply || t("mto.mira.hello")}</p>
          </div>
          <button
            type="button"
            disabled={!micOk || thinking}
            onPointerDown={(e) => {
              e.preventDefault();
              startTalk();
            }}
            onPointerUp={stopTalk}
            onPointerLeave={stopTalk}
            onPointerCancel={stopTalk}
            onKeyDown={(e) => {
              if ((e.key === " " || e.key === "Enter") && !e.repeat) {
                e.preventDefault();
                startTalk();
              }
            }}
            onKeyUp={(e) => {
              if (e.key === " " || e.key === "Enter") stopTalk();
            }}
            aria-pressed={listening}
            className={cx(
              "min-h-16 min-w-44 touch-none select-none rounded-full px-6 text-lg font-bold transition",
              listening ? "bg-gradient-to-r from-fuchsia-500 to-blue-500 text-white" : "bg-gradient-to-r from-brand to-cyan text-[#04121f]",
              (!micOk || thinking) && "cursor-not-allowed opacity-50",
            )}
          >
            🎤 {listening ? t("mto.mira.release") : t("mto.mira.hold")}
          </button>
          {!micOk && <p className="w-full text-sm text-warn">{t("mto.voice.unsupported")}</p>}
          <form
            className="flex w-full gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              const text = typed;
              setTyped("");
              void askMira(text);
            }}
          >
            <input
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              maxLength={1000}
              aria-label={t("mto.mira.type")}
              placeholder={t("mto.mira.type")}
              className="min-w-0 flex-1 rounded-lg border border-line bg-raised px-3 py-2 text-ink"
            />
            <Button type="submit" disabled={thinking || !typed.trim()}>
              {t("mto.mira.send")}
            </Button>
          </form>
        </section>

        {/* picture menu */}
        <section aria-label={t("mto.menu.title")} className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {[{ id: null as string | null, name: t("mto.menu.all") }, ...data.categories].map((c) => (
              <button
                key={c.id ?? "all"}
                type="button"
                aria-pressed={category === c.id}
                onClick={() => setCategory(c.id)}
                className={cx("min-h-11 rounded-full border px-4 text-base", category === c.id ? "border-cyan bg-cyan/20 font-semibold text-ink" : "border-line text-dim")}
              >
                {c.name}
              </button>
            ))}
            {onChangeTable && (
              <Button size="sm" variant="ghost" className="ml-auto" onClick={onChangeTable}>
                {t("mto.changeTable")}
              </Button>
            )}
          </div>
          <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
            {shown.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  disabled={!item.orderable || busy}
                  onClick={() => tap(item)}
                  aria-label={`${item.name} ${t("mto.baht", { amount: formatBaht(item.price) })}${item.orderable ? "" : ` ${t("mto.soldOut")}`}`}
                  className={cx(
                    "flex h-full w-full flex-col overflow-hidden rounded-2xl border text-left transition",
                    item.orderable ? "border-line bg-raised hover:border-cyan" : "border-line bg-raised opacity-50",
                  )}
                >
                  <span aria-hidden="true" className="flex h-24 items-center justify-center bg-gradient-to-br from-brand/30 to-cyan/10 text-5xl">
                    {dishEmoji(item.name, catName(item.category_id))}
                  </span>
                  <span className="flex flex-1 flex-col gap-1 p-3">
                    <span className="text-lg font-semibold text-ink">{item.name}</span>
                    <span className="flex items-center justify-between">
                      <span className="tabular-nums text-ink">{t("mto.baht", { amount: formatBaht(item.price) })}</span>
                      {!item.orderable && <Badge tone="danger">{t("mto.soldOut")}</Badge>}
                    </span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      </div>

      <div className="lg:sticky lg:top-4 lg:h-[calc(100vh-2rem)]">
        <MtoCartPanel
          cart={shownCart}
          busy={busy}
          error={error}
          pendingText={pendingQuestion(shownCart, data)}
          onQuantity={(id, q) => void run(() => mtoApi.updateLine(seatId, id, { quantity: q }))}
          onRemove={(id) => void run(() => mtoApi.removeLine(seatId, id))}
          onAllergy={(text) => void run(() => mtoApi.setAllergy(seatId, text))}
          onClear={() => void run(() => mtoApi.clear(seatId))}
          onConfirm={() => void confirm()}
        />
      </div>

      {sheet && (
        <MtoOptionSheet
          item={sheet}
          groups={groupsOf(sheet)}
          busy={busy}
          onClose={() => setSheet(null)}
          onAdd={(optionIds, quantity, note) => {
            const item = sheet;
            setSheet(null);
            void run(() => mtoApi.addLine(seatId, { item_id: item.id, option_ids: optionIds, quantity, note }));
          }}
        />
      )}

      <Link href="/cafe/mto" className="sr-only focus:not-sr-only">
        {t("mto.exit")}
      </Link>
    </div>
  );
}

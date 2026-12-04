"use client";

// The table's cart, always on screen: every dish with its options, note and server price, the allergy the customer
// told us, the server's total, and one large Confirm button. Confirm only works with the cart's confirmation token,
// which the server gives for this exact cart version; the button is the only thing that ever sends it.

import { useState } from "react";
import { Button, cx } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import { formatBaht } from "@/lib/cafe";
import { isTakeaway, shownOptions, type MtoCart as Cart, type MtoCartLine } from "@/lib/mto";

export function CartLineView({
  line,
  busy,
  onQuantity,
  onRemove,
}: {
  line: MtoCartLine;
  busy?: boolean;
  onQuantity?: (lineId: string, quantity: number) => void;
  onRemove?: (lineId: string) => void;
}) {
  const { t } = useI18n();
  const opts = shownOptions(line.options);
  return (
    <li className={cx("rounded-xl border p-3", line.error ? "border-bad/60 bg-bad/10" : "border-line bg-raised")}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-base font-semibold text-ink">
            {line.name}
            {isTakeaway(line.options) && <span className="ml-2 rounded bg-warn/20 px-1.5 text-xs text-warn">{t("mto.takeaway")}</span>}
          </p>
          {opts.length > 0 && <p className="text-sm text-ink/90">{opts.filter((o) => !isTakeaway([o])).map((o) => o.name).join(" · ")}</p>}
          {line.note && <p className="text-sm text-warn">{t("mto.cart.noteLine", { note: line.note })}</p>}
          {line.error && <p className="mt-1 text-sm font-medium text-bad">{t("mto.cart.unavailable")}</p>}
        </div>
        <p className="shrink-0 text-right font-semibold tabular-nums text-ink">
          {line.line_total ? t("mto.baht", { amount: formatBaht(line.line_total) }) : "—"}
        </p>
      </div>
      {(onQuantity || onRemove) && (
        <div className="mt-2 flex items-center gap-2">
          {onQuantity && (
            <>
              <Button
                size="sm"
                aria-label={t("mto.cart.less", { name: line.name })}
                disabled={busy || line.quantity <= 1}
                onClick={() => onQuantity(line.id, line.quantity - 1)}
              >
                −
              </Button>
              <span className="min-w-6 text-center tabular-nums text-ink" aria-label={t("mto.cart.quantity")}>
                {line.quantity}
              </span>
              <Button
                size="sm"
                aria-label={t("mto.cart.more", { name: line.name })}
                disabled={busy || line.quantity >= 20}
                onClick={() => onQuantity(line.id, line.quantity + 1)}
              >
                +
              </Button>
            </>
          )}
          {onRemove && (
            <Button size="sm" variant="ghost" className="ml-auto" disabled={busy} onClick={() => onRemove(line.id)}>
              {t("mto.cart.remove", { name: line.name })}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

export function MtoCartPanel({
  cart,
  busy = false,
  pendingText,
  error,
  onQuantity,
  onRemove,
  onAllergy,
  onClear,
  onConfirm,
}: {
  cart: Cart | null;
  busy?: boolean;
  /** What Mira is still asking about, shown so a customer who did not hear it can see it. */
  pendingText?: string | null;
  error?: string | null;
  onQuantity: (lineId: string, quantity: number) => void;
  onRemove: (lineId: string) => void;
  onAllergy: (text: string) => void;
  onClear: () => void;
  onConfirm: () => void;
}) {
  const { t } = useI18n();
  // the customer's unsaved typing; null = show what the server has
  const [draft, setDraft] = useState<string | null>(null);
  const allergy = draft ?? cart?.allergy ?? "";
  const setAllergy = setDraft;
  const lines = cart?.lines ?? [];
  const canConfirm = Boolean(cart?.confirm_token) && !busy;

  return (
    <aside aria-label={t("mto.cart.title")} className="flex h-full flex-col gap-3 rounded-2xl border border-line bg-surface p-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-ink">
          {t("mto.cart.title")}
          {cart?.seat_label ? <span className="ml-2 text-sm font-normal text-dim">{t("mto.table", { label: cart.seat_label })}</span> : null}
        </h2>
        {lines.length > 0 && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={onClear}>
            {t("mto.cart.clear")}
          </Button>
        )}
      </div>

      {lines.length === 0 ? (
        <p className="rounded-xl border border-dashed border-line p-6 text-center text-sm text-dim">{t("mto.cart.empty")}</p>
      ) : (
        <ul className="flex-1 space-y-2 overflow-auto" aria-live="polite">
          {lines.map((line) => (
            <CartLineView key={line.id} line={line} busy={busy} onQuantity={onQuantity} onRemove={onRemove} />
          ))}
        </ul>
      )}

      {pendingText && (
        <p role="status" className="rounded-lg border border-cyan/50 bg-cyan/10 p-2 text-sm text-ink">
          {t("mto.cart.pending", { question: pendingText })}
        </p>
      )}

      <form
        className="space-y-1"
        onSubmit={(e) => {
          e.preventDefault();
          onAllergy(allergy.trim());
          setDraft(null);
        }}
      >
        <label htmlFor="mto-allergy" className="block text-sm font-medium text-ink">
          {t("mto.cart.allergy.label")}
        </label>
        <div className="flex gap-2">
          <input
            id="mto-allergy"
            value={allergy}
            maxLength={200}
            onChange={(e) => setAllergy(e.target.value)}
            placeholder={t("mto.cart.allergy.placeholder")}
            className="min-w-0 flex-1 rounded-lg border border-line bg-raised px-3 py-2 text-sm text-ink"
          />
          <Button type="submit" size="sm" disabled={busy || allergy.trim() === (cart?.allergy ?? "")}>
            {t("mto.cart.allergy.save")}
          </Button>
        </div>
        {cart?.allergy && (
          <p className="rounded-md border-l-4 border-bad bg-bad/10 px-2 py-1 text-sm font-medium text-bad">
            {t("mto.allergyBanner", { allergy: cart.allergy })}
          </p>
        )}
        <p className="text-xs text-dim">{t("mto.cart.allergy.note")}</p>
      </form>

      <div className="flex items-baseline justify-between border-t border-line pt-3">
        <span className="text-base text-dim">{t("mto.cart.total")}</span>
        <span className="text-2xl font-bold tabular-nums text-ink" data-testid="mto-total">
          {t("mto.baht", { amount: formatBaht(cart?.total ?? "0.00") })}
        </span>
      </div>
      {error && (
        <p role="alert" className="text-sm font-medium text-bad">
          {error}
        </p>
      )}
      <button
        type="button"
        onClick={onConfirm}
        disabled={!canConfirm}
        className={cx(
          "min-h-16 w-full rounded-2xl px-4 text-xl font-bold transition",
          canConfirm ? "bg-gradient-to-r from-ok to-cyan text-[#04121f] hover:brightness-110" : "cursor-not-allowed bg-raised text-dim",
        )}
      >
        {busy ? t("mto.cart.sending") : t("mto.cart.confirm", { amount: formatBaht(cart?.total ?? "0.00") })}
      </button>
      <p className="text-center text-xs text-dim">{t("mto.cart.confirmHint")}</p>
    </aside>
  );
}

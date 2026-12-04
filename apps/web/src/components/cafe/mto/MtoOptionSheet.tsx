"use client";

// Tap ordering: choose a dish's options (one per group, or several where the group allows), quantity and a note.
// Required groups must be answered before "Add". The price here is a preview from the server's menu prices; the cart
// shows the price the server worked out.

import { useMemo, useState } from "react";
import { Button, cx } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import { formatBaht, sumBaht } from "@/lib/cafe";
import { missingGroups, type MtoGroup, type MtoItem } from "@/lib/mto";

export function MtoOptionSheet({
  item,
  groups,
  busy = false,
  onAdd,
  onClose,
}: {
  item: MtoItem;
  groups: MtoGroup[];
  busy?: boolean;
  onAdd: (optionIds: string[], quantity: number, note: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [chosen, setChosen] = useState<Set<string>>(
    () => new Set(groups.filter((g) => !g.multi).flatMap((g) => g.options.filter((o) => o.is_default && o.available).map((o) => o.id))),
  );
  const [quantity, setQuantity] = useState(1);
  const [note, setNote] = useState("");
  const missing = missingGroups(groups, chosen);
  const unit = useMemo(
    () => sumBaht([{ price: item.price, quantity: 1 }, ...groups.flatMap((g) => g.options.filter((o) => chosen.has(o.id)).map((o) => ({ price: o.price_delta, quantity: 1 })))]),
    [chosen, groups, item.price],
  );
  const total = sumBaht([{ price: unit, quantity }]);

  const toggle = (g: MtoGroup, id: string) =>
    setChosen((prev) => {
      const next = new Set(prev);
      if (g.multi) {
        if (next.has(id)) next.delete(id);
        else next.add(id);
      } else {
        g.options.forEach((o) => next.delete(o.id));
        next.add(id);
      }
      return next;
    });

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="mto-sheet-title" className="fixed inset-0 z-[60] flex items-end justify-center bg-black/60 sm:items-center">
      <div className="max-h-[92vh] w-full max-w-2xl overflow-auto rounded-t-3xl border border-line bg-surface p-5 sm:rounded-3xl">
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <h2 id="mto-sheet-title" className="text-2xl font-bold text-ink">
              {item.name}
            </h2>
            <p className="text-dim">{t("mto.baht", { amount: formatBaht(item.price) })}</p>
          </div>
          <Button variant="ghost" onClick={onClose} aria-label={t("mto.sheet.close")}>
            ✕
          </Button>
        </div>

        {groups.map((g) => (
          <fieldset key={g.id} className="mb-4">
            <legend className="mb-2 flex items-center gap-2 text-base font-semibold text-ink">
              {g.name}
              <span className={cx("rounded px-1.5 text-xs", g.required ? "bg-warn/20 text-warn" : "bg-raised text-dim")}>
                {g.required ? t("mto.sheet.required") : g.multi ? t("mto.sheet.pickMany") : t("mto.sheet.pickOne")}
              </span>
            </legend>
            <div className="flex flex-wrap gap-2">
              {g.options.map((o) => {
                const on = chosen.has(o.id);
                return (
                  <button
                    key={o.id}
                    type="button"
                    role={g.multi ? "checkbox" : "radio"}
                    aria-checked={on}
                    disabled={!o.available}
                    onClick={() => toggle(g, o.id)}
                    className={cx(
                      "min-h-12 rounded-xl border px-4 py-2 text-base transition",
                      on ? "border-cyan bg-cyan/20 font-semibold text-ink" : "border-line bg-raised text-ink hover:border-cyan/60",
                      !o.available && "cursor-not-allowed line-through opacity-50",
                    )}
                  >
                    {o.name}
                    {o.price_delta !== "0.00" && <span className="ml-1 text-sm text-dim">+{formatBaht(o.price_delta)}</span>}
                    {!o.available && <span className="ml-1 text-xs">({t("mto.soldOut")})</span>}
                  </button>
                );
              })}
            </div>
          </fieldset>
        ))}

        <label className="mb-4 block">
          <span className="mb-1 block text-sm font-medium text-ink">{t("mto.sheet.note")}</span>
          <input
            value={note}
            maxLength={120}
            onChange={(e) => setNote(e.target.value)}
            placeholder={t("mto.sheet.notePlaceholder")}
            className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-ink"
          />
        </label>

        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2" aria-label={t("mto.cart.quantity")}>
            <Button aria-label={t("mto.cart.less", { name: item.name })} disabled={quantity <= 1} onClick={() => setQuantity((q) => q - 1)}>
              −
            </Button>
            <span className="min-w-8 text-center text-xl tabular-nums text-ink">{quantity}</span>
            <Button aria-label={t("mto.cart.more", { name: item.name })} disabled={quantity >= 20} onClick={() => setQuantity((q) => q + 1)}>
              +
            </Button>
          </div>
          <button
            type="button"
            disabled={missing.length > 0 || busy}
            onClick={() => onAdd([...chosen], quantity, note.trim())}
            className={cx(
              "min-h-14 flex-1 rounded-2xl px-4 text-lg font-bold transition",
              missing.length === 0 && !busy ? "bg-gradient-to-r from-brand to-cyan text-[#04121f]" : "cursor-not-allowed bg-raised text-dim",
            )}
          >
            {missing.length > 0 ? t("mto.sheet.missing", { group: missing[0].name }) : t("mto.sheet.add", { amount: formatBaht(total) })}
          </button>
        </div>
      </div>
    </div>
  );
}

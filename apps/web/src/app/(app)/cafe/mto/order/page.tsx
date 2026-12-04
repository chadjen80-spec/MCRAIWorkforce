"use client";

// The table tablet. Which table it is stays in this browser (localStorage), so staff pick it once.

import { useState, useSyncExternalStore } from "react";
import { MtoFullscreen } from "@/components/cafe/mto/MtoFullscreen";
import { MtoOrderScreen, TablePicker } from "@/components/cafe/mto/MtoOrderScreen";

const KEY = "mto.table";
const subscribe = (cb: () => void) => {
  window.addEventListener("storage", cb);
  return () => window.removeEventListener("storage", cb);
};
const saved = () => new URLSearchParams(window.location.search).get("table") || window.localStorage.getItem(KEY) || "";

export default function MadeToOrderTablePage() {
  const stored = useSyncExternalStore(subscribe, saved, () => null);
  const [picked, setPicked] = useState<string | null | undefined>(undefined);
  const table = picked === undefined ? stored : picked;
  const pick = (id: string | null) => {
    if (id) window.localStorage.setItem(KEY, id);
    else window.localStorage.removeItem(KEY);
    setPicked(id);
  };
  return (
    <MtoFullscreen>
      {table === null && picked === undefined && stored === null ? null : table ? (
        <MtoOrderScreen seatId={table} onChangeTable={() => pick(null)} />
      ) : (
        <TablePicker onPick={pick} />
      )}
    </MtoFullscreen>
  );
}

"use client";

import { CafeShell } from "@/components/cafe/CafeShell";
import { MtoCounter } from "@/components/cafe/mto/MtoCounter";

export default function MadeToOrderCounterPage() {
  return <CafeShell module="made_to_order">{() => <MtoCounter />}</CafeShell>;
}

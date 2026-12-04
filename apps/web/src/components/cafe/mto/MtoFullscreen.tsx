"use client";

// Full-screen frame for the table tablet and the kitchen screen: covers the app's navigation, keeps the café and
// made-to-order switches as the gate (a module that is off shows why, never fake data).

import Link from "next/link";
import type { ReactNode } from "react";
import { Card, ErrorState, LoadingBlock } from "@/components/ui";
import { useI18n } from "@/i18n/I18nProvider";
import { cafeApi } from "@/lib/cafe";
import { useApi } from "@/lib/useApi";
import { ModuleOff } from "../CafeShell";

export function MtoFullscreen({ children }: { children: ReactNode }) {
  const { t, locale } = useI18n();
  const features = useApi("cafe-features", (signal) => cafeApi.features(signal));
  let body: ReactNode;
  if (features.loading) body = <LoadingBlock />;
  else if (!features.data) body = features.error ? <ErrorState error={features.error} onRetry={features.reload} /> : null;
  else if (!features.data.enabled || !features.data.modules.made_to_order) body = <div className="p-6"><ModuleOff module="made_to_order" /></div>;
  else body = children;
  return (
    <div lang={locale} className="fixed inset-0 z-40 overflow-auto bg-bg">
      <Link href="/cafe/mto" className="absolute right-3 top-2 z-10 text-xs text-dim hover:text-ink">
        {t("mto.exit")}
      </Link>
      {features.loading ? <Card className="m-6">{body}</Card> : body}
    </div>
  );
}

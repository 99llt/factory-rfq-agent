"use client";

import { useMemo } from "react";
import { createUsageGateway } from "./usage-api";
import { UsageDashboard } from "./usage-dashboard";

export function UsageApp({ apiBaseUrl }: { apiBaseUrl: string }) {
  const gateway = useMemo(
    () => createUsageGateway({ baseUrl: apiBaseUrl }),
    [apiBaseUrl],
  );
  return <UsageDashboard gateway={gateway} />;
}

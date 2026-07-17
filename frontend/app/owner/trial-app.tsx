"use client";

import { useMemo } from "react";
import { createUsageGateway } from "../usage/usage-api";
import { createTrialConsoleGateway } from "./api-client";
import { TrialConsole } from "./trial-console";
import type { TrialView } from "./trial-contracts";

export function OwnerApp({
  apiBaseUrl,
  initialView = "inquiry",
}: {
  apiBaseUrl: string;
  initialView?: TrialView;
}) {
  const trialGateway = useMemo(
    () => createTrialConsoleGateway({ baseUrl: apiBaseUrl }),
    [apiBaseUrl],
  );
  const usageGateway = useMemo(
    () => createUsageGateway({ baseUrl: apiBaseUrl }),
    [apiBaseUrl],
  );
  return <TrialConsole
    gateway={trialGateway}
    usageGateway={usageGateway}
    initialView={initialView}
  />;
}

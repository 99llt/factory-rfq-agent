"use client";

import { trialConsoleGateway } from "./api-client";
import { TrialConsole } from "./trial-console";

/** Browser composition root. The bearer token stays inside TrialConsole state. */
export function TrialApp() {
  return <TrialConsole gateway={trialConsoleGateway} />;
}

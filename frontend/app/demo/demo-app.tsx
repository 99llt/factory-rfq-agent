"use client";

import { useMemo } from "react";
import { createDemoGateway } from "./demo-api";
import { DemoChat } from "./demo-chat";

export function DemoApp({ apiBaseUrl }: { apiBaseUrl: string }) {
  const gateway = useMemo(() => createDemoGateway(apiBaseUrl), [apiBaseUrl]);
  return <DemoChat gateway={gateway} />;
}

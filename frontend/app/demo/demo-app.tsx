"use client";

import { demoGateway } from "./demo-api";
import { DemoChat } from "./demo-chat";

export function DemoApp() {
  return <DemoChat gateway={demoGateway} />;
}

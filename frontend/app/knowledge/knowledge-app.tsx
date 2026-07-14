"use client";

import { knowledgeGateway } from "./knowledge-api";
import { KnowledgeConsole } from "./knowledge-console";

/** Browser composition root. The API gateway remains on the client side. */
export function KnowledgeApp() {
  return <KnowledgeConsole gateway={knowledgeGateway} />;
}

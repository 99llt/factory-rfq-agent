import type { Metadata } from "next";
import { UsageApp } from "./usage-app";

export const metadata: Metadata = {
  title: "Token 用量 | 工厂询单 Agent",
  description: "老板查看询盘文字与图纸视觉模型的 Token 实测用量。",
};

function ownerApiPort(rawPort: string | undefined): string {
  const port = Number(rawPort ?? "8000");
  return Number.isInteger(port) && port > 0 && port <= 65_535 ? String(port) : "8000";
}

export default function UsagePage() {
  const configured = process.env.FACTORY_OWNER_BROWSER_API_URL
    ?? process.env.NEXT_PUBLIC_FACTORY_API_URL;
  const apiBaseUrl = (
    configured ?? `http://127.0.0.1:${ownerApiPort(process.env.FACTORY_OWNER_API_PORT)}`
  ).replace(/\/$/u, "");
  return <UsageApp apiBaseUrl={apiBaseUrl} />;
}

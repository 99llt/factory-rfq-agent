import type { Metadata } from "next";
import { ownerApiBaseUrl } from "../owner/owner-api-base";
import { OwnerApp } from "../owner/trial-app";

export const metadata: Metadata = {
  title: "老板后台 · Token 用量 | 工厂询单 Agent",
  description: "老板后台中的询盘文字与图纸视觉模型 Token 实测用量。",
};

export default function UsagePage() {
  return <OwnerApp apiBaseUrl={ownerApiBaseUrl()} initialView="usage" />;
}

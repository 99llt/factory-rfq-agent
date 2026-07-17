import type { Metadata } from "next";
import { ownerApiBaseUrl } from "./owner-api-base";
import { OwnerApp } from "./trial-app";

export const metadata: Metadata = {
  title: "老板后台 | 工厂询单 Agent",
  description: "老板确认询单、处理待办、查看运行记录和 Token 用量。",
};

export default function OwnerPage() {
  return <OwnerApp apiBaseUrl={ownerApiBaseUrl()} />;
}

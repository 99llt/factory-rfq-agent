import type { Metadata } from "next";
import { headers } from "next/headers";
import { DemoApp } from "./demo-app";

export async function generateMetadata(): Promise<Metadata> {
  const incoming = await headers();
  const host = incoming.get("x-forwarded-host") ?? incoming.get("host") ?? "localhost";
  const protocol = incoming.get("x-forwarded-proto") ?? (host.startsWith("localhost") ? "http" : "https");
  const image = `${protocol}://${host}/og.png`;
  const title = "工厂询单助手 · 客户演示";
  const description = "模拟客户发送机加工询盘，体验需求提取、图纸理解、澄清追问与安全转人工。";
  return {
    title,
    description,
    openGraph: { title, description, type: "website", images: [{ url: image, width: 1200, height: 630 }] },
    twitter: { card: "summary_large_image", title, description, images: [image] },
  };
}

export default async function DemoPage() {
  const incoming = await headers();
  const configured = process.env.FACTORY_DEMO_BROWSER_API_URL
    ?? process.env.NEXT_PUBLIC_FACTORY_DEMO_API_URL;
  const host = incoming.get("x-forwarded-host") ?? incoming.get("host") ?? "127.0.0.1:3010";
  const hostname = host.replace(/:\d+$/, "");
  const isLocalHost = hostname === "localhost" || hostname === "127.0.0.1";
  if (process.env.NODE_ENV === "production" && !configured && !isLocalHost) {
    throw new Error("FACTORY_DEMO_BROWSER_API_URL is required for a production demo.");
  }
  const protocol = incoming.get("x-forwarded-proto") ?? (isLocalHost ? "http" : "https");
  const apiBaseUrl = (configured ?? `${protocol}://${hostname}:8010`).replace(/\/$/, "");
  return <DemoApp apiBaseUrl={apiBaseUrl} />;
}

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

export default function DemoPage() {
  return <DemoApp />;
}

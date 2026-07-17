import type { Metadata } from "next";
import { headers } from "next/headers";
import { DemoApp } from "./demo-app";

function localApiPort(rawPort: string | undefined): string {
  const port = Number(rawPort ?? "8010");
  return Number.isInteger(port) && port > 0 && port <= 65_535 ? String(port) : "8010";
}

function requestProtocol(
  incoming: Pick<Headers, "get">,
  host: string,
  configuredApiUrl: string | undefined,
): "http" | "https" {
  const forwarded = incoming.get("x-forwarded-proto");
  if (forwarded === "http" || forwarded === "https") return forwarded;
  const localHost = /^(?:localhost|127\.0\.0\.1)(?::\d+)?$/.test(host);
  const localDemoRuntime = !configuredApiUrl && Boolean(process.env.FACTORY_DEMO_API_PORT);
  return localHost || localDemoRuntime ? "http" : "https";
}

export async function generateMetadata(): Promise<Metadata> {
  const incoming = await headers();
  const host = incoming.get("x-forwarded-host") ?? incoming.get("host") ?? "localhost";
  const configured = process.env.FACTORY_DEMO_BROWSER_API_URL
    ?? process.env.NEXT_PUBLIC_FACTORY_DEMO_API_URL;
  const protocol = requestProtocol(incoming, host, configured);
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
  if (
    process.env.NODE_ENV === "production"
    && !configured
    && !process.env.FACTORY_DEMO_API_PORT
    && !isLocalHost
  ) {
    throw new Error("FACTORY_DEMO_BROWSER_API_URL is required for a production demo.");
  }
  const protocol = requestProtocol(incoming, host, configured);
  const apiPort = localApiPort(process.env.FACTORY_DEMO_API_PORT);
  const apiBaseUrl = (configured ?? `${protocol}://${hostname}:${apiPort}`).replace(/\/$/, "");
  return <DemoApp apiBaseUrl={apiBaseUrl} />;
}

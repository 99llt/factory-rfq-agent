import type { NextRequest } from "next/server";

const ALLOWED_EXACT_PATHS = new Set([
  "health",
  "api/v1/attachments",
  "api/v1/drawing-analyses",
  "api/v1/owner-sessions",
  "api/v1/owner/model-usage",
]);

const ALLOWED_PATH_PREFIXES = [
  "api/v1/trial/",
  "api/v1/drawing-analysis-tasks/",
  "api/v1/drawing-analysis-reports/",
];

const REQUEST_HEADERS_TO_DROP = new Set([
  "connection",
  "content-length",
  "host",
  "origin",
  "x-factory-owner-gateway",
]);

const RESPONSE_HEADERS_TO_DROP = new Set([
  "access-control-allow-credentials",
  "access-control-allow-headers",
  "access-control-allow-methods",
  "access-control-allow-origin",
  "connection",
  "content-length",
  "content-encoding",
  "transfer-encoding",
]);

type RouteContext = { params: Promise<{ path: string[] }> };

function isAllowedPath(path: string): boolean {
  return ALLOWED_EXACT_PATHS.has(path)
    || ALLOWED_PATH_PREFIXES.some((prefix) => path.startsWith(prefix));
}

function privateError(status: number, detail: string): Response {
  return Response.json(
    { detail },
    {
      status,
      headers: {
        "Cache-Control": "no-store",
      },
    },
  );
}

async function requestBody(request: NextRequest, path: string): Promise<BodyInit | undefined> {
  if (request.method === "GET" || request.method === "HEAD") return undefined;

  if (path !== "api/v1/owner-sessions") return request.arrayBuffer();

  const publicPassword = process.env.FACTORY_PUBLIC_OWNER_PASSWORD;
  const upstreamPassword = process.env.FACTORY_OWNER_UPSTREAM_PASSWORD;
  if (!publicPassword || !upstreamPassword) {
    throw new Error("Owner trial login is not configured.");
  }
  const submitted = await request.json() as { password?: unknown };
  if (submitted.password !== publicPassword) {
    throw new DOMException("Owner credentials are invalid.", "AuthenticationError");
  }
  return JSON.stringify({ password: upstreamPassword });
}

async function proxy(request: NextRequest, context: RouteContext): Promise<Response> {
  const { path: segments } = await context.params;
  const path = segments.join("/");
  if (!isAllowedPath(path)) return privateError(404, "Not found.");

  const upstreamBase = process.env.FACTORY_OWNER_UPSTREAM_URL?.replace(/\/+$/u, "");
  const gatewayToken = process.env.FACTORY_OWNER_UPSTREAM_TOKEN;
  if (!upstreamBase || !gatewayToken) {
    return privateError(503, "老板后台的试用接口尚未连接。");
  }

  const incomingUrl = new URL(request.url);
  const upstreamUrl = new URL(`${upstreamBase}/${path}`);
  upstreamUrl.search = incomingUrl.search;

  const headers = new Headers(request.headers);
  for (const name of REQUEST_HEADERS_TO_DROP) headers.delete(name);
  headers.set("X-Factory-Owner-Gateway", gatewayToken);
  headers.set("Accept-Encoding", "identity");

  let body: BodyInit | undefined;
  try {
    body = await requestBody(request, path);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AuthenticationError") {
      return privateError(401, error.message);
    }
    return privateError(503, "老板后台的试用登录尚未配置。");
  }

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl, {
      method: request.method,
      headers,
      body,
      redirect: "manual",
    });
  } catch {
    return privateError(502, "暂时无法连接询单服务，请稍后重试。");
  }

  const responseHeaders = new Headers(upstream.headers);
  for (const name of RESPONSE_HEADERS_TO_DROP) responseHeaders.delete(name);
  responseHeaders.set("Cache-Control", "no-store");
  return new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;


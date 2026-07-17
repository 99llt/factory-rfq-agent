import type {
  DailyUsageSummary,
  ModelCallStatus,
  ModelOperation,
  ModelUsageSummary,
  OperationUsageSummary,
  TokenUsageSummary,
  UsageCall,
  UsageGateway,
  UsageTotals,
} from "./usage-contracts";

const DEFAULT_API_BASE = "http://127.0.0.1:8000";
type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

interface BackendTotals {
  call_count: number;
  failed_calls: number;
  unknown_usage_calls: number;
  unknown_input_calls: number;
  unknown_output_calls: number;
  unknown_text_input_calls: number;
  unknown_image_calls: number;
  unknown_cached_input_calls: number;
  unknown_reasoning_calls: number;
  input_tokens: number;
  output_tokens: number;
  text_input_tokens: number;
  image_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
}

interface BackendSummary {
  generated_at: string;
  since: string;
  window_days: number;
  totals: BackendTotals;
  by_operation: Array<{ operation: ModelOperation; totals: BackendTotals }>;
  by_model: Array<{ provider: string; model_id: string; totals: BackendTotals }>;
  daily: Array<{ day: string; totals: BackendTotals }>;
  recent_calls: Array<{
    id: string;
    occurred_at: string;
    operation: ModelOperation;
    provider: string;
    model_id: string;
    status: ModelCallStatus;
    input_tokens: number | null;
    output_tokens: number | null;
    text_input_tokens: number | null;
    image_tokens: number | null;
    cached_input_tokens: number | null;
    reasoning_tokens: number | null;
    total_tokens: number | null;
    usage_reported: boolean;
    correlation_ref: string | null;
  }>;
}

export interface UsageGatewayOptions {
  baseUrl?: string;
  fetch?: Fetch;
}

export class UsageApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "UsageApiError";
  }
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/u, "");
}

async function errorFrom(response: Response): Promise<UsageApiError> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body && typeof body.detail === "string") {
      return new UsageApiError(body.detail, response.status);
    }
  } catch {
    // Preserve status when an upstream proxy returns non-JSON.
  }
  return new UsageApiError(`用量服务请求失败（HTTP ${response.status}）`, response.status);
}

async function request<T>(fetcher: Fetch, url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetcher(url, { cache: "no-store", ...init });
  } catch (cause) {
    const detail = cause instanceof Error ? `：${cause.message}` : "";
    throw new UsageApiError(`无法连接询单后台${detail}`, 0);
  }
  if (!response.ok) throw await errorFrom(response);
  try {
    return await response.json() as T;
  } catch {
    throw new UsageApiError("用量服务返回了无法识别的数据。", 502);
  }
}

function count(value: number): number {
  return Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function nullableCount(value: number | null): number | null {
  return value === null ? null : count(value);
}

function totals(value: BackendTotals): UsageTotals {
  return {
    callCount: count(value.call_count),
    failedCalls: count(value.failed_calls),
    unknownUsageCalls: count(value.unknown_usage_calls),
    unknownInputCalls: count(value.unknown_input_calls),
    unknownOutputCalls: count(value.unknown_output_calls),
    unknownTextInputCalls: count(value.unknown_text_input_calls),
    unknownImageCalls: count(value.unknown_image_calls),
    unknownCachedInputCalls: count(value.unknown_cached_input_calls),
    unknownReasoningCalls: count(value.unknown_reasoning_calls),
    inputTokens: count(value.input_tokens),
    outputTokens: count(value.output_tokens),
    textInputTokens: count(value.text_input_tokens),
    imageTokens: count(value.image_tokens),
    cachedInputTokens: count(value.cached_input_tokens),
    reasoningTokens: count(value.reasoning_tokens),
    totalTokens: count(value.total_tokens),
  };
}

function operation(value: BackendSummary["by_operation"][number]): OperationUsageSummary {
  return { operation: value.operation, totals: totals(value.totals) };
}

function model(value: BackendSummary["by_model"][number]): ModelUsageSummary {
  return { provider: value.provider, modelId: value.model_id, totals: totals(value.totals) };
}

function daily(value: BackendSummary["daily"][number]): DailyUsageSummary {
  return { day: value.day, totals: totals(value.totals) };
}

function call(value: BackendSummary["recent_calls"][number]): UsageCall {
  return {
    id: value.id,
    occurredAt: value.occurred_at,
    operation: value.operation,
    provider: value.provider,
    modelId: value.model_id,
    status: value.status,
    inputTokens: nullableCount(value.input_tokens),
    outputTokens: nullableCount(value.output_tokens),
    textInputTokens: nullableCount(value.text_input_tokens),
    imageTokens: nullableCount(value.image_tokens),
    cachedInputTokens: nullableCount(value.cached_input_tokens),
    reasoningTokens: nullableCount(value.reasoning_tokens),
    totalTokens: nullableCount(value.total_tokens),
    usageReported: value.usage_reported === true,
    correlationRef: typeof value.correlation_ref === "string" ? value.correlation_ref : null,
  };
}

function summary(value: BackendSummary): TokenUsageSummary {
  return {
    generatedAt: value.generated_at,
    since: value.since,
    windowDays: count(value.window_days),
    totals: totals(value.totals),
    byOperation: value.by_operation.map(operation),
    byModel: value.by_model.map(model),
    daily: value.daily.map(daily),
    recentCalls: value.recent_calls.map(call),
  };
}

export function createUsageGateway(options: UsageGatewayOptions = {}): UsageGateway {
  const base = normalizeBaseUrl(options.baseUrl ?? DEFAULT_API_BASE);
  const fetcher = options.fetch ?? globalThis.fetch.bind(globalThis);
  return {
    async login(password) {
      const response = await request<{ access_token: string }>(
        fetcher,
        `${base}/api/v1/owner-sessions`,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ password }),
        },
      );
      if (!response.access_token) throw new UsageApiError("老板会话返回缺少访问令牌。", 502);
      return response.access_token;
    },
    async summary(token, days) {
      const raw = await request<BackendSummary>(
        fetcher,
        `${base}/api/v1/owner/model-usage?days=${encodeURIComponent(String(days))}`,
        { headers: { Authorization: `Bearer ${token}` } },
      );
      return summary(raw);
    },
  };
}

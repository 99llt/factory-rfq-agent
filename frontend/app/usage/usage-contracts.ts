export type ModelOperation =
  | "inquiry_text"
  | "drawing_vision"
  | "part_summary"
  | "professional_reasoning";

export type ModelCallStatus = "succeeded" | "failed";

export interface UsageTotals {
  callCount: number;
  failedCalls: number;
  unknownUsageCalls: number;
  unknownInputCalls: number;
  unknownOutputCalls: number;
  unknownTextInputCalls: number;
  unknownImageCalls: number;
  unknownCachedInputCalls: number;
  unknownReasoningCalls: number;
  inputTokens: number;
  outputTokens: number;
  textInputTokens: number;
  imageTokens: number;
  cachedInputTokens: number;
  reasoningTokens: number;
  totalTokens: number;
}

export interface OperationUsageSummary {
  operation: ModelOperation;
  totals: UsageTotals;
}

export interface ModelUsageSummary {
  provider: string;
  modelId: string;
  totals: UsageTotals;
}

export interface DailyUsageSummary {
  day: string;
  totals: UsageTotals;
}

export interface UsageCall {
  id: string;
  occurredAt: string;
  operation: ModelOperation;
  provider: string;
  modelId: string;
  status: ModelCallStatus;
  inputTokens: number | null;
  outputTokens: number | null;
  textInputTokens: number | null;
  imageTokens: number | null;
  cachedInputTokens: number | null;
  reasoningTokens: number | null;
  totalTokens: number | null;
  usageReported: boolean;
  correlationRef: string | null;
}

export interface TokenUsageSummary {
  generatedAt: string;
  since: string;
  windowDays: number;
  totals: UsageTotals;
  byOperation: OperationUsageSummary[];
  byModel: ModelUsageSummary[];
  daily: DailyUsageSummary[];
  recentCalls: UsageCall[];
}

export interface UsageGateway {
  login(password: string): Promise<string>;
  summary(token: string, days: number): Promise<TokenUsageSummary>;
}

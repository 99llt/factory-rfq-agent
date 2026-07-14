import type {
  AgentRun,
  CandidateRequirement,
  EvidenceReference,
  NodeObservation,
  OwnerSession,
  OwnerTask,
  ReplayComparison,
  RequirementEvidence,
  RequirementField,
  ResponseEvaluation,
  TrialConsoleGateway,
  TrialInquiry,
  TrialMessage,
  TrialSnapshot,
} from "./trial-contracts";

export const backendCapabilities = {
  health: "ready",
  getInquiry: "ready",
  inquiryCommands: "ready",
  uploadInquiryAttachment: "ready",
  trialWorkspace: "ready",
  listInquiries: "planned",
  listWorkItems: "planned",
  knowledgeDocuments: "planned",
  factoryCatalog: "planned",
} as const;

const DEFAULT_API_BASE = "http://127.0.0.1:8000";
const configuredApiBase = process.env.NEXT_PUBLIC_FACTORY_API_URL ?? DEFAULT_API_BASE;

type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export interface GatewayOptions {
  baseUrl?: string;
  fetch?: Fetch;
  pollIntervalMs?: number;
  pollTimeoutMs?: number;
}

interface BackendOwnerSession {
  access_token: string;
  token_type: string;
  owner_name?: string;
}

interface BackendRequirementEvidence {
  message_id: string;
  quote: string;
  received_at: string;
}

interface BackendCandidateRequirement {
  id: string;
  field: string;
  value: string;
  status: CandidateRequirement["status"];
  confidence: number | null;
  version: number;
  conflicting_values: string[];
  evidence: BackendRequirementEvidence[];
}

interface BackendTrialMessage {
  id: string;
  sender: TrialMessage["sender"];
  body: string;
  sent_at: string;
  agent_run_id: string | null;
  evaluation: ResponseEvaluation | null;
}

interface BackendTrialInquiry {
  id: string;
  conversation_id: string;
  customer_label: string;
  version: number;
  clarification_attempts: number;
  missing_fields: string[];
  messages: BackendTrialMessage[];
  candidates: BackendCandidateRequirement[];
}

interface BackendOwnerTask {
  id: string;
  kind: OwnerTask["kind"];
  title: string;
  reason: string;
  created_at: string;
  state: OwnerTask["state"];
  evidence_summary: string;
}

interface BackendEvidenceReference {
  label: string;
  reference: string;
  excerpt: string | null;
}

interface BackendNodeObservation {
  id: string;
  sequence: number;
  node_name: string;
  node_label: string;
  business_summary: string;
  input_summary: string;
  output_summary: string;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  model: string | null;
  tool_name: string | null;
  error_code: string | null;
  error_message: string | null;
  evidence: BackendEvidenceReference[];
}

interface BackendAgentRun {
  id: string;
  status: AgentRun["status"];
  action_label: string;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  versions: {
    model: string;
    prompt: string;
    skills: string;
    rules: string;
    code: string;
  };
  nodes: BackendNodeObservation[];
}

interface BackendTrialSnapshot {
  inquiry: BackendTrialInquiry | null;
  owner_tasks: BackendOwnerTask[];
  runs: BackendAgentRun[];
  metrics: {
    extraction_accuracy: number | null;
    duplicate_question_rate: number | null;
    missed_handoff_rate: number | null;
    p95_latency_ms: number | null;
    estimated_cost_cny: number;
  };
  worker_state: TrialSnapshot["workerState"];
}

interface BackendReplayComparison {
  baseline_version: string;
  replay_version: string;
  dimensions: Array<{
    label: string;
    baseline: string;
    current: string;
    outcome: "improved" | "same" | "regressed";
  }>;
}

interface BackendReplayResult {
  snapshot: BackendTrialSnapshot;
  comparison: BackendReplayComparison;
}

export class FactoryApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "FactoryApiError";
  }
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/, "");
}

function detailMessage(value: unknown): string | null {
  if (typeof value === "string" && value.trim()) return value;
  if (Array.isArray(value)) {
    const messages = value
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item && typeof item.msg === "string") {
          return item.msg;
        }
        return null;
      })
      .filter((item): item is string => item !== null);
    return messages.length ? messages.join("；") : null;
  }
  if (value && typeof value === "object" && "message" in value && typeof value.message === "string") {
    return value.message;
  }
  return null;
}

async function responseError(response: Response): Promise<FactoryApiError> {
  let message: string | null = null;
  try {
    const payload: unknown = await response.json();
    if (payload && typeof payload === "object") {
      if ("detail" in payload) message = detailMessage(payload.detail);
      if (!message && "message" in payload) message = detailMessage(payload.message);
    }
  } catch {
    // An upstream proxy can return an empty or non-JSON body. The status remains useful.
  }
  return new FactoryApiError(message ?? `服务端请求失败（HTTP ${response.status}）`, response.status);
}

async function requestJson<T>(fetcher: Fetch, url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetcher(url, { cache: "no-store", ...init });
  } catch (error) {
    const message = error instanceof Error && error.message
      ? `无法连接询单服务：${error.message}`
      : "无法连接询单服务。";
    throw new FactoryApiError(message, 0);
  }
  if (!response.ok) throw await responseError(response);
  try {
    return (await response.json()) as T;
  } catch {
    throw new FactoryApiError("询单服务返回了无法识别的数据。", 502);
  }
}

function requirementField(value: string): RequirementField {
  if (value === "part_name_or_use" || value === "part_or_use") return "part_or_use";
  if (value === "requested_delivery_date" || value === "delivery") return "delivery";
  if (
    value === "material"
    || value === "quantity"
    || value === "tolerance"
    || value === "surface_treatment"
  ) {
    return value;
  }
  throw new FactoryApiError(`询单服务返回了未知要求字段：${value}`, 502);
}

function backendRequirementField(value: RequirementField): string {
  if (value === "part_or_use") return "part_name_or_use";
  if (value === "delivery") return "requested_delivery_date";
  return value;
}

function mapEvidence(value: BackendRequirementEvidence): RequirementEvidence {
  return {
    messageId: value.message_id,
    quote: value.quote,
    receivedAt: value.received_at,
  };
}

function mapCandidate(value: BackendCandidateRequirement): CandidateRequirement {
  return {
    id: value.id,
    field: requirementField(value.field),
    value: value.value,
    status: value.status,
    confidence: value.confidence,
    version: value.version,
    conflictingValues: value.conflicting_values,
    evidence: value.evidence.map(mapEvidence),
  };
}

function mapMessage(value: BackendTrialMessage): TrialMessage {
  return {
    id: value.id,
    sender: value.sender,
    body: value.body,
    sentAt: value.sent_at,
    agentRunId: value.agent_run_id,
    evaluation: value.evaluation,
  };
}

function mapInquiry(value: BackendTrialInquiry): TrialInquiry {
  return {
    id: value.id,
    conversationId: value.conversation_id,
    customerLabel: value.customer_label,
    version: value.version,
    clarificationAttempts: value.clarification_attempts,
    missingFields: value.missing_fields.map(requirementField),
    messages: value.messages.map(mapMessage),
    candidates: value.candidates.map(mapCandidate),
  };
}

function mapOwnerTask(value: BackendOwnerTask): OwnerTask {
  return {
    id: value.id,
    kind: value.kind,
    title: value.title,
    reason: value.reason,
    createdAt: value.created_at,
    state: value.state,
    evidenceSummary: value.evidence_summary,
  };
}

function mapEvidenceReference(value: BackendEvidenceReference): EvidenceReference {
  return {
    label: value.label,
    reference: value.reference,
    excerpt: value.excerpt,
  };
}

function mapNode(value: BackendNodeObservation): NodeObservation {
  return {
    id: value.id,
    sequence: value.sequence,
    nodeName: value.node_name,
    nodeLabel: value.node_label,
    businessSummary: value.business_summary,
    inputSummary: value.input_summary,
    outputSummary: value.output_summary,
    durationMs: value.duration_ms,
    inputTokens: value.input_tokens,
    outputTokens: value.output_tokens,
    model: value.model,
    toolName: value.tool_name,
    errorCode: value.error_code,
    errorMessage: value.error_message,
    evidence: value.evidence.map(mapEvidenceReference),
  };
}

function mapRun(value: BackendAgentRun): AgentRun {
  return {
    id: value.id,
    status: value.status,
    actionLabel: value.action_label,
    durationMs: value.duration_ms,
    inputTokens: value.input_tokens,
    outputTokens: value.output_tokens,
    versions: value.versions,
    nodes: value.nodes.map(mapNode),
  };
}

export function mapTrialSnapshot(value: BackendTrialSnapshot): TrialSnapshot {
  return {
    inquiry: value.inquiry ? mapInquiry(value.inquiry) : null,
    ownerTasks: value.owner_tasks.map(mapOwnerTask),
    runs: value.runs.map(mapRun),
    metrics: {
      extractionAccuracy: value.metrics.extraction_accuracy,
      duplicateQuestionRate: value.metrics.duplicate_question_rate,
      missedHandoffRate: value.metrics.missed_handoff_rate,
      p95LatencyMs: value.metrics.p95_latency_ms,
      estimatedCostCny: value.metrics.estimated_cost_cny,
    },
    workerState: value.worker_state,
  };
}

function mapReplayComparison(value: BackendReplayComparison): ReplayComparison {
  return {
    baselineVersion: value.baseline_version,
    replayVersion: value.replay_version,
    dimensions: value.dimensions,
  };
}

function authHeaders(token: string): Record<string, string> {
  return {
    Accept: "application/json",
    Authorization: `Bearer ${token}`,
  };
}

function commandHeaders(token: string, commandId: string): Record<string, string> {
  return {
    ...authHeaders(token),
    "Content-Type": "application/json",
    "Idempotency-Key": commandId,
  };
}

function jsonBody(value: unknown): string {
  return JSON.stringify(value);
}

export function createTrialConsoleGateway(options: GatewayOptions = {}): TrialConsoleGateway {
  const baseUrl = normalizeBaseUrl(options.baseUrl ?? configuredApiBase);
  const fetcher: Fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const pollIntervalMs = Math.max(1, options.pollIntervalMs ?? 3_000);
  const pollTimeoutMs = Math.max(pollIntervalMs, options.pollTimeoutMs ?? 60_000);
  const trialUrl = (path: string) => `${baseUrl}/api/v1/trial${path}`;
  let latestSnapshot: TrialSnapshot | null = null;
  const loadWorkspace = async (token: string): Promise<TrialSnapshot> => {
    const snapshot = await requestJson<BackendTrialSnapshot>(fetcher, trialUrl("/workspace"), {
      headers: authHeaders(token),
    });
    latestSnapshot = mapTrialSnapshot(snapshot);
    return latestSnapshot;
  };
  const mutation = async (
    path: string,
    token: string,
    commandId: string,
    body: unknown,
  ): Promise<TrialSnapshot> => {
    const snapshot = await requestJson<BackendTrialSnapshot>(fetcher, trialUrl(path), {
      method: "POST",
      headers: commandHeaders(token, commandId),
      body: jsonBody(body),
    });
    latestSnapshot = mapTrialSnapshot(snapshot);
    return latestSnapshot;
  };

  const waitForWorker = (
    token: string,
    beforeRunIds: ReadonlySet<string>,
    initial: TrialSnapshot,
  ): Promise<TrialSnapshot> => {
    const isTerminal = (snapshot: TrialSnapshot) => snapshot.runs.some(
      (run) => !beforeRunIds.has(run.id) && (run.status === "completed" || run.status === "failed"),
    );
    if (isTerminal(initial)) return Promise.resolve(initial);

    return new Promise((resolve, reject) => {
      const startedAt = Date.now();
      let polling = false;
      const timer = globalThis.setInterval(() => {
        if (polling) return;
        polling = true;
        void loadWorkspace(token)
          .then((snapshot) => {
            if (isTerminal(snapshot) || Date.now() - startedAt >= pollTimeoutMs) {
              globalThis.clearInterval(timer);
              resolve(snapshot);
            }
          })
          .catch((error: unknown) => {
            globalThis.clearInterval(timer);
            reject(error);
          })
          .finally(() => {
            polling = false;
          });
      }, pollIntervalMs);
    });
  };

  return {
    async authenticate(input): Promise<OwnerSession> {
      const session = await requestJson<BackendOwnerSession>(
        fetcher,
        `${baseUrl}/api/v1/owner-sessions`,
        {
          method: "POST",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: jsonBody({ password: input.password }),
        },
      );
      return { accessToken: session.access_token, ownerName: session.owner_name ?? "老板" };
    },

    async loadWorkspace(token): Promise<TrialSnapshot> {
      return loadWorkspace(token);
    },

    async sendCustomerMessage(token, input) {
      const beforeRunIds = new Set(latestSnapshot?.runs.map((run) => run.id) ?? []);
      const snapshot = await mutation("/messages", token, input.commandId, {
        conversation_id: input.conversationId,
        body: input.body,
      });
      return waitForWorker(token, beforeRunIds, snapshot);
    },

    confirmCandidate(token, input) {
      return mutation(
        `/candidates/${encodeURIComponent(input.candidateId)}/confirm`,
        token,
        input.commandId,
        { inquiry_id: input.inquiryId, expected_version: input.expectedVersion },
      );
    },

    submitManualQuote(token, input) {
      return mutation("/quotes/manual", token, input.commandId, {
        inquiry_id: input.inquiryId,
        expected_version: input.expectedVersion,
        amount: input.amount,
        currency: input.currency,
        valid_days: input.validDays,
        note: input.note,
      });
    },

    approveQuote(token, input) {
      return mutation(
        `/quote-reviews/${encodeURIComponent(input.taskId)}/approve`,
        token,
        input.commandId,
        {
          inquiry_id: input.inquiryId,
          expected_version: input.expectedVersion,
          note: input.note,
        },
      );
    },

    confirmCustomerAcceptance(token, input) {
      return mutation(
        `/customer-acceptances/${encodeURIComponent(input.taskId)}/confirm`,
        token,
        input.commandId,
        { inquiry_id: input.inquiryId, expected_version: input.expectedVersion },
      );
    },

    approveProduction(token, input) {
      return mutation(
        `/production-reviews/${encodeURIComponent(input.taskId)}/approve`,
        token,
        input.commandId,
        {
          inquiry_id: input.inquiryId,
          expected_version: input.expectedVersion,
          note: input.note,
        },
      );
    },

    evaluateResponse(token, input) {
      return mutation("/evaluations", token, input.commandId, {
        run_id: input.runId,
        verdict: input.verdict,
        expected_action: input.expectedAction,
        expected_fields: input.expectedFields.map(backendRequirementField),
        expected_candidates: input.expectedCandidates.map((candidate) => [
          backendRequirementField(candidate.field),
          candidate.value,
        ]),
        issue_tags: input.issueTags,
        note: input.note,
      });
    },

    async replayRun(token, input) {
      const result = await requestJson<BackendReplayResult>(fetcher, trialUrl("/replays"), {
        method: "POST",
        headers: commandHeaders(token, input.commandId),
        body: jsonBody({
          run_id: input.runId,
          mode: input.mode,
          target_version: input.targetVersion,
        }),
      });
      return {
        snapshot: mapTrialSnapshot(result.snapshot),
        comparison: mapReplayComparison(result.comparison),
      };
    },
  };
}

export const trialConsoleGateway = createTrialConsoleGateway();

export async function fetchInquiry(inquiryId: string, bearerToken: string): Promise<unknown> {
  return requestJson<unknown>(
    (input, init) => globalThis.fetch(input, init),
    `${normalizeBaseUrl(configuredApiBase)}/api/v1/inquiries/${encodeURIComponent(inquiryId)}`,
    { headers: authHeaders(bearerToken) },
  );
}

export async function checkBackendHealth(): Promise<boolean> {
  try {
    const response = await globalThis.fetch(`${normalizeBaseUrl(configuredApiBase)}/health`, {
      cache: "no-store",
    });
    return response.ok;
  } catch {
    return false;
  }
}

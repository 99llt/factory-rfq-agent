import type {
  KnowledgeAnswer,
  KnowledgeDocument,
  KnowledgeGateway,
  KnowledgeReview,
  KnowledgeUploadInput,
  SourceLocator,
  StructuredFact,
} from "./knowledge-contracts";

const DEFAULT_API_BASE = "http://127.0.0.1:8000";
const configuredApiBase = process.env.NEXT_PUBLIC_FACTORY_API_URL ?? DEFAULT_API_BASE;
type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export interface KnowledgeGatewayOptions {
  baseUrl?: string;
  fetch?: Fetch;
}

export class KnowledgeApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly currentConflictRecordId: string | null = null,
    readonly candidateId: string | null = null,
  ) {
    super(message);
    this.name = "KnowledgeApiError";
  }
}

interface BackendDocument {
  id: string;
  title: string;
  category: KnowledgeDocument["category"];
  notes: string;
  version: number;
  status: KnowledgeDocument["status"];
  filename: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
  cloud_ai_allowed: boolean;
  active_version: number | null;
  created_at: string;
  updated_at: string;
  fine_categories: string[];
  chunk_count: number;
  structured_fact_count: number;
  warnings: string[];
  embedding_model: string | null;
  embedding_dimensions: number | null;
  factory_generic_confirmed: boolean;
  published_at: string | null;
}

interface BackendSource {
  page?: number;
  sheet?: string;
  cell_range?: string;
  section?: string;
  line_start?: number;
  line_end?: number;
}

interface BackendReview {
  document: BackendDocument;
  chunks: Array<{
    id: string;
    content: string;
    source: BackendSource;
    review_status: string;
    reviewed_content: string | null;
    review_action: "accept" | "ignore" | null;
    reviewed_at: string | null;
  }>;
  structured_facts: Array<{
    id: string;
    record_type: StructuredFact["recordType"];
    record_key: string;
    payload: Record<string, unknown>;
    source: BackendSource;
    confidence: number;
    review_status: string;
    conflict_record_id: string | null;
    reviewed_payload: Record<string, unknown> | null;
    reviewed_record_key: string | null;
    review_action: StructuredFact["reviewAction"];
    reviewed_at: string | null;
  }>;
}

interface BackendAnswer {
  answer: string;
  refused: boolean;
  citations: Array<{
    chunk_id: string;
    document_id: string;
    document_title: string;
    document_version: number;
    source: BackendSource;
    similarity: number;
  }>;
}

function source(value: BackendSource): SourceLocator {
  return {
    page: value.page,
    sheet: value.sheet,
    cellRange: value.cell_range,
    section: value.section,
    lineStart: value.line_start,
    lineEnd: value.line_end,
  };
}

function document(value: BackendDocument): KnowledgeDocument {
  return {
    id: value.id,
    title: value.title,
    category: value.category,
    notes: value.notes,
    version: value.version,
    status: value.status,
    filename: value.filename,
    mediaType: value.media_type,
    sizeBytes: value.size_bytes,
    sha256: value.sha256,
    cloudAiAllowed: value.cloud_ai_allowed,
    activeVersion: value.active_version,
    createdAt: value.created_at,
    updatedAt: value.updated_at,
    fineCategories: value.fine_categories,
    chunkCount: value.chunk_count,
    structuredFactCount: value.structured_fact_count,
    warnings: value.warnings,
    embeddingModel: value.embedding_model,
    embeddingDimensions: value.embedding_dimensions,
    factoryGenericConfirmed: value.factory_generic_confirmed,
    publishedAt: value.published_at,
  };
}

function review(value: BackendReview): KnowledgeReview {
  return {
    document: document(value.document),
    chunks: value.chunks.map((chunk) => ({
      id: chunk.id,
      content: chunk.content,
      source: source(chunk.source),
      reviewStatus: chunk.review_status,
      reviewedContent: chunk.reviewed_content,
      reviewAction: chunk.review_action,
      reviewedAt: chunk.reviewed_at,
    })),
    structuredFacts: value.structured_facts.map((fact) => ({
      id: fact.id,
      recordType: fact.record_type,
      recordKey: fact.record_key,
      payload: fact.payload,
      source: source(fact.source),
      confidence: fact.confidence,
      reviewStatus: fact.review_status,
      conflictRecordId: fact.conflict_record_id,
      reviewedPayload: fact.reviewed_payload,
      reviewedRecordKey: fact.reviewed_record_key,
      reviewAction: fact.review_action,
      reviewedAt: fact.reviewed_at,
    })),
  };
}

function answer(value: BackendAnswer): KnowledgeAnswer {
  return {
    answer: value.answer,
    refused: value.refused,
    citations: value.citations.map((citation) => ({
      chunkId: citation.chunk_id,
      documentId: citation.document_id,
      documentTitle: citation.document_title,
      documentVersion: citation.document_version,
      source: source(citation.source),
      similarity: citation.similarity,
    })),
  };
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/u, "");
}

async function apiError(response: Response): Promise<KnowledgeApiError> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body) {
      const detail = body.detail;
      if (typeof detail === "string") return new KnowledgeApiError(detail, response.status);
      if (detail && typeof detail === "object") {
        const message = "message" in detail && typeof detail.message === "string"
          ? detail.message
          : `知识服务请求失败（HTTP ${response.status}）`;
        const conflictId = "current_conflict_record_id" in detail
          && typeof detail.current_conflict_record_id === "string"
          ? detail.current_conflict_record_id
          : null;
        const candidateId = "candidate_id" in detail && typeof detail.candidate_id === "string"
          ? detail.candidate_id
          : null;
        return new KnowledgeApiError(message, response.status, conflictId, candidateId);
      }
    }
  } catch {
    // Preserve the HTTP status when an upstream proxy does not return JSON.
  }
  return new KnowledgeApiError(`知识服务请求失败（HTTP ${response.status}）`, response.status);
}

async function request<T>(fetcher: Fetch, url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetcher(url, { cache: "no-store", ...init });
  } catch (error) {
    const reason = error instanceof Error ? `：${error.message}` : "";
    throw new KnowledgeApiError(`无法连接本地知识服务${reason}`, 0);
  }
  if (!response.ok) throw await apiError(response);
  try {
    return await response.json() as T;
  } catch {
    throw new KnowledgeApiError("知识服务返回了无法识别的数据。", 502);
  }
}

function uploadForm(input: Pick<KnowledgeUploadInput, "file" | "notes" | "cloudAiAllowed">): FormData {
  const form = new FormData();
  form.append("file", input.file);
  form.append("notes", input.notes);
  form.append("cloud_ai_allowed", String(input.cloudAiAllowed));
  return form;
}

export function createKnowledgeGateway(options: KnowledgeGatewayOptions = {}): KnowledgeGateway {
  const base = normalizeBaseUrl(options.baseUrl ?? configuredApiBase);
  const fetcher = options.fetch ?? globalThis.fetch.bind(globalThis);
  const documentsUrl = `${base}/api/v1/knowledge/documents`;
  const documentUrl = (documentId: string) => `${documentsUrl}/${encodeURIComponent(documentId)}`;

  return {
    async listDocuments() {
      return (await request<BackendDocument[]>(fetcher, documentsUrl, { method: "GET" })).map(document);
    },
    async getDocument(documentId) {
      return document(await request<BackendDocument>(fetcher, documentUrl(documentId)));
    },
    async uploadDocument(input) {
      const form = uploadForm(input);
      form.append("category", input.category);
      form.append("title", input.title);
      return document(await request<BackendDocument>(fetcher, documentsUrl, { method: "POST", body: form }));
    },
    async uploadVersion(documentId, input) {
      return document(await request<BackendDocument>(
        fetcher,
        `${documentUrl(documentId)}/versions`,
        { method: "POST", body: uploadForm(input) },
      ));
    },
    async getReview(documentId) {
      return review(await request<BackendReview>(fetcher, `${documentUrl(documentId)}/review`));
    },
    async publish(documentId, input) {
      const body = {
        decisions: input.decisions.map((decision) => ({
          candidate_id: decision.candidateId,
          action: decision.action,
          payload: decision.payload,
          conflict_record_id: decision.conflictRecordId,
        })),
        chunk_decisions: input.chunkDecisions.map((decision) => ({
          chunk_id: decision.chunkId,
          action: decision.action,
          content: decision.content,
        })),
        factory_generic_confirmed: input.factoryGenericConfirmed,
      };
      return document(await request<BackendDocument>(fetcher, `${documentUrl(documentId)}/publish`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      }));
    },
    async retry(documentId) {
      return document(await request<BackendDocument>(fetcher, `${documentUrl(documentId)}/retry`, { method: "POST" }));
    },
    async deactivate(documentId) {
      return document(await request<BackendDocument>(fetcher, `${documentUrl(documentId)}/deactivate`, { method: "POST" }));
    },
    async previewAnswer(question) {
      return answer(await request<BackendAnswer>(fetcher, `${base}/api/v1/knowledge/answers/preview`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question }),
      }));
    },
  };
}

export const knowledgeGateway = createKnowledgeGateway();

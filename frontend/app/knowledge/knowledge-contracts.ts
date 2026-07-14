export type KnowledgeCategory =
  | "process_technology"
  | "quality_standard"
  | "equipment_material"
  | "quoting_commercial"
  | "packaging_logistics"
  | "other";

export type KnowledgeDocumentStatus =
  | "queued"
  | "processing"
  | "review_required"
  | "published"
  | "rejected"
  | "failed"
  | "deactivated";

export type StructuredRecordType =
  | "material"
  | "material_price"
  | "machine"
  | "process_capability"
  | "quality_boundary";

export type CandidateDecisionAction = "accept" | "ignore" | "replace" | "keep_both";
export type ChunkDecisionAction = "accept" | "ignore";

export interface SourceLocator {
  page?: number;
  sheet?: string;
  cellRange?: string;
  section?: string;
  lineStart?: number;
  lineEnd?: number;
}

export interface KnowledgeDocument {
  id: string;
  title: string;
  category: KnowledgeCategory;
  notes: string;
  version: number;
  status: KnowledgeDocumentStatus;
  filename: string;
  mediaType: string;
  sizeBytes: number;
  sha256: string;
  cloudAiAllowed: boolean;
  activeVersion: number | null;
  createdAt: string;
  updatedAt: string;
  fineCategories: string[];
  chunkCount: number;
  structuredFactCount: number;
  warnings: string[];
  embeddingModel: string | null;
  embeddingDimensions: number | null;
  factoryGenericConfirmed: boolean;
  publishedAt: string | null;
}

export interface KnowledgeChunk {
  id: string;
  content: string;
  source: SourceLocator;
  reviewStatus: string;
  reviewedContent: string | null;
  reviewAction: ChunkDecisionAction | null;
  reviewedAt: string | null;
}

export interface StructuredFact {
  id: string;
  recordType: StructuredRecordType;
  recordKey: string;
  payload: Record<string, unknown>;
  source: SourceLocator;
  confidence: number;
  reviewStatus: string;
  conflictRecordId: string | null;
  reviewedPayload: Record<string, unknown> | null;
  reviewedRecordKey: string | null;
  reviewAction: CandidateDecisionAction | null;
  reviewedAt: string | null;
}

export interface KnowledgeReview {
  document: KnowledgeDocument;
  chunks: KnowledgeChunk[];
  structuredFacts: StructuredFact[];
}

export interface KnowledgeUploadInput {
  file: File;
  category: KnowledgeCategory;
  title: string;
  notes: string;
  cloudAiAllowed: boolean;
}

export interface KnowledgePublishInput {
  decisions: Array<{
    candidateId: string;
    action: CandidateDecisionAction;
    payload?: Record<string, unknown>;
    conflictRecordId?: string;
  }>;
  chunkDecisions: Array<{
    chunkId: string;
    action: ChunkDecisionAction;
    content?: string;
  }>;
  factoryGenericConfirmed: boolean;
}

export interface KnowledgeAnswer {
  answer: string;
  refused: boolean;
  citations: Array<{
    chunkId: string;
    documentId: string;
    documentTitle: string;
    documentVersion: number;
    source: SourceLocator;
    similarity: number;
  }>;
}

export interface KnowledgeGateway {
  listDocuments(): Promise<KnowledgeDocument[]>;
  getDocument(documentId: string): Promise<KnowledgeDocument>;
  uploadDocument(input: KnowledgeUploadInput): Promise<KnowledgeDocument>;
  uploadVersion(documentId: string, input: Pick<KnowledgeUploadInput, "file" | "notes" | "cloudAiAllowed">): Promise<KnowledgeDocument>;
  getReview(documentId: string): Promise<KnowledgeReview>;
  publish(documentId: string, input: KnowledgePublishInput): Promise<KnowledgeDocument>;
  retry(documentId: string): Promise<KnowledgeDocument>;
  deactivate(documentId: string): Promise<KnowledgeDocument>;
  previewAnswer(question: string): Promise<KnowledgeAnswer>;
}

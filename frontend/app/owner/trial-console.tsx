"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { drawingFactLabel, readableDrawingValue } from "../drawing-readable";
import type { UsageGateway } from "../usage/usage-contracts";
import { OwnerUsagePanel } from "./owner-usage";
import type {
  AgentRun,
  CandidateRequirement,
  DrawingAnalysis,
  DrawingAnalysisRevisionDetail,
  DrawingAnalysisRevisionSummary,
  DrawingDisposition,
  DrawingReviewDecision,
  DrawingReviewAcceptedCandidate,
  DrawingReviewDecisionInput,
  DrawingReviewDecisionAction,
  EvaluationMetrics,
  EvaluationVerdict,
  InquirySummary,
  ManufacturingAnalysis,
  OwnerQuoteIssue,
  OwnerQuoteWorkspace,
  OwnerSession,
  OwnerTask,
  PartSummary,
  QuoteCostLine,
  QuoteEstimate,
  ReplayComparison,
  RequirementField,
  StoredDrawingAnalysis,
  StoredDrawingReviewEvidence,
  StoredDrawingReviewItem,
  TrialConsoleGateway,
  TrialInquiry,
  TrialSnapshot,
  TrialView,
  UploadedAttachment,
} from "./trial-contracts";

export type * from "./trial-contracts";

const METRICS: EvaluationMetrics = { extractionAccuracy: null, duplicateQuestionRate: null, missedHandoffRate: null, p95LatencyMs: null, estimatedCostCny: 0 };
const EMPTY: TrialSnapshot = { inquiry: null, inquiries: [], selectedConversationId: null, ownerTasks: [], runs: [], metrics: METRICS, workerState: "offline" };
const FIELDS: Record<RequirementField, string> = { part_or_use: "零件名称或用途", material: "材料", quantity: "数量", process: "建议工艺", tolerance: "关键尺寸 / 公差", surface_treatment: "表面处理", delivery: "期望交期" };
const NAV: { key: TrialView; label: string }[] = [
  { key: "inquiry", label: "询单确认" },
  { key: "owner", label: "老板待办" },
  { key: "runs", label: "运行记录 / 评价重放" },
  { key: "usage", label: "Token 用量" },
];
const TAGS = [["wrong_extraction", "字段提取错误"], ["missed_conflict", "遗漏冲突"], ["repeated_question", "重复追问"], ["wrong_handoff", "转人工错误"], ["poor_wording", "回复不合适"]] as const;
const id = () => globalThis.crypto?.randomUUID?.() ?? `trial-${Date.now()}`;
const rate = (value: number | null) => value === null ? "—" : `${Math.round(value * 1000) / 10}%`;
const verdictText = (v: EvaluationVerdict) => v === "correct" ? "正确" : v === "partial" ? "部分正确" : "错误";
const DRAWING_DISPOSITIONS: Record<DrawingDisposition, string> = {
  analyzed: "已解析",
  review_required: "需要老板复核",
  unsupported: "格式暂不支持",
  failed: "解析失败",
};
const DRAWING_ISSUE_LABELS: Record<string, string> = {
  drawing_annotation_requires_visual_review: "图纸标注需要人工复核",
  possible_geometric_tolerance_graphics_require_visual_review: "可能存在形位公差图形，需要人工复核",
  drawing_requires_3d_model: "需要 3D 模型才能完整评估",
  drawing_unit_not_declared: "图纸未声明单位",
  drawing_technical_status_uncertain: "图纸技术状态不确定",
  drawing_fact_conflict: "图纸信息存在冲突",
  drawing_fact_low_confidence: "关键图纸信息置信度较低，请确认后用于报价",
  drawing_fact_requires_review: "图纸识别结果需要确认",
  drawing_instruction_text_detected: "图纸含可疑指令文本（已拦截）",
  no_machining_facts_detected: "未识别到加工要求",
  critical_visual_recheck_inconclusive: "关键字段复查无结论",
  visual_analysis_budget_exceeded: "视觉分析超出调用预算",
  visual_analysis_failed: "视觉分析服务调用失败",
  visual_analysis_internal_error: "视觉分析内部错误",
  graphical_geometry_not_interpreted: "图形几何未解析（仅识别文字）",
  pdf_plain_text_fallback: "PDF 使用纯文本兜底提取",
  pdf_spatial_text_augmentation: "PDF 使用空间文本增强",
  pdf_document_metadata_augmentation: "使用文档元数据补充",
  pdf_ocr_augmentation: "使用 OCR 补充识别",
  pdf_pages_ocr_fallback: "整页 OCR 兜底识别",
  ocr_text_requires_owner_confirmation: "OCR 文字需老板确认",
  invalid_visual_candidate_rejected: "部分无效视觉候选已剔除",
  invalid_visual_instruction_region_rejected: "部分无效指令区域已剔除",
  unverified_visual_candidate: "视觉候选未经核验",
  critical_fact_not_vision_verified: "关键事实未获视觉核验",
  visual_cohort_not_promoted: "视觉模型版本未经晋级审核",
};
const DRAWING_REASON_LABELS: Record<string, string> = {
  coordination_budget_conservative_scope: "候选较多，系统采用保守判断，需要人工核对归属",
  canonical_values_equal: "规范化后候选值相同",
  canonical_value_scope_not_proven: "候选值相同，但尚未确认是否属于同一特征",
  field_allows_multiple_values: "这些要求可以同时存在",
  approved_process_compatibility: "这些表面处理工艺可以组合使用",
  same_field_scope_not_proven: "尚无法确定这些值是否属于同一特征",
  subjects_clearly_differ: "这些值来自不同特征",
  document_single_value_differs: "同一图纸中应唯一的信息出现了不同值",
  same_subject_values_are_incompatible: "同一特征出现了不能同时成立的值",
};
const drawingIssueLabel = (code: string) => DRAWING_ISSUE_LABELS[code] ?? "其他内部诊断";
const drawingReasonLabel = (code: string) => DRAWING_REASON_LABELS[code] ?? "系统无法确认该信息，需要结合图纸证据复核";

function DrawingIssueSection({ tone, title, codes }: { tone: "danger" | "warning"; title: string; codes: string[] }) {
  if (!codes.length) return null;
  const labels = codes.map(drawingIssueLabel);
  return <div className={`tc-drawing-codes ${tone}`}>
    <strong>{title} {codes.length} 项</strong>
    <span>{labels.slice(0, 2).join("、")}{codes.length > 2 ? " 等" : ""}</span>
    <details>
      <summary>全部说明与诊断码（维护和 AI 排查用）</summary>
      <ul>{codes.map((code, index) => <li key={`${code}:${index}`}><span>{drawingIssueLabel(code)}</span><code>{code}</code></li>)}</ul>
    </details>
  </div>;
}

type DrawingUploadStatus = "selected" | "uploading" | "ready" | "error";

interface DrawingUploadItem {
  key: string;
  file: File;
  status: DrawingUploadStatus;
  attachment: UploadedAttachment | null;
  error: string | null;
}

const drawingStatusText = (status: DrawingUploadStatus) => ({
  selected: "等待上传",
  uploading: "校验并上传中",
  ready: "已安全归档",
  error: "上传失败",
})[status];
const drawingDispositionTone = (value: DrawingDisposition) => value === "analyzed" ? "success" : value === "review_required" ? "warning" : "danger";
const fileKey = (file: File) => `${file.name}:${file.size}:${file.lastModified}:${file.type}`;
const formatFileSize = (bytes: number) => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
const MAX_DRAWINGS_PER_MESSAGE = 5;

interface RunEvaluationInput {
  verdict: EvaluationVerdict;
  expectedAction: string | null;
  expectedFields: RequirementField[];
  expectedCandidates: { field: RequirementField; value: string }[];
  issueTags: string[];
  note: string;
}

type DrawingReviewDecisionDraft = Omit<
  DrawingReviewDecisionInput,
  "commandId" | "messageId" | "reviewItemId" | "expectedAnalysisRevisionId"
>;
type DecideDrawingReview = (
  item: StoredDrawingReviewItem,
  decision: DrawingReviewDecisionDraft,
) => void;
type LoadDrawingEvidence = (
  messageId: string,
  analysisRevisionId: string,
  evidenceReference: string,
  mode: "crop" | "page",
) => Promise<Blob>;

export function createDrawingEvidenceBlobCache(loadEvidence: LoadDrawingEvidence) {
  const requests = new Map<string, Promise<Blob>>();
  const load: LoadDrawingEvidence = (...input) => {
    const key = JSON.stringify(input);
    const cached = requests.get(key);
    if (cached) return cached;
    const request = loadEvidence(...input);
    requests.set(key, request);
    void request.catch(() => {
      if (requests.get(key) === request) requests.delete(key);
    });
    return request;
  };
  return {
    load,
    clear() {
      requests.clear();
    },
  };
}

type LoadDrawingRevision = (
  messageId: string,
  analysisRevisionId: string,
) => Promise<DrawingAnalysisRevisionDetail>;
const ignoreHistoricalDrawingDecision: DecideDrawingReview = () => undefined;

export function acceptedCandidatesForDrawingReview(
  item: Pick<StoredDrawingReviewItem, "candidates">,
): DrawingReviewAcceptedCandidate[] {
  return item.candidates.map((candidate) => ({
    candidateId: candidate.id,
    subjectRef: candidate.subjectStatus === "confirmed" ? candidate.subjectRef ?? null : null,
    subjectLabel: candidate.subjectLabel ?? null,
  }));
}

export function createDrawingReviewSubmissionCoordinator(makeCommandId: () => string = id) {
  const reservations = new Map<string, { signature: string; commandId: string }>();
  let active: { itemKey: string; commandId: string } | null = null;
  return {
    begin(itemKey: string, decision: DrawingReviewDecisionDraft) {
      if (active !== null) return null;
      const clean = (value: string | null | undefined) => value?.trim() || null;
      const normalized: DrawingReviewDecisionDraft = {
        action: decision.action,
        candidateId: clean(decision.candidateId),
        ...(decision.acceptedCandidates ? {
          acceptedCandidates: decision.acceptedCandidates.map((candidate) => ({
            candidateId: candidate.candidateId.trim(),
            subjectRef: clean(candidate.subjectRef),
            subjectLabel: clean(candidate.subjectLabel),
          })),
        } : {}),
        manualValue: clean(decision.manualValue),
        subjectRef: clean(decision.subjectRef),
        note: decision.note?.trim() ?? "",
      };
      const signature = JSON.stringify(normalized);
      const previous = reservations.get(itemKey);
      const commandId = previous?.signature === signature ? previous.commandId : makeCommandId();
      reservations.set(itemKey, { signature, commandId });
      active = { itemKey, commandId };
      return { commandId, decision: normalized };
    },
    finish(itemKey: string, commandId: string, succeeded: boolean) {
      if (active?.itemKey !== itemKey || active.commandId !== commandId) return;
      active = null;
      if (succeeded && reservations.get(itemKey)?.commandId === commandId) {
        reservations.delete(itemKey);
      }
    },
  };
}

export function createWorkspaceWriteCoordinator() {
  let writeEpoch = 0;
  let nextOperationId = 0;
  let activeOperationId: number | null = null;
  return {
    get epoch() { return writeEpoch; },
    get inFlight() { return activeOperationId !== null; },
    begin() {
      writeEpoch += 1;
      nextOperationId += 1;
      activeOperationId = nextOperationId;
      return activeOperationId;
    },
    finish(operationId: number) {
      if (activeOperationId !== operationId) return false;
      writeEpoch += 1;
      activeOperationId = null;
      return true;
    },
  };
}

const drawingReviewBlocksQuoteNow = (item: StoredDrawingReviewItem) => (
  item.blocksQuote && (item.state === "open" || item.state === "unable_to_determine")
);

const LEGACY_MULTI_INSTANCE_DRAWING_FIELDS = new Set([
  "thread",
  "dimensional_tolerance",
  "geometric_tolerance",
  "surface_treatment",
]);

type WorkspaceRefreshTimer = ReturnType<typeof globalThis.setTimeout>;

interface WorkspaceAutoRefreshInput {
  gateway: Pick<TrialConsoleGateway, "loadWorkspace">;
  token: string;
  onSnapshot: (snapshot: TrialSnapshot) => void;
  onError: (error: unknown) => void;
  getConversationId?: () => string | null;
  getWriteEpoch?: () => number;
  isWriteInFlight?: () => boolean;
  intervalMs?: number;
  schedule?: (callback: () => void, delayMs: number) => WorkspaceRefreshTimer;
  cancel?: (timer: WorkspaceRefreshTimer) => void;
}

export function startWorkspaceAutoRefresh({
  gateway,
  token,
  onSnapshot,
  onError,
  getConversationId,
  getWriteEpoch,
  isWriteInFlight,
  intervalMs = 1_500,
  schedule = (callback, delayMs) => globalThis.setTimeout(callback, delayMs),
  cancel = (timer) => globalThis.clearTimeout(timer),
}: WorkspaceAutoRefreshInput): () => void {
  let active = true;
  let timer: WorkspaceRefreshTimer | null = null;
  const refresh = async () => {
    if (!active) return;
    const requestWriteEpoch = getWriteEpoch?.() ?? 0;
    try {
      const snapshot = await gateway.loadWorkspace(token, getConversationId?.());
      if (active && requestWriteEpoch === (getWriteEpoch?.() ?? 0) && !(isWriteInFlight?.() ?? false)) onSnapshot(snapshot);
    } catch (error) {
      if (active && requestWriteEpoch === (getWriteEpoch?.() ?? 0) && !(isWriteInFlight?.() ?? false)) onError(error);
    } finally {
      if (active) {
        timer = schedule(() => {
          timer = null;
          void refresh();
        }, intervalMs);
      }
    }
  };
  void refresh();
  return () => {
    active = false;
    if (timer !== null) cancel(timer);
    timer = null;
  };
}

function parseRequirementField(value: string): RequirementField {
  const normalized = value.trim();
  if (normalized === "part_name_or_use") return "part_or_use";
  if (normalized === "requested_delivery_date") return "delivery";
  if (Object.hasOwn(FIELDS, normalized)) return normalized as RequirementField;
  throw new Error(`未知要求字段：${normalized}`);
}

function parseExpectedFields(value: string): RequirementField[] {
  if (!value.trim()) return [];
  return [...new Set(value.split(/[,，\s]+/u).filter(Boolean).map(parseRequirementField))];
}

function parseExpectedCandidates(value: string): { field: RequirementField; value: string }[] {
  if (!value.trim()) return [];
  return value.split(/\r?\n/u).filter((line) => line.trim()).map((line) => {
    const separator = line.indexOf("=");
    if (separator <= 0 || !line.slice(separator + 1).trim()) {
      throw new Error(`候选值必须使用 field=value：${line}`);
    }
    return {
      field: parseRequirementField(line.slice(0, separator)),
      value: line.slice(separator + 1).trim(),
    };
  });
}

function Panel({ title, detail, children, aside, id: panelId }: { title: string; detail?: string; children: React.ReactNode; aside?: React.ReactNode; id?: string }) {
  return <section className="tc-panel" id={panelId}>
<header>
<div>
<h2>{title}</h2>{detail && <p>{detail}</p>}</div>{aside}</header>{children}</section>;
}
function Empty({ title, detail }: { title: string; detail: string }) { return <div className="tc-empty">
<b>○</b>
<strong>{title}</strong>
<span>{detail}</span>
</div> }
function Badge({ children, tone = "neutral" }: { children: React.ReactNode; tone?: string }) { return <span className={`tc-badge tc-${tone}`}>{children}</span> }
function ConfidenceMeter({ value }: { value: number }) {
  const pct = Math.round(value * 100);
  const tone = pct >= 90 ? "high" : pct >= 70 ? "mid" : "low";
  return <span className={`tc-confidence tc-${tone}`}><i><b style={{ width: `${pct}%` }} /></i>{pct}%</span>;
}

const formatActivityTime = (iso: string | null) => {
  if (!iso) return "";
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return "";
  const today = new Date();
  const sameDay = value.toDateString() === today.toDateString();
  return sameDay
    ? value.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })
    : value.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

function InquiryList({ inquiries, selectedId, busy, onSelect }: { inquiries: InquirySummary[]; selectedId: string | null; busy: boolean; onSelect: (conversationId: string | null) => void }) {
  if (!inquiries.length) return null;
  return <nav className="tc-inquiries" aria-label="询单列表">
    {inquiries.map((item) => {
      const active = item.conversationId === selectedId;
      return <button
        key={item.conversationId}
        className={`tc-inquiry${active ? " active" : ""}`}
        disabled={busy}
        title={active ? "点击取消固定，回到始终显示最新询单" : "点击固定查看该询单"}
        onClick={() => onSelect(active ? null : item.conversationId)}
      >
        <header>
          <strong>{item.customerLabel}</strong>
          <time>{formatActivityTime(item.lastActivityAt)}</time>
        </header>
        <small>{item.lastMessagePreview ?? "（还没有客户消息）"}</small>
        <span className="tc-inquiry-badges">
          {item.openTaskCount > 0 && <Badge tone="warning">待办 {item.openTaskCount}</Badge>}
          {item.unconfirmedCandidateCount > 0 && <Badge tone="neutral">待确认 {item.unconfirmedCandidateCount}</Badge>}
          {item.hasDrawingReview && <Badge tone="danger">图纸待复核</Badge>}
          {item.runCount === 0 && <Badge tone="neutral">排队中</Badge>}
        </span>
      </button>;
    })}
  </nav>;
}

function Login({ gateway, ready }: { gateway: TrialConsoleGateway; ready: (session: OwnerSession) => void }) {
  const [password, setPassword] = useState(""); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => { event.preventDefault(); setBusy(true); setError(""); try { ready(await gateway.authenticate({ password })); } catch (e) { setError(e instanceof Error ? e.message : "登录失败"); } finally { setBusy(false); } };
  return <div className="trial-console tc-login">
<style>{CSS}</style>
<form onSubmit={submit}>
<i>询</i>
<small>FACTORY RFQ · INTERNAL TRIAL</small>
<h1>询单 Agent 老板后台</h1>
<p>仅开放给固定老板。统一处理询单确认、待办、运行记录和模型用量。</p>
<label>老板访问密码<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
</label>{error && <em role="alert">{error}</em>}<button disabled={!password || busy}>{busy ? "正在验证…" : "进入老板后台"}</button>
<a href="/knowledge" style={{ display: "block", marginTop: 12, color: "#1f6b52", fontSize: 10, fontWeight: 800, textAlign: "center", textDecoration: "none" }}>进入 RAG 知识资料管理</a>
</form>
</div>;
}

export function DrawingAnalysisView({ analysis }: { analysis: DrawingAnalysis }) {
  return <div className="tc-drawing-result">
<div className="tc-drawing-result-head">
<Badge tone={drawingDispositionTone(analysis.disposition)}>{DRAWING_DISPOSITIONS[analysis.disposition]}</Badge>
<small>{analysis.disposition} · {analysis.pagesProcessed} 页 · {analysis.parserVersion}</small>
</div>
{analysis.requiresOwnerReview && <p className="tc-drawing-review">该结果只能作为候选信息，关键要求需要老板复核。</p>}
{analysis.facts.length > 0 ? <div className="tc-drawing-facts">{analysis.facts.map((fact, index) => <article key={`${fact.evidenceReference}:${fact.kind}:${index}`}>
<header><strong>{drawingFactLabel(fact.kind)}</strong><ConfidenceMeter value={fact.confidence} /></header>
<b>{readableDrawingValue(fact.kind, fact.value)}</b>
<small>第 {fact.page} 页{fact.requiresOwnerConfirmation ? " · 待老板确认" : ""}</small>
<details className="tc-drawing-evidence"><summary>查看原图文字和定位</summary>
{fact.normalizedBoundingBox && <small>图纸区域：{formatBoundingBox(fact.normalizedBoundingBox)}</small>}
<blockquote>{fact.evidenceText}</blockquote>
<code>{fact.evidenceReference}</code>
</details>
</article>)}</div> : <p className="tc-drawing-empty">没有提取出可安全展示的加工要求。</p>}
{analysis.blockerCodes.length > 0 && <DrawingIssueSection tone="danger" title="需要复核" codes={analysis.blockerCodes} />}
{analysis.warnings.length > 0 && <DrawingIssueSection tone="warning" title="处理提示" codes={analysis.warnings} />}
</div>;
}

function DrawingReviewItemsView({ analysis, busy, decide, loadEvidence, readOnly = false }: { analysis: StoredDrawingAnalysis; busy: boolean; decide: DecideDrawingReview; loadEvidence: LoadDrawingEvidence; readOnly?: boolean }) {
  const items = analysis.reviewItems;
  if (items.length === 0) return null;
  const blocking = items.filter(drawingReviewBlocksQuoteNow);
  const nonBlockingQuoteReviews = items.filter((item) => item.affectsQuote && !drawingReviewBlocksQuoteNow(item));
  const secondary = items.filter((item) => !item.affectsQuote);
  return <section className="tc-drawing-review-items">
<header><strong>图纸待复核</strong>{blocking.length > 0 ? <Badge tone="danger">报价前必须处理 · {blocking.length} 项</Badge> : <Badge tone="success">没有未处理的报价门禁</Badge>}</header>
<DrawingReviewGroups analysis={analysis} items={blocking} busy={busy} decide={decide} loadEvidence={loadEvidence} readOnly={readOnly} foldGroups />
<DrawingReviewGroups analysis={analysis} items={nonBlockingQuoteReviews} busy={busy} decide={decide} loadEvidence={loadEvidence} readOnly={readOnly} foldGroups />
{secondary.length > 0 && <details className="tc-drawing-review-secondary">
<summary><span><strong>其他识别记录 · {secondary.length} 项</strong><small>不影响当前报价，按需展开核对</small></span><Badge>低优先级</Badge></summary>
<div><DrawingReviewGroups analysis={analysis} items={secondary} busy={busy} decide={decide} loadEvidence={loadEvidence} readOnly={readOnly} foldGroups /></div>
</details>}
</section>;
}

function DrawingReviewGroups({ analysis, items, busy, decide, loadEvidence, readOnly, foldGroups }: { analysis: StoredDrawingAnalysis; items: StoredDrawingReviewItem[]; busy: boolean; decide: DecideDrawingReview; loadEvidence: LoadDrawingEvidence; readOnly: boolean; foldGroups: boolean }) {
  const groups = new Map<string, StoredDrawingReviewItem[]>();
  for (const item of items) {
    const key = `${item.state}\u001f${item.reviewType}\u001f${item.affectedField ?? "drawing"}\u001f${item.code}`;
    groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  return <>{[...groups.values()].map((group) => {
    const first = group[0];
    const occurrenceCount = group.reduce((total, item) => total + (item.occurrenceCount ?? 1), 0);
    const fieldLabel = first.affectedField ? drawingFactLabel(first.affectedField) : "图纸要求";
    const shouldFold = foldGroups && first.state !== "resolved" && first.reviewType !== "conflict" && occurrenceCount > 1;
    const cards = group.map((item) => <DrawingReviewItemCard analysis={analysis} item={item} busy={busy} decide={decide} loadEvidence={loadEvidence} readOnly={readOnly} key={`${item.id}:${item.currentDecision?.id ?? "open"}:${item.candidates.map((candidate) => candidate.id).join(",")}`} />);
    return shouldFold ? <details className="tc-drawing-review-group" key={`${first.state}:${first.reviewType}:${first.affectedField}:${first.code}`}>
<summary><span><strong>{fieldLabel} · {occurrenceCount} 项待确认</strong><small>{DRAWING_ISSUE_LABELS[first.code] ?? "识别结果需要核对"}</small></span><Badge tone="warning">展开查看</Badge></summary>
<div>{cards}</div>
</details> : cards;
  })}</>;
}

function DrawingEvidenceImage({ analysis, evidence, loadEvidence }: { analysis: StoredDrawingAnalysis; evidence: StoredDrawingReviewEvidence; loadEvidence: LoadDrawingEvidence }) {
  const [mode, setMode] = useState<"crop" | "page">(evidence.normalizedBoundingBox ? "crop" : "page");
  const [result, setResult] = useState<{ key: string; source: string | null; failed: boolean } | null>(null);
  const requestKey = `${analysis.analysisRevisionId ?? "missing"}\u001f${analysis.messageId}\u001f${evidence.reference}\u001f${mode}`;
  useEffect(() => {
    if (analysis.analysisRevisionId === null) return;
    let cancelled = false;
    let objectUrl: string | null = null;
    void loadEvidence(
      analysis.messageId,
      analysis.analysisRevisionId,
      evidence.reference,
      mode,
    ).then((blob) => {
      objectUrl = URL.createObjectURL(blob);
      if (cancelled) URL.revokeObjectURL(objectUrl);
      else setResult({ key: requestKey, source: objectUrl, failed: false });
    }).catch(() => {
      if (!cancelled) setResult({ key: requestKey, source: null, failed: true });
    });
    return () => {
      cancelled = true;
      if (objectUrl !== null) URL.revokeObjectURL(objectUrl);
    };
  }, [analysis.analysisRevisionId, analysis.messageId, evidence.reference, loadEvidence, mode, requestKey]);
  const current = result?.key === requestKey ? result : null;
  return <figure className="tc-drawing-evidence-image">
{current?.source ? <>
{/* eslint-disable-next-line @next/next/no-img-element */}
<img src={current.source} alt={`第 ${evidence.page} 页原图证据`} />
</> : <div>{analysis.analysisRevisionId === null || current?.failed ? "原图证据暂时无法显示，请按文字和页码核对。" : "正在加载原图证据…"}</div>}
{evidence.normalizedBoundingBox && <button type="button" onClick={() => setMode((current) => current === "crop" ? "page" : "crop")}>{mode === "crop" ? "查看整页上下文" : "返回标注区域"}</button>}
</figure>;
}

function DrawingCandidateEvidence({ analysis, evidence, loadEvidence, defaultOpen = false }: { analysis: StoredDrawingAnalysis; evidence: StoredDrawingReviewEvidence[]; loadEvidence: LoadDrawingEvidence; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
<summary>查看图纸证据</summary>
{open && evidence.map((item, evidenceIndex) => <blockquote key={item.reference}>
{evidenceIndex === 0 && <DrawingEvidenceImage analysis={analysis} evidence={item} loadEvidence={loadEvidence} />}
<span>第 {item.page} 页{item.line ? ` · 第 ${item.line} 行` : ""}</span>
<p>{item.excerpt}</p>
{item.normalizedBoundingBox && <small>图纸区域：{formatBoundingBox(item.normalizedBoundingBox)}</small>}
<code>{item.reference}</code>
</blockquote>)}
</details>;
}

function DrawingReviewItemCard({ analysis, item, busy, decide, loadEvidence, readOnly }: { analysis: StoredDrawingAnalysis; item: StoredDrawingReviewItem; busy: boolean; decide: DecideDrawingReview; loadEvidence: LoadDrawingEvidence; readOnly: boolean }) {
  const [manualValue, setManualValue] = useState("");
  const [subjectRef, setSubjectRef] = useState("");
  const [scopeCandidateId, setScopeCandidateId] = useState(item.candidates[0]?.id ?? "");
  const [note, setNote] = useState("");
  const fieldLabel = item.affectedField ? drawingFactLabel(item.affectedField) : "图纸要求";
  const isInstructionGuard = item.code === "drawing_instruction_text_detected";
  const resolutionMode = item.resolutionMode ?? null;
  const relation = item.relation ?? null;
  const legacyMultiInstanceField = LEGACY_MULTI_INSTANCE_DRAWING_FIELDS.has(item.affectedField ?? "");
  const acceptsCandidates = !isInstructionGuard
    && item.candidates.length > 1
    && item.state !== "resolved"
    && (
      resolutionMode === "accept_candidates"
      || (
        resolutionMode === null
        && legacyMultiInstanceField
        && (
          relation === "different_subject"
          || relation === "scope_uncertain"
          || item.code === "drawing_fact_scope_uncertain"
        )
      )
    );
  const exclusiveConflict = resolutionMode === "choose_one"
    || relation === "true_conflict"
    || (resolutionMode === null && item.reviewType === "conflict");
  const question = isInstructionGuard
    ? "这段文字像在对系统下指令，已先拦截：它是图纸的正常说明吗？"
    : acceptsCandidates
      ? `${fieldLabel}：识别到 ${item.candidates.length} 项分别适用的规格，不是三选一`
      : exclusiveConflict
        ? `${fieldLabel}：图纸上不止一种写法，以哪个为准？`
        : `${fieldLabel}：AI 不太确定，请你核对一下`;
  const currentSummary = item.currentDecision ? drawingDecisionSummary(item.currentDecision, item.affectedField) : null;
  const blocksQuoteNow = drawingReviewBlocksQuoteNow(item);
  const stateTone = blocksQuoteNow ? "danger" : item.state === "resolved" ? "success" : "warning";
  const stateLabel = item.state === "unable_to_determine" ? "已转人工处理" : blocksQuoteNow ? "报价前必须处理" : item.state === "resolved" ? "已处理" : item.affectsQuote ? "要核对" : "可不看";
  const submit = (action: DrawingReviewDecisionAction, fields: Pick<DrawingReviewDecisionDraft, "candidateId" | "acceptedCandidates" | "manualValue" | "subjectRef"> = {}) => {
    decide(item, { action, ...fields, note });
  };
  const recommended = !acceptsCandidates && item.candidates.length > 1 && item.state !== "resolved"
    ? item.candidates.reduce((best, candidate) => (candidate.confidence ?? 0) > (best.confidence ?? 0) ? candidate : best, item.candidates[0])
    : null;
  const candidates = item.candidates.length > 0 ? <div className="tc-drawing-review-candidates">{item.candidates.map((candidate) => {
    const subjectStatus = candidate.subjectStatus ?? "unknown";
    const subjectStatusLabel = subjectStatus === "confirmed" ? "位置已确认" : subjectStatus === "hint" ? "AI 位置提示" : "位置待确认";
    const subjectLabel = candidate.subjectLabel ?? candidate.subjectRef;
    return <div key={candidate.id} className={recommended?.id === candidate.id ? "tc-recommended" : ""}>
<b>{item.affectedField ? readableDrawingValue(item.affectedField, candidate.value) : candidate.value}{recommended?.id === candidate.id && <em className="tc-rec-badge">AI 建议</em>}</b>
<small>{subjectLabel ? `${subjectLabel} · ${subjectStatusLabel}` : subjectStatusLabel}</small>
<small>{candidate.confidence === null ? "置信度未知" : `置信度 ${Math.round(candidate.confidence * 100)}%`}</small>
{!readOnly && !acceptsCandidates && <button type="button" disabled={busy} onClick={() => submit("choose", { candidateId: candidate.id })}>{item.state === "resolved" ? "改为此值" : "确认此值"}</button>}
{candidate.evidence.length > 0 && <DrawingCandidateEvidence analysis={analysis} evidence={candidate.evidence} loadEvidence={loadEvidence} defaultOpen={blocksQuoteNow && recommended?.id === candidate.id} />}
</div>})}</div> : null;
  return <article className={`tc-drawing-review-item tc-${item.reviewType === "conflict" || blocksQuoteNow ? "danger" : "warning"} tc-review-${item.state}`}>
<header>
<div><strong>{question}</strong><small>{DRAWING_ISSUE_LABELS[item.code] ?? "识别结果需要核对"}{item.occurrenceCount ? ` · 共 ${item.occurrenceCount} 处` : ""}</small></div>
<Badge tone={stateTone}>{stateLabel}</Badge>
</header>
{item.reasonCodes.length > 0 && <ul className="tc-drawing-review-reasons">{item.reasonCodes.map((reason) => <li key={reason}>{drawingReasonLabel(reason)}</li>)}</ul>}
{currentSummary && <div className="tc-drawing-review-decision"><strong>{currentSummary}</strong>{item.currentDecision?.inheritedFromDecisionId && <small>本项由上次分析安全沿用，无需重复确认</small>}{item.currentDecision?.subjectRef && <small>所属特征：{item.currentDecision.subjectRef}</small>}</div>}
{acceptsCandidates && !readOnly && <div className="tc-review-recommend">
<button type="button" disabled={busy} onClick={() => submit("accept_candidates", { acceptedCandidates: acceptedCandidatesForDrawingReview(item) })}>确认这 {item.candidates.length} 项都要保留</button>
<small>系统会分别保留每项规格和图纸证据；没有明确位置时由后端生成稳定引用。</small>
</div>}
{isInstructionGuard && !readOnly && item.state !== "resolved" && <p className="tc-guard-hint">确认这是图纸上的正常说明后，它才会被采用；如果内容可疑，请点下方“忽略误报”。</p>}
{recommended && !isInstructionGuard && !readOnly && <div className="tc-review-recommend">
<button type="button" disabled={busy} onClick={() => submit("choose", { candidateId: recommended.id })}>采用 AI 建议：{item.affectedField ? readableDrawingValue(item.affectedField, recommended.value) : recommended.value}</button>
<small>AI 把握 {Math.round((recommended.confidence ?? 0) * 100)}%{recommended.confidence !== null && recommended.confidence >= 0.9 ? "，通常可直接采用" : "，建议看一眼证据再定"}；其余写法在下方</small>
</div>}
{candidates ? item.state === "resolved" ? <details className="tc-drawing-review-candidate-fold"><summary>查看候选与证据（{item.candidates.length}）</summary>{candidates}</details> : item.candidates.length > 4 ? <details className="tc-drawing-review-candidate-fold"><summary>{item.candidates.length} 个候选，展开查看</summary>{candidates}</details> : candidates : <p>系统保留了该复核原因，但没有生成可安全采用的候选值。</p>}
{!readOnly && <details className="tc-drawing-review-actions"><summary>{item.state === "resolved" ? "修改处理结果" : "其他处理"}</summary>
<label>处理备注（可选）<textarea rows={2} value={note} onChange={(event) => setNote(event.target.value)} /></label>
<div className="tc-drawing-review-action-buttons"><button type="button" disabled={busy} onClick={() => submit("ignore")}>忽略误报</button><button type="button" disabled={busy} onClick={() => submit("unable_to_determine")}>暂时无法判断</button></div>
<label>手动填写<input value={manualValue} onChange={(event) => setManualValue(event.target.value)} placeholder="输入图纸上的正确值" /></label>
<button type="button" disabled={busy || !manualValue.trim()} onClick={() => submit("manual_value", { manualValue: manualValue.trim() })}>采用手动填写</button>
{item.candidates.length > 0 && !acceptsCandidates && <details className="tc-drawing-review-scope"><summary>高级：指定候选所属特征</summary>
<label>候选值<select value={scopeCandidateId} onChange={(event) => setScopeCandidateId(event.target.value)}>{item.candidates.map((candidate) => <option value={candidate.id} key={candidate.id}>{candidate.value}</option>)}</select></label>
<label>特征标识<input value={subjectRef} onChange={(event) => setSubjectRef(event.target.value)} placeholder="例如：右上角 M6 螺纹孔" /></label>
<button type="button" disabled={busy || !scopeCandidateId || !subjectRef.trim()} onClick={() => submit("assign_scope", { candidateId: scopeCandidateId, subjectRef: subjectRef.trim() })}>确认候选及所属特征</button>
</details>}
</details>}
{item.decisionHistory.length > 0 && <details className="tc-drawing-review-history"><summary>处理历史（{item.decisionHistory.length}）</summary><ol>{item.decisionHistory.map((decision) => <li key={decision.id}><strong>{drawingDecisionSummary(decision, item.affectedField)}</strong><small>{drawingDecisionActionLabel(decision.action)}{decision.subjectRef ? ` · 所属特征：${decision.subjectRef}` : ""} · {decision.decidedAt} · {decision.decidedBy}{decision.note ? ` · ${decision.note}` : ""}</small></li>)}</ol></details>}
</article>;
}

function drawingDecisionSummary(decision: DrawingReviewDecision, affectedField: string | null): string {
  if (decision.action === "ignore") return "老板已标记：忽略误报";
  if (decision.action === "unable_to_determine") return "老板已标记：暂时无法判断";
  if (decision.action === "accept_candidates") return `老板已确认：${decision.acceptedCandidates?.length ?? 0} 项候选全部保留`;
  const value = decision.resolvedValue
    ? affectedField ? readableDrawingValue(affectedField, decision.resolvedValue) : decision.resolvedValue
    : "未填写值";
  return `老板已确认：${value}`;
}

function drawingDecisionActionLabel(action: DrawingReviewDecisionAction): string {
  return {
    choose: "确认候选",
    accept_candidates: "全部保留",
    ignore: "忽略误报",
    manual_value: "手动填写",
    assign_scope: "指定特征",
    unable_to_determine: "无法判断",
  }[action];
}

const MANUFACTURING_STATUS: Record<ManufacturingAnalysis["quoteStatus"], { label: string; tone: "success" | "warning" | "danger" }> = {
  preliminary_ready: { label: "可初步核价，正式报价仍有条件未齐", tone: "warning" },
  formal_blocked: { label: "信息不足，暂不能核价", tone: "danger" },
  formal_ready: { label: "正式报价条件已齐", tone: "success" },
  manual_required: { label: "关键项需人工处理", tone: "danger" },
};

function ManufacturingAnalysisView({ analysis, busy, sendReply }: { analysis: ManufacturingAnalysis; busy: boolean; sendReply: (body: string) => Promise<boolean> }) {
  const status = MANUFACTURING_STATUS[analysis.quoteStatus];
  const [reply, setReply] = useState(analysis.recommendedReply);
  const [confirming, setConfirming] = useState(false);
  const [sent, setSent] = useState(false);
  const manualWorkItems = analysis.manualWorkItems ?? [];
  const blockers = manualWorkItems.filter((item) => item.workType === "quote_blocker" && item.state === "open");
  const submitReply = () => {
    const body = reply.trim();
    if (!body) return;
    void sendReply(body).then((ok) => {
      setSent(ok);
      if (ok) setConfirming(false);
    });
  };
  return <section className="tc-part-summary tc-manufacturing-analysis" aria-label="制造分析结论">
<header><div><strong>询盘制造分析</strong><small>系统已消化图纸和客户补充，只展示影响核价的结论</small></div><Badge tone={status.tone}>{status.label}</Badge></header>
{blockers.length > 0 && <section className="tc-drawing-reviews" aria-label="报价阻塞"><header><strong>报价阻塞 · 优先处理</strong></header>{blockers.map((item) => <article key={item.key} className="tc-drawing-review-card"><header><strong>{item.title}</strong><Badge tone="danger">置顶</Badge></header><p>{item.detail}</p></article>)}</section>}
<div className="tc-part-summary-grid">
<article className="tc-part-summary-section"><header><strong>核心结论</strong></header><ol>{analysis.coreConclusions.map((item) => <li key={item}>{item}</li>)}</ol></article>
<article className="tc-part-summary-section"><header><strong>建议工艺路线</strong></header><ol>{analysis.processRoute.map((item) => <li key={item.key}><b>{item.label}</b><small>{item.basis}</small></li>)}</ol></article>
<article className="tc-part-summary-section"><header><strong>主要成本驱动</strong></header><ol>{analysis.costDrivers.map((item) => <li key={item.key}><b>{item.label}</b><small>{item.reason}</small></li>)}</ol></article>
</div>
{analysis.risks.length > 0 && <section className="tc-drawing-reviews"><header><strong>主要制造风险</strong></header>{analysis.risks.map((risk) => <article key={risk.key} className="tc-drawing-review-card"><header><strong>{risk.title}</strong><Badge tone={risk.severity === "high" ? "danger" : "warning"}>{risk.impact}</Badge></header><p>{risk.whyImportant}</p><small>处理建议：{risk.handling}</small></article>)}</section>}
<div className="tc-part-summary-grid">
<article className="tc-part-summary-section"><header><strong>向客户确认</strong></header>{analysis.customerQuestions.length > 0 ? <ol>{analysis.customerQuestions.map((item) => <li key={item}>{item}</li>)}</ol> : <p>当前没有必须追问客户的问题。</p>}</article>
<article className="tc-part-summary-section"><header><strong>内部工程复核</strong></header>{analysis.internalReviews.length > 0 ? <ol>{analysis.internalReviews.map((item) => <li key={item}>{item}</li>)}</ol> : <p>当前没有新增工程复核项。</p>}</article>
</div>
<section className="tc-row-quote tc-recommended-reply"><strong>推荐客户回复</strong><textarea rows={4} value={reply} onChange={(event) => { setReply(event.target.value); setConfirming(false); setSent(false); }} />{!confirming ? <div><button type="button" disabled={busy || !reply.trim()} onClick={() => setConfirming(true)}>预览并确认发送</button>{sent && <small>已发送并留痕；客户测试 Demo 可立即看到。</small>}</div> : <div className="tc-send-confirm"><div><strong>发送前确认</strong><blockquote>{reply.trim()}</blockquote></div><button type="button" onClick={() => setConfirming(false)}>返回修改</button><button type="button" disabled={busy} onClick={submitReply}>{busy ? "发送中…" : "确认发送"}</button></div>}</section>
<details className="tc-tech-details"><summary>完整识别、自动处理与技术追溯</summary><div className="tc-tech-details-body">{analysis.autoHandled.length > 0 && <><strong>系统已自动处理</strong><ol>{analysis.autoHandled.map((item) => <li key={item}>{item}</li>)}</ol></>}<strong>任务分流</strong><ol>{manualWorkItems.map((item) => <li key={item.key}>{item.workType} · {item.title} · {item.state}</li>)}</ol><small>{analysis.moduleVersion} · {analysis.knowledgeVersion}</small><code>{analysis.caseFingerprint}</code><small>证据 {analysis.evidenceRefs.length} 项</small></div></details>
</section>;
}

function OverflowItems<T>({ items, limit, label, itemKey, render }: {
  items: T[];
  limit: number;
  label: string;
  itemKey: (item: T) => string;
  render: (item: T) => React.ReactNode;
}) {
  const visible = items.slice(0, limit);
  const remainder = items.slice(limit);
  return <>
    {visible.map((item) => <div key={itemKey(item)}>{render(item)}</div>)}
    {remainder.length > 0 && <details className="tc-overflow-items">
      <summary>还有 {remainder.length} 项{label}</summary>
      <div>{remainder.map((item) => <div key={itemKey(item)}>{render(item)}</div>)}</div>
    </details>}
  </>;
}

const OWNER_TECHNICAL_COPY = /unresolved_annotation|dimension text cluster|possible control-frame text cluster|drawing_requires_3d_model|drawing_unit_not_declared/i;

function readableOwnerIssue(issue: OwnerQuoteIssue) {
  if (!OWNER_TECHNICAL_COPY.test(`${issue.title} ${issue.detail}`)) {
    return { title: issue.title, detail: issue.detail };
  }
  return {
    title: "图纸关键信息待确认",
    detail: "详细识别内容已放入技术追溯，请按业务结论处理。",
  };
}

function OwnerIssueCard({ issue, tone = "warning" }: { issue: OwnerQuoteIssue; tone?: "warning" | "danger" }) {
  const copy = readableOwnerIssue(issue);
  return <article className={`tc-quote-issue tc-${tone}`}>
    <div><strong>{copy.title}</strong><p>{copy.detail}</p></div>
    {issue.evidenceRefs.length > 0 && <small>{issue.evidenceRefs.length} 处证据</small>}
  </article>;
}

const QUOTE_PART_FACT_KEYS = new Set(["material", "overall_size", "weight", "threads", "tolerances", "surface_requirements", "special_requirements"]);

function QuotePartSummaryView({ summary }: { summary: PartSummary }) {
  const identity = [summary.partName, summary.drawingNumber ? `图号 ${summary.drawingNumber}` : null, summary.revision ? `版本 ${summary.revision}` : null].filter(Boolean).join(" · ");
  const sections = summary.sections
    .filter((section) => QUOTE_PART_FACT_KEYS.has(section.key))
    .map((section) => ({ ...section, lines: section.lines.filter((line) => line !== "待人工评估") }))
    .filter((section) => section.lines.length > 0);
  if (!identity && sections.length === 0) return null;
  return <section className="tc-quote-part-facts">
    <header><div><h3>报价关键参数</h3><small>{identity || "图纸身份待确认"}</small></div><Badge tone="neutral">只保留核价信息</Badge></header>
    <div>{sections.map((section) => <article key={section.key}><strong>{section.title}</strong><p>{section.lines.join("；")}</p></article>)}</div>
  </section>;
}

function OwnerQuoteWorkspaceView({ workspace, busy, sendReply }: {
  workspace: OwnerQuoteWorkspace;
  busy: boolean;
  sendReply: (body: string) => Promise<boolean>;
}) {
  const status = MANUFACTURING_STATUS[workspace.quoteStatus];
  const [reply, setReply] = useState(workspace.recommendedReply);
  const [confirming, setConfirming] = useState(false);
  const [sent, setSent] = useState(false);
  const money = (value: number | null) => value === null
    ? "待核价"
    : new Intl.NumberFormat("zh-CN", { style: "currency", currency: workspace.currency }).format(value);
  const margin = (value: number | null) => value === null ? null : `${Math.round(value * 1000) / 10}%`;
  const freshnessLabel = workspace.freshness === "fresh"
    ? "分析已更新"
    : workspace.freshness === "recomputing" ? "正在重新分析" : "分析已失效";
  const canSend = workspace.canSendRecommendedReply && workspace.freshness === "fresh";
  const submitReply = () => {
    const body = reply.trim();
    if (!body || !canSend) return;
    void sendReply(body).then((ok) => {
      setSent(ok);
      if (ok) setConfirming(false);
    });
  };
  return <section className="tc-quote-workspace" aria-label="老板报价工作台">
    <header className="tc-quote-workspace-head">
      <div><small>报价助手</small><h2>报价工作台</h2><p>只展示影响核价、风险和下一步的持久化结论。</p></div>
      <div><Badge tone={workspace.freshness === "fresh" ? status.tone : "warning"}>{status.label}</Badge><small>{freshnessLabel}</small></div>
    </header>
    {workspace.freshness !== "fresh" && <div className="tc-workspace-stale"><strong>{freshnessLabel}</strong><span>{workspace.freshnessReason ?? "请等待最新输入完成分析后再操作。"}</span></div>}
    <div className="tc-quote-kpis">
      <article><small>建议单价</small><strong>{money(workspace.suggestedUnitPrice)}</strong><span>{workspace.costDataCompleteness === "complete" ? "成本数据完整" : "真实费率尚未齐全"}</span></article>
      <article><small>数量 / 交期</small><strong>{workspace.quantity ? `${workspace.quantity} 件` : "数量待确认"}</strong><span>{workspace.requestedDelivery ?? "交期待确认"}</span></article>
      <article><small>毛利</small><strong>{margin(workspace.expectedMarginRate) ?? "目标毛利待配置"}</strong><span>{margin(workspace.targetMarginRate) ? `目标 ${margin(workspace.targetMarginRate)}` : "有可靠成本后计算预计毛利"}</span></article>
      <article><small>报价状态</small><strong>{workspace.canGenerateQuote ? "可生成报价" : "尚不可正式报价"}</strong><span>{workspace.missingInputs.length > 0 ? `还缺 ${workspace.missingInputs.length} 项输入` : "等待内部核价"}</span></article>
    </div>
    {workspace.partSummary && <QuotePartSummaryView summary={workspace.partSummary} />}
    {workspace.quoteBlockers.length > 0 && <section className="tc-quote-blockers">
      <header><strong>报价阻塞 · 优先处理</strong><Badge tone="danger">{workspace.quoteBlockers.length} 项</Badge></header>
      <OverflowItems items={workspace.quoteBlockers} limit={3} label="报价阻塞" itemKey={(item) => item.issueKey} render={(item) => <OwnerIssueCard issue={item} tone="danger" />} />
    </section>}
    <div className="tc-quote-summary-grid">
      <section><h3>核心结论</h3><OverflowItems items={workspace.coreConclusions} limit={3} label="核心结论" itemKey={(item) => item} render={(item) => <p className="tc-core-conclusion">• {item}</p>} /></section>
      <section><h3>建议工艺路线</h3><p className="tc-process-line">{workspace.processSummary || "工艺路线待分析"}</p><small>{workspace.deliveryImpact}</small></section>
    </div>
    <section className="tc-quote-next-actions">
      <header><h3>下一步行动</h3><Badge tone="neutral">{workspace.nextActions.length} 项</Badge></header>
      {workspace.nextActions.length === 0 ? <p className="tc-muted-copy">当前没有新增待处理事项。</p> : <OverflowItems items={workspace.nextActions} limit={3} label="下一步行动" itemKey={(item) => item.issueKey} render={(item) => <OwnerIssueCard issue={item} />} />}
    </section>
    <div className="tc-quote-detail-grid">
      <section><header><h3>主要成本驱动</h3><Badge tone="neutral">{workspace.costDrivers.length} 项</Badge></header>
        <OverflowItems items={workspace.costDrivers} limit={5} label="成本驱动" itemKey={(item) => item.issueKey} render={(item) => <article className="tc-quote-list-item"><strong>{item.label}</strong><p>{item.reason}</p></article>} />
      </section>
      <section><header><h3>主要制造风险</h3><Badge tone="neutral">{workspace.risks.length} 项</Badge></header>
        {workspace.risks.length === 0 ? <p className="tc-muted-copy">当前没有新增的高优先级制造风险。</p> : <OverflowItems items={workspace.risks} limit={3} label="制造风险" itemKey={(item) => item.issueKey} render={(item) => <article className="tc-quote-list-item"><strong>{item.title}</strong><p>{item.whyImportant}</p><small>处理：{item.handling}</small></article>} />}
      </section>
    </div>
    <div className="tc-quote-detail-grid">
      <section><header><h3>向客户确认</h3><Badge tone="neutral">{workspace.customerQuestions.length} 项</Badge></header>
        {workspace.customerQuestions.length === 0 ? <p className="tc-muted-copy">当前无需新增追问。</p> : <OverflowItems items={workspace.customerQuestions} limit={2} label="客户问题" itemKey={(item) => item.issueKey} render={(item) => <OwnerIssueCard issue={item} />} />}
      </section>
      <section><header><h3>内部工程复核</h3><Badge tone="neutral">{workspace.internalReviews.length} 项</Badge></header>
        {workspace.internalReviews.length === 0 ? <p className="tc-muted-copy">当前无需新增内部复核。</p> : <OverflowItems items={workspace.internalReviews} limit={2} label="内部复核" itemKey={(item) => item.issueKey} render={(item) => <OwnerIssueCard issue={item} />} />}
      </section>
    </div>
    <section className="tc-recommended-reply tc-quote-reply"><strong>推荐客户回复</strong><textarea rows={4} value={reply} onChange={(event) => { setReply(event.target.value); setConfirming(false); setSent(false); }} />
      {!confirming ? <div><button type="button" disabled={busy || !reply.trim() || !canSend} onClick={() => setConfirming(true)}>预览并确认发送</button>{!canSend && <small>分析更新完成后才能发送。</small>}{sent && <small>已由老板发送并写入操作日志。</small>}</div> : <div className="tc-send-confirm"><div><strong>发送前确认</strong><small>将以固定老板身份发送并留痕；包含价格、付款条件或报价有效期的内容必须改走正式报价。</small><blockquote>{reply.trim()}</blockquote></div><button type="button" onClick={() => setConfirming(false)}>返回修改</button><button type="button" disabled={busy} onClick={submitReply}>{busy ? "发送中…" : "确认发送"}</button></div>}
    </section>
    <details className="tc-tech-details"><summary><span><strong>完整技术追溯</strong><small>字段、证据、模型版本和节点日志不占默认页面</small></span></summary><div className="tc-tech-details-body"><code>{workspace.caseFingerprint}</code>{Object.entries(workspace.technicalTrace.counts).map(([key, value]) => <small key={key}>{key}：{value}</small>)}</div></details>
  </section>;
}

const QUOTE_SOURCE_LABELS: Record<QuoteCostLine["source"], { label: string; className: string }> = {
  knowledge: { label: "知识库", className: "tc-src-knowledge" },
  estimated: { label: "AI 估算", className: "tc-src-estimated" },
  owner: { label: "老板填写", className: "tc-src-knowledge" },
  missing: { label: "缺数据", className: "tc-src-missing" },
};

function QuoteEstimateCard({ estimate }: { estimate: QuoteEstimate }) {
  const money = (value: number | null) => value === null ? "—" : `¥${Math.round(value * 10) / 10}`;
  const lineAmount = (line: QuoteCostLine) => line.amountPerPieceCny !== null
    ? `${money(line.amountPerPieceCny)} /件`
    : line.amountTotalCny !== null ? `${money(line.amountTotalCny)} /批` : "待补";
  const range = estimate.suggestedMinCny !== null && estimate.suggestedMaxCny !== null
    ? `建议报价 ${money(estimate.suggestedMinCny)} - ${money(estimate.suggestedMaxCny)} /件`
    : "数据不足，暂无法给出建议价";
  const statusLabel = estimate.status === "ready"
    ? "可生成报价单"
    : estimate.status === "draft"
      ? "AI 估算 · 待老板确认"
      : "报价条件未齐 · 暂不能报价";
  return <section className="tc-quote-draft">
<header><div><strong>报价草案{estimate.quantity ? ` · ${estimate.quantity} 件` : ""}</strong><small>每行都标了来源；缺的数据补齐后自动重算</small></div><Badge tone={estimate.status === "ready" ? "success" : "warning"}>{statusLabel}</Badge></header>
<div className="tc-draft-lines">{estimate.lines.map((line) => <div key={line.key}>
<em className={QUOTE_SOURCE_LABELS[line.source].className}>{QUOTE_SOURCE_LABELS[line.source].label}</em>
<span>{line.label}{line.note && <small>{line.note}</small>}</span>
<b>{lineAmount(line)}</b>
</div>)}</div>
{estimate.missingInputs.length > 0 && <div className="tc-draft-missing">{estimate.missingInputs.map((input) => <span key={input}>还缺：{input}</span>)}</div>}
<div className="tc-draft-total"><div><strong>{range}</strong>{estimate.marginNote && <small>{estimate.marginNote}</small>}</div>{estimate.status === "ready" ? <button type="button" disabled title="报价单生成功能待后端接入">调整并生成报价单</button> : <small className="tc-draft-pending">补齐缺项后可生成报价单</small>}</div>
</section>;
}

const PART_SUMMARY_FACT_KIND: Record<string, string> = {
  material: "material",
  threads: "thread",
  tolerances: "dimensional_tolerance",
  special_requirements: "technical_note",
};

function PartSummaryCardView({ summary }: { summary: PartSummary }) {
  const identity = [
    summary.drawingNumber ? `图号 ${summary.drawingNumber}` : null,
    summary.revision ? `版本 ${summary.revision}` : null,
    summary.partName,
  ].filter(Boolean).join(" · ");
  const sections = summary.sections.filter((section) => section.suggested || section.lines.length > 0);
  if (!identity && sections.length === 0) return null;
  return <section className="tc-part-summary">
    {identity && <header><strong>{identity}</strong></header>}
    <div className="tc-part-summary-grid">{sections.map((section) => {
      const factKind = PART_SUMMARY_FACT_KIND[section.key];
      return <article key={section.key} className={section.suggested ? "tc-part-summary-section suggested" : "tc-part-summary-section"}>
        <header><strong>{section.title}</strong>{section.suggested && <Badge tone="warning">AI建议·待确认</Badge>}</header>
        <ul>{section.lines.map((line, index) => <li key={`${section.key}:${index}`}>{factKind ? readableDrawingValue(factKind, line) : line}</li>)}</ul>
      </article>;
    })}</div>
  </section>;
}

function StoredDrawingAnalysisView({ analysis, busy, decide, loadEvidence, readOnly = false, showReviewItems = true }: { analysis: StoredDrawingAnalysis; busy: boolean; decide: DecideDrawingReview; loadEvidence: LoadDrawingEvidence; readOnly?: boolean; showReviewItems?: boolean | "terminal" }) {
  const factSummary = analysis.facts.slice(0, 4).map((fact) => readableDrawingValue(fact.kind, fact.value)).join(" · ");
  const estimate = analysis.quoteEstimate ?? null;
  const reviewAnalysis = showReviewItems === "terminal"
    ? { ...analysis, reviewItems: analysis.reviewItems.filter((item) => item.state !== "open") }
    : analysis;
  return <article className="tc-drawing-item">
<header>
<div><strong>图纸识别结果</strong><small>共 {analysis.pagesProcessed} 页 · {analysis.facts.length} 项事实 · {analysis.reviewItems.length} 项复核</small></div>
<Badge tone={drawingDispositionTone(analysis.disposition)}>{DRAWING_DISPOSITIONS[analysis.disposition]}</Badge>
</header>
{analysis.partSummary && <PartSummaryCardView summary={analysis.partSummary} />}
{estimate && <QuoteEstimateCard estimate={estimate} />}
{showReviewItems && reviewAnalysis.reviewItems.length > 0 && <DrawingReviewItemsView analysis={reviewAnalysis} busy={busy} decide={decide} loadEvidence={loadEvidence} readOnly={readOnly} />}
{showReviewItems === true && analysis.reviewItems.length === 0 && analysis.requiresOwnerReview && <p className="tc-drawing-review">该结果只能作为候选信息，关键要求需要老板复核。</p>}
{analysis.facts.length > 0 && <details className="tc-facts-fold"><summary><span><strong>已确认事实 · {analysis.facts.length} 项</strong><small>{factSummary}{analysis.facts.length > 4 ? " …" : ""}</small></span><Badge tone="success">无需处理</Badge></summary>
<div className="tc-drawing-facts">{analysis.facts.map((fact, index) => <article key={`${fact.evidenceReference}:${fact.kind}:${index}`}>
<header><strong>{drawingFactLabel(fact.kind)}</strong><ConfidenceMeter value={fact.confidence} /></header>
<b>{readableDrawingValue(fact.kind, fact.value)}</b>
<small>{fact.evidence ? `第 ${fact.evidence.page} 页` : "图纸识别结果"}{fact.requiresOwnerConfirmation ? " · 待老板确认" : ""}</small>
<details className="tc-drawing-evidence"><summary>查看原图文字和定位</summary>
{fact.evidence?.normalizedBoundingBox && <small>图纸区域：{formatBoundingBox(fact.evidence.normalizedBoundingBox)}</small>}
{fact.evidence?.excerpt && <blockquote>{fact.evidence.excerpt}</blockquote>}
<code>{fact.evidenceReference}</code>
</details>
</article>)}</div></details>}
<details className="tc-tech-details"><summary><span><strong>技术与追溯信息</strong><small>附件哈希、解析版本、诊断码（维护和 AI 排查用）</small></span></summary>
<div className="tc-tech-details-body">
<small>附件 {analysis.attachmentId} · 消息 {analysis.messageId}</small>
<small>SHA-256 {analysis.attachmentSha256} · {analysis.disposition} · {analysis.parserVersion}</small>
{analysis.blockerCodes.length > 0 && <DrawingIssueSection tone="danger" title="需要复核" codes={analysis.blockerCodes} />}
{analysis.warnings.length > 0 && <DrawingIssueSection tone="warning" title="处理提示" codes={analysis.warnings} />}
</div></details>
</article>;
}

function formatBoundingBox(value: [number, number, number, number]): string {
  return value.map((coordinate) => coordinate.toFixed(3)).join(", ");
}

function Conversation({ inquiry, worker, busy, send, uploadAttachment, evaluate }: {
  inquiry: TrialInquiry | null;
  worker: TrialSnapshot["workerState"];
  busy: boolean;
  send: (body: string, attachmentIds: string[], commandId: string) => Promise<boolean>;
  uploadAttachment: (file: File) => Promise<UploadedAttachment>;
  evaluate: (runId: string, verdict: EvaluationVerdict) => void;
}) {
  const [draft, setDraft] = useState("");
  const [messageCommandId, setMessageCommandId] = useState(id);
  const [drawings, setDrawings] = useState<DrawingUploadItem[]>([]);
  const [drawingBusy, setDrawingBusy] = useState(false);
  const [drawingSelectionError, setDrawingSelectionError] = useState("");
  const updateDrawing = (key: string, change: Partial<DrawingUploadItem>) => {
    setDrawings((current) => current.map((item) => item.key === key ? { ...item, ...change } : item));
  };
  const selectDrawings = (files: FileList | null) => {
    if (!files?.length) return;
    const known = new Set(drawings.map((item) => item.key));
    const added = Array.from(files).flatMap((file) => {
      const key = fileKey(file);
      if (known.has(key)) return [];
      known.add(key);
      return [{ key, file, status: "selected" as const, attachment: null, error: null }];
    });
    const available = Math.max(0, MAX_DRAWINGS_PER_MESSAGE - drawings.length);
    setDrawingSelectionError(added.length > available ? `每条询盘最多处理 ${MAX_DRAWINGS_PER_MESSAGE} 份附件，请分次发送。` : "");
    setDrawings([...drawings, ...added.slice(0, available)]);
  };
  const archiveDrawings = async () => {
    const pending = drawings.filter((item) => item.status === "selected" || item.status === "error");
    if (!pending.length) return;
    setDrawingBusy(true);
    for (const item of pending) {
      let attachment = item.attachment;
      try {
        if (attachment === null) {
          updateDrawing(item.key, { status: "uploading", error: null });
          attachment = await uploadAttachment(item.file);
          updateDrawing(item.key, { attachment });
        }
        updateDrawing(item.key, { status: "ready", attachment, error: null });
      } catch (error) {
        updateDrawing(item.key, {
          status: "error",
          attachment,
          error: `图纸上传失败：${error instanceof Error ? error.message : "未知错误"}`,
        });
      }
    }
    setDrawingBusy(false);
  };
  const drawingsReady = drawings.every((item) => item.status === "ready");
  const attachmentIds = drawings.flatMap((item) => item.attachment && item.status === "ready" ? [item.attachment.id] : []);
  return <div className="tc-two">
<Panel title="测试客户会话" detail={inquiry ? `${inquiry.id} · ${inquiry.customerLabel}` : "首条消息会创建测试询单"} aside={<Badge tone={worker}>{`Worker ${worker}`}</Badge>}>
<div className="tc-chat">{!inquiry?.messages.length ? <Empty title="还没有测试询盘" detail="这里不使用演示数据；请在下方模仿客户发送真实文字。" /> : inquiry.messages.map((m) => <article className={`tc-msg tc-${m.sender}`} key={m.id}>
<small>{m.sender === "customer" ? "测试客户" : m.sender === "agent" ? "询单 Agent" : "系统"} · {m.sentAt}</small>
<p>{m.body}</p>{m.sender === "agent" && m.agentRunId && <div>{(["correct", "partial", "incorrect"] as const).map((v) => <button className={m.evaluation?.verdict === v ? "active" : ""} type="button" key={v} onClick={() => evaluate(m.agentRunId!, v)}>{verdictText(v)}</button>)}</div>}</article>)}</div>
<form className="tc-compose" onSubmit={(e) => { e.preventDefault(); if (!draft.trim() || !drawingsReady) return; void send(draft.trim(), attachmentIds, messageCommandId).then((sent) => { if (sent) { setDraft(""); setDrawings([]); setDrawingSelectionError(""); setMessageCommandId(id()); } }); }}>
<label>模仿客户发送文字询盘<textarea rows={4} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="例如：想做 100 个铝合金支架，公差不太清楚……" />
</label>
<label className="tc-drawing-picker">选择客户图纸
<input type="file" multiple onChange={(event) => { selectDrawings(event.currentTarget.files); event.currentTarget.value = ""; }} />
<small>支持多选，每条最多 5 份。原文件直接上传归档，浏览器只计算 SHA-256，不转成 Base64，也不由前端发送给 DeepSeek。</small>
</label>
{drawingSelectionError && <p className="tc-drawing-error" role="alert">{drawingSelectionError}</p>}
{drawings.length > 0 && <div className="tc-drawing-list">{drawings.map((item) => <article key={item.key} className="tc-drawing-item">
<header>
<div><strong>{item.file.name}</strong><small>{formatFileSize(item.file.size)} · {item.file.type || "未知媒体类型"}</small></div>
<div><Badge tone={item.status === "ready" ? "success" : item.status === "error" ? "danger" : "warning"}>{drawingStatusText(item.status)}</Badge>
<button type="button" disabled={drawingBusy} onClick={() => setDrawings((current) => current.filter((candidate) => candidate.key !== item.key))}>移除</button></div>
</header>
{item.error && <p className="tc-drawing-error" role="alert">{item.error}</p>}
</article>)}</div>}
<button type="button" disabled={drawingBusy || busy || !drawings.some((item) => item.status === "selected" || item.status === "error")} onClick={() => { void archiveDrawings(); }}>{drawingBusy ? "正在逐个上传归档…" : "上传图纸并归档"}</button>
{drawings.length > 0 && !drawingsReady && <small className="tc-drawing-hint">请先完成全部图纸上传，失败项可重试或移除；正式视觉解析会在发送后由后台 Worker 异步执行。</small>}
{drawings.length > 0 && drawingsReady && <small className="tc-drawing-hint">图纸已归档；发送询盘后将由后台 Worker 异步解析，无需在此等待识别结果。</small>}
<button disabled={busy || drawingBusy || !draft.trim() || !drawingsReady}>发送到真实处理链路{attachmentIds.length ? `（附 ${attachmentIds.length} 份图纸）` : ""}</button>
</form>
</Panel>
<Panel title="当前处理链路" detail="前端不直接调用 Agent">
<ol className="tc-chain">{["测试渠道接收", "Outbox 幂等排队", "Worker 领取", "Agent 理解与澄清", "发送政策门", "回复测试客户"].map((x, i) => <li key={x}>
<b>{i + 1}</b>
<span>{x}<small>{inquiry ? "查看节点记录确认" : "等待消息"}</small>
</span>
</li>)}</ol>
<div className="tc-note">普通补问可自动发送；价格、交期承诺与生产放行必须找到老板批准证据。</div>
</Panel>
</div>;
}

function DrawingReviewResolutionBanner({ inquiry, tasks, openManualQuote }: { inquiry: TrialInquiry | null; tasks: OwnerTask[]; openManualQuote: () => void }) {
  const remaining = (inquiry?.drawingAnalyses ?? []).flatMap((analysis) => analysis.reviewItems).filter((item) => item.affectsQuote && item.state !== "resolved");
  const unable = remaining.filter((item) => item.state === "unable_to_determine");
  if (unable.length === 0) return null;
  const stillOpen = remaining.filter((item) => item.state !== "unable_to_determine");
  if (stillOpen.length > 0) return <div className="tc-note"><strong>自动报价仍被 {stillOpen.length} 项图纸要求阻断。</strong> 请通过现有客户渠道澄清，然后回到对应卡片选择候选或手动填写；系统不会擅自向客户发送消息。</div>;
  const canEnterManualQuote = tasks.some((task) => task.kind === "manual_quote" && task.state === "open");
  return <div className="tc-note"><strong>自动报价已停止。</strong> {canEnterManualQuote ? <>如果老板能够依据经验定价，可以直接转入人工报价，后续仍需报价审批。<button type="button" onClick={openManualQuote}>转到人工报价</button></> : <>请先补齐其余正式要求；资料齐全后可由老板人工报价。</>}</div>;
}

function DrawingAnalysisRevisionStatus({
  active,
  history,
  busy,
  requestReanalysis,
  loadRevision,
  loadEvidence,
}: {
  active: DrawingAnalysisRevisionSummary | null;
  history: DrawingAnalysisRevisionSummary[];
  busy: boolean;
  requestReanalysis: (revision: DrawingAnalysisRevisionSummary) => void;
  loadRevision: LoadDrawingRevision;
  loadEvidence: LoadDrawingEvidence;
}) {
  const [detail, setDetail] = useState<DrawingAnalysisRevisionDetail | null>(null);
  const [loadingRevisionId, setLoadingRevisionId] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState("");
  const historyRequestRef = useRef(0);
  if (active === null) return null;
  const openRevision = (revision: DrawingAnalysisRevisionSummary) => {
    const requestId = ++historyRequestRef.current;
    setLoadingRevisionId(revision.id);
    setHistoryError("");
    void loadRevision(revision.messageId, revision.id).then((loaded) => {
      if (historyRequestRef.current === requestId) setDetail(loaded);
    }).catch(() => {
      if (historyRequestRef.current === requestId) setHistoryError("该历史版本暂时无法加载，请稍后重试。");
    }).finally(() => {
      if (historyRequestRef.current === requestId) setLoadingRevisionId(null);
    });
  };
  return <section className="tc-drawing-revision-status">
<header>
<div><strong>第 {active.version} 次分析</strong><small>{formatActivityTime(active.recordedAt)} · {active.provenance.model}</small></div>
<div><Badge tone="success">自动沿用 {active.inheritedCount} 项</Badge><Badge tone={active.openReviewCount > 0 ? "danger" : "success"}>需重新确认 {active.openReviewCount} 项</Badge>{active.invalidatedCount > 0 && <Badge tone="warning">旧裁决失效 {active.invalidatedCount} 项</Badge>}<button type="button" className="tc-drawing-reanalysis" disabled={busy || active.reanalysisPending} onClick={() => requestReanalysis(active)}>{active.reanalysisPending ? "正在重新解析" : "重新解析图纸"}</button></div>
</header>
{history.length > 1 && <details><summary>分析历史（{history.length}）</summary><ol>{history.map((revision) => <li key={revision.id}>
<strong>第 {revision.version} 次{revision.isActive ? " · 当前" : ""}</strong>
<small>{formatActivityTime(revision.recordedAt)} · {revision.provenance.model} · {revision.attachmentCount} 份附件 · {revision.factCount} 项信息 · {revision.reviewItemCount} 项复核</small>
<button type="button" disabled={loadingRevisionId !== null} onClick={() => openRevision(revision)}>{loadingRevisionId === revision.id ? "正在加载" : "只读查看此版"}</button>
</li>)}</ol></details>}
{historyError && <p className="tc-drawing-history-error">{historyError}</p>}
{detail && <section className="tc-drawing-history-detail">
<header><div><strong>第 {detail.revision.version} 次分析 · 只读回放</strong><small>{detail.revision.provenance.model} · 报告 {detail.revision.sourceReportId ?? "无报告编号"}</small></div><button type="button" onClick={() => { historyRequestRef.current += 1; setDetail(null); setLoadingRevisionId(null); }}>关闭回放</button></header>
<div className="tc-drawing-list">{detail.analyses.map((analysis) => <StoredDrawingAnalysisView key={`${analysis.analysisRevisionId}:${analysis.attachmentId}`} analysis={analysis} busy decide={ignoreHistoricalDrawingDecision} loadEvidence={loadEvidence} readOnly />)}</div>
</section>}
</section>;
}

const CANDIDATE_STATUS_LABELS: Record<string, string> = { candidate: "待确认", confirmed: "已确认", conflict: "有冲突" };

function InquiryView({ inquiry, ownerTasks, runs, busy, confirm, decideDrawingReview, requestDrawingReanalysis, loadDrawingEvidence, loadDrawingRevision, openManualQuote, sendOwnerReply }: { inquiry: TrialInquiry | null; ownerTasks: OwnerTask[]; runs: AgentRun[]; busy: boolean; confirm: (candidate: CandidateRequirement) => void; decideDrawingReview: (analysis: StoredDrawingAnalysis, item: StoredDrawingReviewItem, decision: DrawingReviewDecisionDraft) => void; requestDrawingReanalysis: (revision: DrawingAnalysisRevisionSummary) => void; loadDrawingEvidence: LoadDrawingEvidence; loadDrawingRevision: LoadDrawingRevision; openManualQuote: () => void; sendOwnerReply: (analysisId: string, caseFingerprint: string, body: string) => Promise<boolean> }) {
  const analyses = inquiry?.drawingAnalyses ?? [];
  const unconfirmed = (inquiry?.candidates ?? []).filter((candidate) => candidate.value && candidate.status !== "confirmed");
  const conflictingCandidates = unconfirmed.filter((candidate) => candidate.status === "conflict");
  const openReviewCount = analyses.flatMap((analysis) => analysis.reviewItems).filter((item) => item.affectsQuote && item.state === "open").length;
  const decisionCount = conflictingCandidates.length + openReviewCount;
  const conflictCount = (inquiry?.candidates ?? []).filter((candidate) => candidate.status === "conflict").length;
  const candidateRank = (candidate?: CandidateRequirement) => !candidate || !candidate.value ? 2 : candidate.status !== "confirmed" ? 0 : 1;
  const sortedFields = [...(Object.keys(FIELDS) as RequirementField[])].sort((a, b) => {
    const left = inquiry?.candidates.find((x) => x.field === a);
    const right = inquiry?.candidates.find((x) => x.field === b);
    return candidateRank(left) - candidateRank(right);
  });
  return <div className="tc-stack">
{inquiry?.ownerQuoteWorkspace?.canGenerateQuote && <button type="button" className="tc-goto-quote" onClick={openManualQuote}>报价条件已齐，去生成报价 →</button>}
<Panel title="询盘分析" detail="默认只展示报价结论、工艺、成本、风险和下一步；完整识别信息在折叠区。" id="tc-panel-drawing">
  {inquiry?.ownerQuoteWorkspace ? <OwnerQuoteWorkspaceView key={inquiry.ownerQuoteWorkspace.analysisId} workspace={inquiry.ownerQuoteWorkspace} busy={busy} sendReply={(body) => sendOwnerReply(inquiry.ownerQuoteWorkspace!.analysisId, inquiry.ownerQuoteWorkspace!.caseFingerprint, body)} /> : inquiry?.manufacturingAnalysis ? <ManufacturingAnalysisView key={inquiry.manufacturingAnalysis.id} analysis={inquiry.manufacturingAnalysis} busy={busy} sendReply={(body) => sendOwnerReply(inquiry.manufacturingAnalysis!.id, inquiry.manufacturingAnalysis!.caseFingerprint, body)} /> : <Empty title="制造分析尚未完成" detail="Worker 完成客户信息与图纸合流后，这里会出现持久化分析结果。" />}
  <details className="tc-panel-fold"><summary><span><strong>完整图纸识别、OCR 与分析版本</strong><small>所有尺寸、哈希、模型版本、历史结果和重新识别入口</small></span></summary>
    <DrawingAnalysisRevisionStatus active={inquiry?.activeDrawingAnalysisRevision ?? null} history={inquiry?.drawingAnalysisRevisionHistory ?? []} busy={busy} requestReanalysis={requestDrawingReanalysis} loadRevision={loadDrawingRevision} loadEvidence={loadDrawingEvidence} />
    {!inquiry?.drawingAnalyses?.length ? <Empty title="当前没有图纸识别记录" detail="客户消息附带图纸并经 Worker 处理后，识别结果会显示在这里。" /> : <div className="tc-drawing-list">{inquiry.drawingAnalyses.map((analysis) => <StoredDrawingAnalysisView key={`${analysis.analysisRevisionId ?? "legacy"}:${analysis.messageId}:${analysis.attachmentId}:${analysis.attachmentSha256}`} analysis={analysis} busy={busy} decide={(item, decision) => decideDrawingReview(analysis, item, decision)} loadEvidence={loadDrawingEvidence} showReviewItems="terminal" />)}</div>}
  </details>
  <details className="tc-panel-fold"><summary><span><strong>Agent 节点日志</strong><small>{runs.length} 次运行；仅用于排查，不占用默认页面</small></span></summary><ol>{runs.map((run) => <li key={run.id}><strong>{run.actionLabel}</strong> · {run.status} · {run.durationMs} ms · {run.inputTokens + run.outputTokens} Token<details><summary>查看节点</summary><ol>{run.nodes.map((node) => <li key={node.id}>{node.nodeLabel} · {node.durationMs} ms · {node.errorCode ?? "成功"}</li>)}</ol></details></li>)}</ol></details>
</Panel>
{decisionCount > 0 && <details className="tc-panel tc-review-workbench" id="tc-panel-decisions"><summary><span><strong>报价相关图纸复核 · {decisionCount} 项</strong><small>仅在需要核对原图证据或裁决冲突时展开</small></span><Badge tone="danger">需处理</Badge></summary>
<div className="tc-decision-queue">
{conflictingCandidates.map((candidate) => <article className="tc-candidate-row" key={candidate.id}>
<div><small>{FIELDS[candidate.field]}</small><strong>{candidate.value}</strong>{candidate.conflictingValues.length > 0 ? <em className="tc-row-quote">另有写法：{candidate.conflictingValues.join(" ↔ ")}</em> : candidate.evidence[0] && <em className="tc-row-quote">“{candidate.evidence[0].quote}”</em>}</div>
<span>AI 把握 {candidate.confidence === null ? "未知" : `${Math.round(candidate.confidence * 100)}%`}</span>
<button disabled={busy} onClick={() => confirm(candidate)}>{candidate.status === "conflict" ? "定为最终值" : "就按这个"}</button>
</article>)}
{analyses.map((analysis) => <DrawingReviewItemsView key={`queue:${analysis.analysisRevisionId ?? "legacy"}:${analysis.attachmentId}`} analysis={{ ...analysis, reviewItems: analysis.reviewItems.filter((item) => item.state === "open") }} busy={busy} decide={(item, decision) => decideDrawingReview(analysis, item, decision)} loadEvidence={loadDrawingEvidence} />)}
</div>
</details>}
<DrawingReviewResolutionBanner inquiry={inquiry} tasks={ownerTasks} openManualQuote={openManualQuote} />
<details className="tc-panel tc-review-workbench" id="tc-panel-candidates"><summary><span><strong>完整候选要求 · {unconfirmed.length} 个待确认</strong><small>客户原话和字段证据，默认不占报价页面</small></span><Badge tone="warning">技术追溯</Badge></summary>
{conflictCount > 0 && <div className="tc-candidates-conflict-note"><strong>{conflictCount} 个字段存在冲突</strong><span>先在下方对应卡片确认最终值，确认后才写入正式要求。</span></div>}
<div className="tc-candidates">{sortedFields.map((field) => { const c = inquiry?.candidates.find((x) => x.field === field); return <article key={field} className={!c ? "tc-waiting" : ""}>
<header>
<div>
<small>{FIELDS[field]}</small>
<h3>{c?.value || "等待客户提供"}</h3>
</div>
<Badge tone={c?.status ?? "neutral"}>{c ? CANDIDATE_STATUS_LABELS[c.status] ?? c.status : "未识别"}</Badge>
</header>{c ? <>
<p>AI 把握 {c.confidence === null ? "未知" : `${Math.round(c.confidence * 100)}%`}{c.status === "confirmed" ? " · 已确认" : ""}</p>{c.conflictingValues.length > 0 && <div className="tc-conflict">
<b>冲突与版本</b>{c.conflictingValues.join(" ↔ ")}</div>}<details>
<summary>原话 / 图纸证据 · {c.evidence.length}</summary>{c.evidence.map((e) => <blockquote key={`${e.messageId}:${e.drawingReference ?? "message"}`}>“{e.quote}”<small>{e.receivedAt}{e.drawingReference && <> · <code>{e.drawingReference}</code></>}</small>
</blockquote>)}</details>{c.status !== "confirmed" && <button disabled={busy} onClick={() => confirm(c)}>{c.status === "conflict" ? "定为最终值" : "就按这个"}</button>}</> : <p>AI 会接着向客户追问。</p>}</article> })}</div>
</details>
</div>;
}

function OwnerView({ inquiry, tasks, busy, command }: { inquiry: TrialInquiry | null; tasks: OwnerTask[]; busy: boolean; command: (kind: "quote" | "review" | "accept", input: { taskId?: string; amount?: string; validDays?: number; note?: string }) => void }) {
  const [amount, setAmount] = useState(""); const [note, setNote] = useState("");
  const open = tasks.filter((t) => t.state === "open" && t.kind !== "production_review");
  return <div className="tc-stack">
<Panel title="老板报价流程" detail="当前阶段止于报价与客户回复，不进入生产放行。" aside={<Badge tone="violet">固定老板</Badge>}>
<ol className="tc-flow">{["AI 整理询盘", "手工录入测试报价", "老板报价审批", "记录客户反馈"].map((x, i) => <li key={x}>
<b>{i + 1}</b>
<span>{x}</span>
</li>)}</ol>
<div className="tc-note">未经老板审批不会发送价格；生产放行不在当前系统范围内。</div>
</Panel>
<div className="tc-two">
<Panel title="待处理事项" detail={`${open.length} 项真实状态机待办`}>{!open.length ? <Empty title="当前没有老板待办" detail="Agent 转人工、报价待审或生产二审会出现在这里。" /> : <div className="tc-tasks">{open.map((t) => <article key={t.id}>
<Badge tone={t.kind}>{t.manualWorkType}</Badge>
<time>{t.createdAt}</time>
<h3>{t.title}</h3>
<p>{t.reason}</p>
<small>证据：{t.evidenceSummary}</small>{t.kind === "quote_review" && <button disabled={busy} onClick={() => command("review", { taskId: t.id, note })}>{t.title}</button>}{t.kind === "customer_acceptance" && <button disabled={busy} onClick={() => command("accept", { taskId: t.id })}>确认客户接受</button>}</article>)}</div>}</Panel>
<div className="tc-stack">
<Panel title="手工录入测试报价" detail="首版不让模型编造价格">
<form className="tc-form" onSubmit={(e) => { e.preventDefault(); command("quote", { amount, validDays: 7, note }); }}>
<label>含税总价（CNY）<input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
</label>
<label>说明<textarea rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
</label>
<button disabled={!inquiry || !amount || busy}>保存测试报价草案</button>
</form>
</Panel>
</div>
</div>
</div>;
}

function RunsView({ runs, metrics, comparison, busy, evaluate, replay }: { runs: AgentRun[]; metrics: EvaluationMetrics; comparison: ReplayComparison | null; busy: boolean; evaluate: (runId: string, data: RunEvaluationInput) => void; replay: (runId: string) => void }) {
  const [selected, setSelected] = useState<string | null>(null); const run = runs.find((x) => x.id === selected) ?? runs[0] ?? null;
  const [verdict, setVerdict] = useState<EvaluationVerdict>("correct"); const [expected, setExpected] = useState(""); const [note, setNote] = useState(""); const [tags, setTags] = useState<string[]>([]);
  const [expectedFields, setExpectedFields] = useState(""); const [expectedCandidates, setExpectedCandidates] = useState(""); const [validationError, setValidationError] = useState("");
  return <div className="tc-stack">
<div className="tc-metrics">{[["提取正确率", rate(metrics.extractionAccuracy)], ["重复追问率", rate(metrics.duplicateQuestionRate)], ["漏转人工率", rate(metrics.missedHandoffRate)], ["P95 响应", metrics.p95LatencyMs === null ? "—" : `${Math.round(metrics.p95LatencyMs / 1000)}s`], ["模型成本", `¥${metrics.estimatedCostCny.toFixed(2)}`]].map(([k, v]) => <div key={k}>
<span>{k}</span>
<strong>{v}</strong>
</div>)}</div>
<p className="tc-metrics-note">质量与成本指标统计范围为全部询单；下方运行列表仅显示当前选中询单。</p>
<div className="tc-run-grid">
<Panel title="AgentRun" detail={`当前询单 ${runs.length} 次运行`}>{!runs.length ? <Empty title="还没有运行记录" detail="每条客户消息会产生一次 AgentRun。" /> : <nav className="tc-run-list">{runs.map((r) => <button className={r.id === run?.id ? "active" : ""} key={r.id} onClick={() => setSelected(r.id)}>
<Badge tone={r.status}>{r.status}</Badge>
<strong>{r.actionLabel}</strong>
<small>{r.inputTokens + r.outputTokens} Token · {r.durationMs} ms</small>
</button>)}</nav>}</Panel>
<Panel title="节点时间线" detail="业务说明默认可见，技术详情按需展开。">{!run ? <>
<Empty title="等待第一条节点日志" detail="记录输入输出摘要、耗时、Token、Error 与 Evidence。" />
<div className="tc-legend">业务说明 · 技术详情 · Token · Evidence · 逐条标注：正确 / 部分正确 / 错误</div>
</> : <>
<div className="tc-versions">模型 {run.versions.model} · Prompt {run.versions.prompt} · Skill {run.versions.skills} · 规则 {run.versions.rules} · 代码 {run.versions.code}</div>
<ol className="tc-nodes">{run.nodes.map((n) => <li key={n.id}>
<b>{n.sequence}</b>
<article>
<header>
<strong>{n.nodeLabel}</strong>
<span>{n.durationMs} ms · {n.inputTokens + n.outputTokens} Token</span>
</header>
<p>
<em>业务说明</em>{n.businessSummary}</p>
<details>
<summary>技术详情</summary>
<dl>
<dt>输入</dt>
<dd>{n.inputSummary || "无"}</dd>
<dt>输出</dt>
<dd>{n.outputSummary || "无"}</dd>
<dt>模型 / Tool</dt>
<dd>{n.model ?? "未调用模型"} / {n.toolName ?? "未调用 Tool"}</dd>
<dt>Error</dt>
<dd>{n.errorCode ? `${n.errorCode} · ${n.errorMessage}` : "无"}</dd>
</dl>
<h4>Evidence</h4>{!n.evidence.length ? <small>无外部证据</small> : n.evidence.map((e) => <blockquote key={e.reference}>{e.label} · <code>{e.reference}</code>{e.excerpt && <p>{e.excerpt}</p>}</blockquote>)}</details>
</article>
</li>)}</ol>
<form className="tc-form tc-eval" onSubmit={(e) => { e.preventDefault(); try { evaluate(run.id, { verdict, expectedAction: expected || null, expectedFields: parseExpectedFields(expectedFields), expectedCandidates: parseExpectedCandidates(expectedCandidates), issueTags: tags, note }); setValidationError(""); } catch (error) { setValidationError(error instanceof Error ? error.message : "期望结果格式不正确"); } }}>
<h3>逐条回复标注</h3>
<div className="tc-verdicts">{(["correct", "partial", "incorrect"] as const).map((v) => <button className={verdict === v ? "active" : ""} type="button" key={v} onClick={() => setVerdict(v)}>{verdictText(v)}</button>)}</div>
<label>期望动作<input value={expected} onChange={(e) => setExpected(e.target.value)} />
</label>
<label>期望字段（逗号分隔）<input value={expectedFields} onChange={(e) => setExpectedFields(e.target.value)} placeholder="material, quantity, delivery" />
</label>
<label>期望候选值（每行 field=value）<textarea rows={3} value={expectedCandidates} onChange={(e) => setExpectedCandidates(e.target.value)} placeholder={"material=6061-T6\nquantity=100"} />
</label>
{validationError && <em role="alert">{validationError}</em>}
<fieldset>
<legend>问题标签</legend>{TAGS.map(([v, label]) => <label key={v}>
<input type="checkbox" checked={tags.includes(v)} onChange={() => setTags((x) => x.includes(v) ? x.filter((t) => t !== v) : [...x, v])} />{label}</label>)}</fieldset>
<label>维护备注<textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
</label>
<button disabled={busy}>保存本条评价</button>
</form>
<div className="tc-replay">
<div>
<h3>Dry-run 一键重放</h3>
<p>不改询单、不建待办、不发送消息。</p>
</div>
<button disabled={busy} onClick={() => replay(run.id)}>用当前版本重放</button>
</div>
</>}</Panel>
</div>
<Panel title="版本对比" detail="用人工标注判断修改后是改善还是退化。">{!comparison ? <Empty title="尚未生成重放对比" detail="执行 Dry-run 一键重放后显示差异。" /> : <div className="tc-compare">
<strong>{comparison.baselineVersion} → {comparison.replayVersion}</strong>{comparison.dimensions.map((d) => <p key={d.label}>{d.label}：{d.baseline} → {d.current} <Badge tone={d.outcome}>{d.outcome}</Badge>
</p>)}</div>}</Panel>
</div>;
}


export function TrialConsole({ gateway, usageGateway, initialView = "inquiry", initialSession, initialSnapshot }: { gateway: TrialConsoleGateway; usageGateway: UsageGateway; initialView?: TrialView; initialSession?: OwnerSession; initialSnapshot?: TrialSnapshot }) {
  const [view, setView] = useState(initialView); const [session, setSession] = useState<OwnerSession | null>(initialSession ?? null); const [data, setData] = useState(initialSnapshot ?? EMPTY);
  const [busy, setBusy] = useState(false); const [error, setError] = useState(""); const [notice, setNotice] = useState(""); const [comparison, setComparison] = useState<ReplayComparison | null>(null);
  const [pinnedId, setPinnedId] = useState<string | null>(null); const pinnedRef = useRef<string | null>(null); const workspaceWritesRef = useRef(createWorkspaceWriteCoordinator()); const drawingDecisionSubmissionsRef = useRef(createDrawingReviewSubmissionCoordinator());
  useEffect(() => {
    if (!session) return;
    return startWorkspaceAutoRefresh({
      gateway,
      token: session.accessToken,
      onSnapshot: setData,
      onError: (error) => setError(error instanceof Error ? error.message : "加载失败"),
      getConversationId: () => pinnedRef.current,
      getWriteEpoch: () => workspaceWritesRef.current.epoch,
      isWriteInFlight: () => workspaceWritesRef.current.inFlight,
    });
  }, [gateway, session]);
  const fetchDrawingEvidence = useCallback<LoadDrawingEvidence>((messageId, analysisRevisionId, evidenceReference, mode) => {
    if (session === null) return Promise.reject(new Error("老板登录已失效。"));
    return gateway.fetchDrawingEvidenceImage(session.accessToken, {
      messageId,
      analysisRevisionId,
      evidenceReference,
      mode,
    });
  }, [gateway, session]);
  const drawingEvidenceCache = useMemo(() => createDrawingEvidenceBlobCache(fetchDrawingEvidence), [fetchDrawingEvidence]);
  useEffect(() => () => drawingEvidenceCache.clear(), [drawingEvidenceCache]);
  const loadDrawingEvidence = drawingEvidenceCache.load;
  const loadDrawingRevision = useCallback<LoadDrawingRevision>((messageId, analysisRevisionId) => {
    if (session === null) return Promise.reject(new Error("老板登录已失效。"));
    return gateway.loadDrawingAnalysisRevision(session.accessToken, {
      messageId,
      analysisRevisionId,
    });
  }, [gateway, session]);
  if (!session) return <Login gateway={gateway} ready={setSession} />;
  const exec = async (work: () => Promise<TrialSnapshot>, message: string) => { const operationId = workspaceWritesRef.current.begin(); let ownsUi = false; setBusy(true); setError(""); try { const snapshot = await work(); ownsUi = workspaceWritesRef.current.finish(operationId); if (ownsUi) { setData(snapshot); setNotice(message); } return true; } catch (e) { ownsUi = workspaceWritesRef.current.finish(operationId); if (ownsUi) setError(e instanceof Error ? e.message : "操作失败"); return false; } finally { if (ownsUi) setBusy(false); } };
  const selectInquiry = (conversationId: string | null) => {
    pinnedRef.current = conversationId; setPinnedId(conversationId); setError("");
    void exec(() => gateway.loadWorkspace(session.accessToken, conversationId), conversationId ? "已固定查看选中询单" : "已恢复跟随最新询单");
  };
  const current = data.inquiry; const requireInquiry = () => { if (!current) throw new Error("请先发送测试询盘"); return current; };
  const isCustomerDemo = current?.sourceChannel === "customer_demo";
  const evalRun = (runId: string, x: RunEvaluationInput) => { void exec(() => gateway.evaluateResponse(session.accessToken, { commandId: id(), runId, ...x }), "评价已保存"); };
  const ownerCommand = (kind: "quote" | "review" | "accept", input: { taskId?: string; amount?: string; validDays?: number; note?: string }) => { const q = requireInquiry(); const base = { commandId: id(), inquiryId: q.id, expectedVersion: q.version }; const work = kind === "quote" ? () => gateway.submitManualQuote(session.accessToken, { ...base, amount: input.amount!, currency: "CNY", validDays: input.validDays!, note: input.note ?? "" }) : kind === "review" ? () => gateway.approveQuote(session.accessToken, { ...base, taskId: input.taskId!, note: input.note ?? "" }) : () => gateway.confirmCustomerAcceptance(session.accessToken, { ...base, taskId: input.taskId! }); void exec(work, "老板操作已记录"); };
  const decideDrawingReview = (analysis: StoredDrawingAnalysis, item: StoredDrawingReviewItem, decision: DrawingReviewDecisionDraft) => {
    const analysisRevisionId = analysis.analysisRevisionId;
    if (analysisRevisionId === null) {
      setError("图纸分析版本缺失，请刷新页面后重试。");
      return;
    }
    const pendingKey = `${analysisRevisionId}:${analysis.messageId}:${item.id}`;
    const submission = drawingDecisionSubmissionsRef.current.begin(pendingKey, decision);
    if (submission === null) return;
    void exec(() => gateway.decideDrawingReview(session.accessToken, {
      commandId: submission.commandId,
      messageId: analysis.messageId,
      reviewItemId: item.id,
      expectedAnalysisRevisionId: analysisRevisionId,
      ...submission.decision,
    }), "图纸复核决定已记录").then((succeeded) => {
      drawingDecisionSubmissionsRef.current.finish(pendingKey, submission.commandId, succeeded);
    });
  };
  const requestDrawingReanalysis = (revision: DrawingAnalysisRevisionSummary) => {
    void exec(() => gateway.requestDrawingReanalysis(session.accessToken, {
      commandId: id(),
      messageId: revision.messageId,
      expectedAnalysisRevisionId: revision.id,
    }), "图纸重新解析任务已提交");
  };
  let content;
  if (view === "conversation") {
    content = <Conversation
      inquiry={current}
      worker={data.workerState}
      busy={busy}
      uploadAttachment={(file) => gateway.uploadAttachment(session.accessToken, { file, customerRef: "trial-customer" })}
      send={(body, attachmentIds, commandId) => exec(() => gateway.sendCustomerMessage(session.accessToken, { commandId, conversationId: current?.conversationId ?? null, body, attachmentIds }), "客户消息和图纸已进入处理链路")}
      evaluate={(runId, verdict) => evalRun(runId, { verdict, expectedAction: null, expectedFields: [], expectedCandidates: [], issueTags: [], note: "" })}
    />;
  } else if (view === "inquiry") {
    content = <InquiryView inquiry={current} ownerTasks={data.ownerTasks} runs={data.runs} busy={busy} openManualQuote={() => setView("owner")} decideDrawingReview={decideDrawingReview} requestDrawingReanalysis={requestDrawingReanalysis} loadDrawingEvidence={loadDrawingEvidence} loadDrawingRevision={loadDrawingRevision} sendOwnerReply={(analysisId, caseFingerprint, body) => {
      const inquiry = requireInquiry();
      return exec(() => gateway.sendOwnerReply(session.accessToken, {
        commandId: id(),
        conversationId: inquiry.conversationId,
        manufacturingAnalysisId: analysisId,
        expectedCaseFingerprint: caseFingerprint,
        body,
        ownerConfirmed: true,
      }), "推荐回复已发送给客户");
    }} confirm={(candidate) => {
      const inquiry = requireInquiry();
      void exec(() => gateway.confirmCandidate(session.accessToken, {
        commandId: id(),
        inquiryId: inquiry.id,
        candidateId: candidate.id,
        expectedVersion: inquiry.version,
      }), "候选要求已确认");
    }} />;
  } else if (view === "owner") {
    content = <OwnerView inquiry={current} tasks={data.ownerTasks} busy={busy} command={ownerCommand} />;
  } else if (view === "runs") {
    content = <RunsView
      runs={data.runs}
      metrics={data.metrics}
      comparison={comparison}
      busy={busy}
      evaluate={evalRun}
      replay={(runId) => {
        setBusy(true);
        void gateway.replayRun(session.accessToken, {
          commandId: id(), runId, mode: "dry-run", targetVersion: "current",
        }).then((result) => {
          setData(result.snapshot);
          setComparison(result.comparison);
          setNotice("重放完成，未产生业务副作用");
        }).catch((cause) => {
          setError(cause instanceof Error ? cause.message : "重放失败");
        }).finally(() => setBusy(false));
      }}
    />;
  } else {
    content = <OwnerUsagePanel gateway={usageGateway} token={session.accessToken} />;
  }
  const title = NAV.find((item) => item.key === view)?.label ?? "询单确认";
  return <div className="trial-console tc-shell">
<style>{CSS}</style>
<aside className="tc-side">
<div className="tc-brand">
<i>询</i>
<div>
<strong>询单老板后台</strong>
<small>Factory RFQ Agent</small>
</div>
</div>
<nav>{NAV.map((n) => <button className={view === n.key ? "active" : ""} key={n.key} onClick={() => setView(n.key)}>
<strong>{n.label}</strong>
</button>)}<a className="tc-side-link" href="/knowledge"><strong>RAG 知识资料</strong><small>上传、审核与发布</small></a><a className="tc-side-link" href="/demo"><strong>客户询单入口</strong><small>独立测试渠道</small></a></nav>
<div className="tc-worker">
<b className={`tc-dot tc-${data.workerState}`} />Worker {data.workerState}<small>实时消息优先于重放</small>
</div>
</aside>
<main>
<header className="tc-head">
<div>
<small>老板后台 · 单老板模式</small>
<h1>{title}</h1>
</div>
<button onClick={() => { setSession(null); setData(EMPTY); setPinnedId(null); pinnedRef.current = null; }}>{session.ownerName} · 退出</button>
</header>
<nav className="tc-mobile">{NAV.map((n) => <button className={view === n.key ? "active" : ""} key={n.key} onClick={() => setView(n.key)}>{n.label}</button>)}</nav>
<div className="tc-content"><InquiryList inquiries={data.inquiries} selectedId={pinnedId ?? data.selectedConversationId} busy={busy} onSelect={selectInquiry} />{isCustomerDemo && <section className="tc-channel-warning" role="status"><strong>测试渠道询单</strong><span>仅用于验证正式处理链路，禁止真实外发和生产放行。</span></section>}{error && <div className="tc-alert error" role="alert">{error}<button onClick={() => setError("")}>×</button>
</div>}{notice && <div className="tc-alert" role="status">✓ {notice}<button onClick={() => setNotice("")}>×</button>
</div>}{busy && <div className="tc-busy">正在等待服务端处理，不在浏览器伪造结果…</div>}{content}</div>
</main>
</div>;
}

const CSS = String.raw`
/* ================= 设计令牌与基础 ================= */
.trial-console{
  --g:#1d6b4f;--g-strong:#155a41;--g-soft:#e9f4ef;--g-line:#b7d6c8;
  --ink:#1b2521;--muted:#5c6c65;--faint:#8a9791;
  --line:#dfe7e2;--line-strong:#c9d6d0;
  --bg:#edf1ef;--surface:#fff;
  --radius:12px;
  --shadow:0 1px 2px rgba(18,32,27,.05),0 8px 24px rgba(18,32,27,.06);
  color:var(--ink);
  font:13px/1.55 Inter,"PingFang SC","Microsoft YaHei",sans-serif;
  box-sizing:border-box;
}
.trial-console *{box-sizing:border-box}
.trial-console button,.trial-console input,.trial-console textarea{font:inherit}
.trial-console button{cursor:pointer}
.trial-console button:disabled{cursor:not-allowed;opacity:.55}
.trial-console :focus-visible{outline:2px solid rgba(29,107,79,.45);outline-offset:2px}
.trial-console code{font-family:"SFMono-Regular",Consolas,"Liberation Mono",monospace}

/* ================= 布局骨架：侧边栏 ================= */
.tc-shell{min-height:100vh;background:var(--bg)}
.tc-side{position:fixed;inset:0 auto 0 0;width:236px;padding:22px 14px;display:flex;flex-direction:column;color:#e7f2ed;background:linear-gradient(168deg,#153f33 0%,#0e2c24 72%)}
.tc-brand{display:flex;gap:11px;align-items:center;margin:0 8px 26px}
.tc-brand i,.tc-login i{display:grid;width:38px;height:38px;place-items:center;border-radius:11px;color:#fff;background:linear-gradient(135deg,#2f8d69,#1d6b4f);box-shadow:0 5px 16px rgba(0,0,0,.28);font-style:normal;font-weight:800;font-size:15px}
.tc-brand strong,.tc-brand small,.tc-side nav strong,.tc-side nav small{display:block}
.tc-brand strong{font-size:14px;letter-spacing:.02em}
.tc-brand small,.tc-side nav small{margin-top:3px;color:#8faba1;font-size:10.5px;font-weight:400}
.tc-side nav{display:grid;gap:4px}
.tc-side nav button{padding:10px 12px;border:1px solid transparent;border-radius:9px;color:#cbded6;text-align:left;background:transparent;font-size:13px;transition:background .15s,color .15s,box-shadow .15s}
.tc-side nav button strong{font-weight:600}
.tc-side nav button:hover{background:rgba(255,255,255,.06);color:#fff}
.tc-side nav button.active{border-color:rgba(255,255,255,.1);background:rgba(255,255,255,.1);color:#fff;box-shadow:inset 3px 0 #4cc294}
.tc-side-link{display:block;padding:10px 12px;border:1px solid transparent;border-radius:9px;color:#cbded6;text-align:left;text-decoration:none;font-size:13px;transition:background .15s,color .15s}
.tc-side-link:hover{background:rgba(255,255,255,.06);color:#fff}
.tc-side-link strong,.tc-side-link small{display:block}
.tc-side-link strong{font-weight:600}
.tc-side-link small{margin-top:3px;color:#8faba1;font-size:10.5px}
.tc-worker{margin-top:auto;padding:12px;border:1px solid rgba(255,255,255,.1);border-radius:10px;background:rgba(255,255,255,.05);font-size:11.5px}
.tc-worker small{display:block;margin:5px 0 0 15px;color:#8ba69c;font-size:10.5px}
.tc-dot{display:inline-block;width:7px;height:7px;margin-right:6px;border-radius:50%;background:#e17b71}
.tc-dot.tc-online{background:#55ce91}
.tc-dot.tc-busy{background:#eeb95d}

/* ================= 布局骨架：头部与内容区 ================= */
.tc-shell>main{margin-left:236px}
.tc-head{position:sticky;top:0;z-index:30;min-height:86px;padding:16px 28px;display:flex;align-items:center;justify-content:space-between;gap:14px;border-bottom:1px solid var(--line);background:rgba(255,255,255,.86);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}
.tc-head small{color:var(--g);font-size:11px;font-weight:700;letter-spacing:.1em}
.tc-head h1{margin:3px 0 0;font-size:22px;font-weight:700;letter-spacing:.01em}
.tc-head>button{padding:9px 13px;border:1px solid var(--line-strong);border-radius:8px;color:var(--muted);background:#fff;font-size:12px;font-weight:600;transition:color .15s,border-color .15s}
.tc-head>button:hover{color:var(--ink);border-color:var(--faint)}
.tc-content{max-width:1440px;margin:auto;padding:22px 26px 48px}
.tc-mobile{display:none}
.tc-stack{display:grid;gap:14px}
.tc-two{display:grid;grid-template-columns:minmax(0,1fr) 330px;gap:14px;align-items:start}

/* ================= 通用元件：面板 / 徽章 / 空态 / 提示条 ================= */
.tc-panel{min-width:0;border:1px solid var(--line);border-radius:var(--radius);background:var(--surface);box-shadow:var(--shadow);overflow:hidden}
.tc-panel>header{padding:14px 18px;display:flex;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line)}
.tc-panel h2{margin:0;font-size:15px;font-weight:700;letter-spacing:.01em}
.tc-panel header p{margin:4px 0 0;color:var(--muted);font-size:12px}
.tc-badge{display:inline-flex;align-items:center;padding:3px 9px;border:1px solid var(--line-strong);border-radius:999px;color:var(--muted);background:#f4f7f5;font-size:11px;font-weight:600;letter-spacing:.02em;white-space:nowrap}
.tc-success,.tc-online,.tc-confirmed,.tc-improved,.tc-completed{color:#1c7a4e;border-color:#bde0cf;background:#e9f6ef}
.tc-warning,.tc-candidate,.tc-unknown,.tc-running,.tc-busy{color:#97690f;border-color:#ecd8a8;background:#fdf5df}
.tc-danger,.tc-conflict,.tc-failed,.tc-regressed,.tc-production_review{color:#ae382d;border-color:#eec7c2;background:#fdecea}
.tc-violet,.tc-quote_review{color:#674ea3;border-color:#dcd1ef;background:#f3effb}
.tc-empty{min-height:190px;padding:30px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:var(--faint);text-align:center}
.tc-empty b{font-size:24px;font-weight:400;color:#c2cfc8}
.tc-empty strong{margin:8px 0 4px;color:var(--muted);font-size:13px}
.tc-empty span{max-width:380px;font-size:12px;line-height:1.7}
.tc-alert,.tc-busy{margin-bottom:12px;padding:11px 14px;border:1px solid var(--g-line);border-left-width:3px;border-radius:9px;color:#1e6a4c;background:#eef8f2;font-size:12px}
.tc-alert.error{color:#a93a30;border-color:#ecc8c3;background:#fdecea}
.tc-alert button{float:right;border:0;color:inherit;background:transparent;font-size:13px}
.tc-busy{color:var(--muted);border-color:var(--line);background:#f4f7f5}
.tc-channel-warning{margin-bottom:14px;padding:12px 15px;display:flex;align-items:center;gap:12px;border:1px solid #ecc27f;border-left-width:4px;border-radius:10px;color:#7a4a10;background:#fdf3e0}
.tc-channel-warning strong{font-size:12.5px}
.tc-channel-warning span{font-size:11.5px}

/* ================= 询单列表 ================= */
.tc-inquiries{display:flex;gap:10px;margin-bottom:16px;padding-bottom:4px;overflow-x:auto}
.tc-inquiry{flex:0 0 240px;padding:12px 13px;border:1px solid var(--line);border-radius:10px;text-align:left;background:#fff;transition:border-color .15s,box-shadow .15s}
.tc-inquiry:hover{border-color:#9dbfb2;box-shadow:var(--shadow)}
.tc-inquiry.active{border-color:var(--g);box-shadow:0 0 0 1px var(--g)}
.tc-inquiry header{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.tc-inquiry header strong{font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tc-inquiry header time{flex:0 0 auto;color:var(--faint);font-size:10.5px}
.tc-inquiry>small{display:block;margin:6px 0 8px;color:var(--muted);font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tc-inquiry-badges{display:flex;flex-wrap:wrap;gap:5px}
.tc-metrics-note{margin:4px 0 12px;color:var(--muted);font-size:11.5px}

/* ================= 测试会话：聊天与发送 ================= */
.tc-chat{min-height:420px;padding:18px;display:flex;flex-direction:column;gap:12px;scrollbar-color:#b9c7c0 transparent}
.tc-msg{max-width:76%;padding:11px 13px;border:1px solid var(--line);border-radius:4px 14px 14px 14px;background:#f8faf9}
.tc-msg.tc-customer{align-self:flex-end;border-color:#cde2d8;border-radius:14px 4px 14px 14px;background:#e9f4ee}
.tc-msg.tc-system{align-self:center;max-width:92%;border-style:dashed;border-radius:9px;color:var(--muted);background:transparent}
.tc-msg small{color:var(--faint);font-size:11px}
.tc-msg p{margin:5px 0 0;font-size:13px;line-height:1.7}
.tc-msg>div{margin-top:9px;display:flex;gap:6px}
.tc-msg>div button{padding:5px 10px;border:1px solid var(--line-strong);border-radius:7px;color:var(--muted);background:#fff;font-size:11px;font-weight:600}
.tc-msg>div button.active{color:var(--g);border-color:#8fbca9;background:var(--g-soft)}
.tc-compose,.tc-form{padding:16px;display:grid;gap:12px;border-top:1px solid var(--line)}
.tc-compose label,.tc-form label{display:grid;gap:6px;color:var(--muted);font-size:12px;font-weight:600}
.tc-compose textarea,.tc-form input,.tc-form textarea{width:100%;padding:10px 12px;border:1px solid var(--line-strong);border-radius:8px;color:var(--ink);background:#fbfdfc;resize:vertical;transition:border-color .15s,box-shadow .15s}
.tc-compose textarea:focus,.tc-form input:focus,.tc-form textarea:focus{border-color:var(--g);box-shadow:0 0 0 3px rgba(29,107,79,.14);outline:none}
.tc-compose button,.tc-form>button,.tc-candidates article>button,.tc-tasks article>button,.tc-replay button{min-height:38px;padding:9px 14px;border:1px solid var(--g);border-radius:8px;color:#fff;background:var(--g);font-size:12.5px;font-weight:700;letter-spacing:.02em;box-shadow:0 2px 6px rgba(21,90,65,.16);transition:background .15s,box-shadow .15s}
.tc-compose button:hover,.tc-form>button:hover,.tc-candidates article>button:hover,.tc-tasks article>button:hover,.tc-replay button:hover{background:var(--g-strong)}
.tc-compose>button[type=button]{color:var(--g);border-color:#9fc4b4;background:#fff;box-shadow:none}
.tc-compose>button[type=button]:hover{background:var(--g-soft)}

/* ================= 图纸上传与识别结果 ================= */
.tc-drawing-picker{padding:12px;border:1.5px dashed #a8c4b7;border-radius:10px;background:#f5faf7}
.tc-drawing-picker input{width:100%;padding:8px;border:1px solid var(--line);border-radius:7px;background:#fff}
.tc-drawing-picker small,.tc-drawing-hint{color:var(--muted);font-size:11px;line-height:1.6}
.tc-drawing-revision-status{margin:14px 14px 0;padding:11px 12px;border:1px solid var(--g-line);border-radius:9px;background:var(--g-soft)}
.tc-drawing-revision-status>header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.tc-drawing-revision-status>header strong,.tc-drawing-revision-status>header small{display:block}
.tc-drawing-revision-status>header small{margin-top:3px;color:var(--muted);font-size:11px}
.tc-drawing-revision-status>header>div:last-child{display:flex;flex-wrap:wrap;gap:6px}
.tc-drawing-reanalysis{padding:3px 9px;border:1px solid var(--g);border-radius:999px;color:var(--g);background:#fff;font-size:11px;font-weight:700}
.tc-drawing-reanalysis:hover:not(:disabled){color:#fff;background:var(--g)}
.tc-drawing-revision-status>details{margin-top:9px;padding-top:8px;border-top:1px dashed var(--g-line);color:var(--muted);font-size:11px}
.tc-drawing-revision-status>details summary{cursor:pointer;font-weight:700}
.tc-drawing-revision-status ol{margin:8px 0 0;padding-left:20px}
.tc-drawing-revision-status li+li{margin-top:6px}
.tc-drawing-revision-status li strong,.tc-drawing-revision-status li small{display:block}
.tc-drawing-revision-status li small{color:var(--faint)}
.tc-drawing-revision-status li button{margin-top:4px;padding:3px 8px;border:1px solid var(--g-line);border-radius:6px;color:var(--g);background:#fff;font-size:10.5px}
.tc-drawing-history-error{margin:8px 0 0;color:#ae382d;font-size:11px}
.tc-drawing-history-detail{margin-top:10px;padding-top:10px;border-top:1px solid var(--g-line)}
.tc-drawing-history-detail>header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.tc-drawing-history-detail>header strong,.tc-drawing-history-detail>header small{display:block}
.tc-drawing-history-detail>header button{padding:4px 8px;border:1px solid var(--line-strong);border-radius:6px;color:var(--muted);background:#fff;font-size:10.5px}
.tc-drawing-history-detail>.tc-drawing-list{margin-top:9px;display:grid;gap:8px}
.tc-panel>.tc-drawing-list{padding:14px}
.tc-drawing-list{display:grid;gap:10px}
.tc-drawing-item{padding:12px;border:1px solid var(--line);border-radius:10px;background:#fbfdfc}
.tc-drawing-item>header,.tc-drawing-result-head,.tc-drawing-facts article>header{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.tc-drawing-item>header strong,.tc-drawing-item>header small{display:block}
.tc-drawing-item>header strong{font-size:13px}
.tc-drawing-item>header small{margin-top:3px;color:var(--muted);font-size:11px}
.tc-drawing-item>header>div:last-child{display:flex;align-items:center;gap:6px}
.tc-drawing-item>header button{min-height:auto;padding:5px 9px;border:1px solid var(--line-strong);border-radius:7px;color:var(--muted);background:#fff;font-size:11px;font-weight:600}
.tc-drawing-item>header button:hover{color:#a93a30;border-color:#eec7c2}
.tc-drawing-error,.tc-drawing-review,.tc-drawing-empty{margin:10px 0 0;padding:9px 11px;border-radius:8px;font-size:11.5px;line-height:1.6}
.tc-drawing-error{color:#a93a30;background:#fdecea}
.tc-drawing-review{color:#8a6310;background:#fdf5df}
.tc-drawing-empty{color:var(--muted);background:#f3f6f4}
.tc-drawing-result{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.tc-drawing-result-head small{color:var(--muted);font-size:11px}
.tc-drawing-facts{margin-top:10px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}
.tc-drawing-facts article{min-width:0;padding:11px 12px;border:1px solid #dde7e2;border-radius:9px;background:#fff}
.tc-drawing-facts article header strong{font-size:11px;font-weight:600;color:var(--muted);letter-spacing:.03em}
.tc-drawing-facts article>b{display:block;margin-top:6px;font-size:13.5px;font-weight:650}
.tc-drawing-facts article>small,.tc-drawing-facts article>code{display:block;margin-top:5px;color:var(--faint);font-size:10.5px;overflow-wrap:anywhere}
.tc-drawing-facts blockquote{margin:8px 0 0;padding:8px 10px;border-left:3px solid #9cc3b3;border-radius:0 6px 6px 0;background:#f2f7f4;font-size:11.5px;line-height:1.6}
.tc-confidence{display:inline-flex;align-items:center;gap:7px;font-size:11px;font-weight:700;font-variant-numeric:tabular-nums}
.tc-confidence i{width:44px;height:4px;border-radius:99px;background:#e3eae6;overflow:hidden}
.tc-confidence i b{display:block;height:100%;border-radius:99px}
.tc-confidence.tc-high{color:#1c7a4e}.tc-confidence.tc-high i b{background:#2e9e6c}
.tc-confidence.tc-mid{color:#97690f}.tc-confidence.tc-mid i b{background:#d9a83f}
.tc-confidence.tc-low{color:#ae382d}.tc-confidence.tc-low i b{background:#d05a4b}
.tc-drawing-evidence{margin-top:9px;padding-top:8px;border-top:1px dashed var(--line-strong);color:var(--muted);font-size:11px}
.tc-drawing-evidence summary{cursor:pointer;font-weight:600}
.tc-drawing-evidence summary:hover{color:var(--g)}
.tc-drawing-evidence small,.tc-drawing-evidence code{display:block;margin-top:6px;overflow-wrap:anywhere}
.tc-drawing-review-items{margin-top:12px;padding-top:11px;border-top:1px solid var(--line)}
.tc-drawing-review-items>header,.tc-drawing-review-item>header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.tc-drawing-review-items>header{margin-bottom:8px}
.tc-drawing-review-group{margin-top:8px;border:1px solid #ead9ae;border-radius:9px;background:#fffaf0}
.tc-drawing-review-group>summary{padding:11px;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;cursor:pointer;list-style-position:inside}
.tc-drawing-review-group>summary span{min-width:0}
.tc-drawing-review-group>summary strong,.tc-drawing-review-group>summary small{display:block}
.tc-drawing-review-group>summary small{margin-top:3px;color:var(--muted);font-size:11px}
.tc-drawing-review-group>div{padding:0 8px 8px}
.tc-drawing-review-secondary{margin-top:10px;border:1px solid var(--line);border-radius:9px;background:#f7f9f8}
.tc-drawing-review-secondary>summary{padding:11px;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;cursor:pointer;list-style-position:inside;color:var(--muted)}
.tc-drawing-review-secondary>summary span{min-width:0}
.tc-drawing-review-secondary>summary strong,.tc-drawing-review-secondary>summary small{display:block}
.tc-drawing-review-secondary>summary small{margin-top:3px;color:var(--faint);font-size:11px}
.tc-drawing-review-secondary>div{padding:0 8px 8px}
.tc-drawing-review-item{margin-top:8px;padding:11px;border:1px solid #ead9ae;border-radius:9px;background:#fffaf0}
.tc-drawing-review-item.tc-danger{border-color:#edc7c2;background:#fff4f2}
.tc-drawing-review-item.tc-review-resolved{border-color:#bde0cf;background:#f2faf5}
.tc-drawing-review-item header small{display:block;margin-top:3px;color:var(--muted);font-size:11px}
.tc-drawing-review-reasons{margin:8px 0 0;padding-left:18px;color:var(--muted);font-size:11.5px}
.tc-drawing-review-reasons li+li{margin-top:3px}
.tc-drawing-review-decision{margin-top:9px;padding:9px 10px;border:1px solid #bde0cf;border-radius:8px;color:#1c6e49;background:#eaf7f0}
.tc-drawing-review-decision strong,.tc-drawing-review-decision small{display:block}
.tc-drawing-review-decision small{margin-top:3px;font-size:11px}
.tc-drawing-review-candidates{margin-top:9px;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px}
.tc-drawing-review-candidates>div{padding:9px;border:1px solid var(--line);border-radius:8px;background:#fff}
.tc-drawing-review-candidates>div>b,.tc-drawing-review-candidates>div>small{display:block}
.tc-drawing-review-candidates>div>small{margin-top:4px;color:var(--muted);font-size:11px}
.tc-drawing-review-candidates>div>button,.tc-drawing-review-actions button{margin-top:8px;padding:7px 10px;border:1px solid var(--g);border-radius:7px;color:#fff;background:var(--g);font-size:11.5px;font-weight:700}
.tc-drawing-review-candidates details{margin-top:7px;color:var(--muted);font-size:11px}
.tc-drawing-review-candidates summary{cursor:pointer;font-weight:600}
.tc-drawing-review-candidate-fold{margin-top:9px;color:var(--muted);font-size:11px}
.tc-drawing-review-candidate-fold>summary{cursor:pointer;font-weight:700}
.tc-drawing-review-candidates blockquote{margin:7px 0 0;padding:8px;border-left:3px solid #7eb09e;background:#f4f8f6}
.tc-drawing-review-candidates blockquote span,.tc-drawing-review-candidates blockquote small,.tc-drawing-review-candidates blockquote code{display:block;color:var(--muted);font-size:10px;overflow-wrap:anywhere}
.tc-drawing-review-candidates blockquote p{margin:4px 0;font-size:11px}
.tc-drawing-evidence-image{margin:0 0 8px;padding:7px;border:1px solid var(--line);border-radius:7px;background:#fff}
.tc-drawing-evidence-image img{display:block;width:100%;max-height:320px;object-fit:contain;border-radius:5px;background:#f1f4f2}
.tc-drawing-evidence-image>div{display:grid;min-height:88px;place-items:center;color:var(--muted);background:#f5f7f6}
.tc-drawing-evidence-image button{margin-top:6px!important;padding:4px 8px!important;color:var(--g)!important;background:#fff!important}
.tc-drawing-review-actions,.tc-drawing-review-history{margin-top:10px;padding-top:8px;border-top:1px dashed var(--line-strong);color:var(--muted);font-size:11.5px}
.tc-drawing-review-actions>summary,.tc-drawing-review-history>summary,.tc-drawing-review-scope>summary{cursor:pointer;font-weight:700}
.tc-drawing-review-actions>label,.tc-drawing-review-scope>label{margin-top:9px;display:grid;gap:5px}
.tc-drawing-review-actions input,.tc-drawing-review-actions textarea,.tc-drawing-review-actions select{width:100%;padding:8px 9px;border:1px solid var(--line-strong);border-radius:7px;color:var(--ink);background:#fff}
.tc-drawing-review-action-buttons{display:flex;flex-wrap:wrap;gap:7px}
.tc-drawing-review-action-buttons button{color:var(--muted);border-color:var(--line-strong);background:#fff}
.tc-drawing-review-scope{margin-top:10px;padding:9px;border:1px solid var(--line);border-radius:8px;background:#f7f9f8}
.tc-drawing-review-history ol{margin:8px 0 0;padding-left:20px}
.tc-drawing-review-history li+li{margin-top:7px}
.tc-drawing-review-history li strong,.tc-drawing-review-history li small{display:block}
.tc-drawing-review-history li small{margin-top:2px;color:var(--faint);overflow-wrap:anywhere}
.tc-drawing-codes{margin-top:9px;padding:10px 12px;border:1px solid;border-left-width:3px;border-radius:9px;font-size:11.5px}
.tc-drawing-codes strong,.tc-drawing-codes code{display:block}
.tc-drawing-codes code{margin-top:4px;font-size:10.5px;overflow-wrap:anywhere}
.tc-drawing-codes.danger{color:#a93a30;border-color:#eec7c2;background:#fdecea}
.tc-drawing-codes.warning{color:#8a6310;border-color:#ecd8a8;background:#fdf5df}
.tc-drawing-codes>span{display:block;margin-top:4px;font-size:12px}
.tc-drawing-codes details{margin-top:6px}
.tc-drawing-codes summary{cursor:pointer;font-weight:600;font-size:11px}
.tc-drawing-codes ul{margin:7px 0 0;padding-left:16px}
.tc-drawing-codes li{margin-top:5px}
.tc-drawing-codes li span{font-size:11px}
.tc-drawing-codes li code{opacity:.7}

/* ================= 处理链路 / 流程 / 备注 ================= */
.tc-chain{list-style:none;margin:0;padding:14px 18px}
.tc-chain li{display:flex;gap:11px;align-items:center;padding:7px 0}
.tc-chain li>b,.tc-flow li>b{display:grid;flex:0 0 auto;width:26px;height:26px;place-items:center;border-radius:8px;color:var(--g);background:var(--g-soft);font-size:11px;font-weight:700}
.tc-chain span{font-size:12.5px}
.tc-chain small{display:block;color:var(--faint);font-size:11px}
.tc-flow{list-style:none;margin:0;padding:16px;display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.tc-flow li{display:flex;gap:9px;align-items:center;font-size:12px;font-weight:600}
.tc-note{margin:0 16px 16px;padding:11px 12px;border:1px solid #f0e0b8;border-radius:8px;color:#8a6310;background:#fdf5df;font-size:11.5px;line-height:1.65}

/* ================= 统计卡与候选要求 ================= */
.tc-stats,.tc-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.tc-metrics{grid-template-columns:repeat(5,1fr)}
.tc-stats>div,.tc-metrics>div{padding:13px 15px;border:1px solid var(--line);border-radius:10px;color:var(--muted);background:#fff;font-size:11px;font-weight:600;letter-spacing:.04em;box-shadow:var(--shadow)}
.tc-stats strong,.tc-metrics strong{display:block;margin-top:6px;color:var(--ink);font-size:21px;font-weight:700;letter-spacing:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.tc-candidates{padding:14px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.tc-candidates>article,.tc-tasks>article{padding:14px;border:1px solid var(--line);border-radius:10px;background:#fbfdfc;transition:border-color .15s,box-shadow .15s}
.tc-candidates>article:hover{border-color:var(--g-line);box-shadow:var(--shadow)}
.tc-candidates article>header{display:flex;justify-content:space-between;gap:8px;align-items:flex-start}
.tc-candidates article>header small{font-size:11px;color:var(--muted);letter-spacing:.03em}
.tc-candidates h3{margin:5px 0 0;font-size:14px;font-weight:650}
.tc-candidates p{margin:9px 0 0;color:var(--muted);font-size:11.5px;line-height:1.6}
.tc-candidates details{margin:9px 0;font-size:11.5px}
.tc-candidates summary{cursor:pointer;color:var(--muted);font-weight:600}
.tc-candidates summary:hover{color:var(--g)}
.tc-candidates blockquote{margin:7px 0 0;padding:8px 10px;border-left:3px solid #9cc3b3;border-radius:0 6px 6px;background:#f2f7f4;font-size:11.5px;line-height:1.6}
.tc-candidates blockquote small{display:block;margin-top:4px;color:var(--faint);font-size:10.5px}
.tc-candidates article>button{width:100%;margin-top:11px}
.tc-conflict{margin-top:9px;padding:8px 10px;border-radius:7px;color:#a93a30;background:#fdecea;font-size:11.5px}
.tc-conflict b{display:block;margin-bottom:2px}

/* ================= 老板待办 ================= */
.tc-tasks{padding:14px;display:grid;gap:10px}
.tc-tasks time{float:right;color:var(--faint);font-size:11px}
.tc-tasks h3{margin:9px 0 5px;font-size:13.5px}
.tc-tasks p,.tc-tasks small{display:block;margin:4px 0 0;color:var(--muted);font-size:12px;line-height:1.6}
.tc-tasks button{width:100%;margin-top:10px}
.tc-check{display:flex;padding:16px;gap:9px;align-items:flex-start;font-size:12px;line-height:1.6}
.tc-check input{margin-top:2px}

/* ================= 运行记录 / 评价重放 ================= */
.tc-run-grid{display:grid;grid-template-columns:270px minmax(0,1fr);gap:14px;align-items:start}
.tc-run-list{display:grid}
.tc-run-list>button{padding:11px 13px;display:grid;gap:5px;justify-items:start;border:0;border-bottom:1px solid var(--line);text-align:left;background:#fff;transition:background .15s}
.tc-run-list>button:hover{background:#f4f8f6}
.tc-run-list>button.active{box-shadow:inset 3px 0 var(--g);background:var(--g-soft)}
.tc-run-list strong{font-size:12.5px}
.tc-run-list small{color:var(--faint);font-size:11px;font-variant-numeric:tabular-nums}
.tc-legend,.tc-versions{padding:10px 14px;border-bottom:1px solid var(--line);color:var(--muted);background:#f2f6f4;font-size:11px}
.tc-nodes{list-style:none;margin:0;padding:14px}
.tc-nodes>li{position:relative;display:grid;grid-template-columns:26px 1fr;gap:10px;padding-bottom:12px}
.tc-nodes>li:not(:last-child)::before{content:"";position:absolute;left:12.5px;top:30px;bottom:2px;width:2px;background:#e2e9e5}
.tc-nodes>li>b{position:relative;z-index:1;display:grid;width:26px;height:26px;place-items:center;border-radius:50%;color:#fff;background:var(--g);font-size:11px;font-weight:700}
.tc-nodes article{padding:12px 13px;border:1px solid var(--line);border-radius:9px;background:#fff}
.tc-nodes header{display:flex;justify-content:space-between;gap:10px;font-size:12px}
.tc-nodes header span{color:var(--faint);font-size:11px;font-variant-numeric:tabular-nums}
.tc-nodes p{margin:8px 0 0;font-size:12px;line-height:1.65}
.tc-nodes p em{margin-right:7px;color:var(--g);font-style:normal;font-weight:700;font-size:11px}
.tc-nodes details{margin-top:9px;font-size:11.5px}
.tc-nodes summary{cursor:pointer;color:var(--muted);font-weight:600}
.tc-nodes summary:hover{color:var(--g)}
.tc-nodes dl{margin:9px 0 0;display:grid;grid-template-columns:88px 1fr;gap:6px 10px;font-size:11.5px}
.tc-nodes dt{color:var(--faint)}
.tc-nodes dd{margin:0;overflow-wrap:anywhere}
.tc-nodes h4{margin:11px 0 5px;font-size:11.5px}
.tc-nodes blockquote{margin:6px 0 0;padding:8px 10px;border-left:3px solid #9cc3b3;border-radius:0 6px 6px;background:#f2f7f4;font-size:11px;line-height:1.6}
.tc-nodes blockquote p{margin:4px 0 0;font-size:11px}
.tc-eval{margin:0 14px 14px;border:1px solid var(--line);border-radius:10px;background:#fbfdfc}
.tc-eval h3{margin:0;font-size:13px}
.tc-verdicts{display:grid;grid-template-columns:repeat(3,1fr);gap:7px}
.tc-verdicts button{padding:8px;border:1px solid var(--line-strong);border-radius:7px;color:var(--muted);background:#fff;font-size:12px;font-weight:600}
.tc-verdicts button.active{color:var(--g);border-color:#8fbca9;background:var(--g-soft)}
.tc-eval em{color:#a93a30;font-size:11.5px;font-style:normal}
.tc-eval fieldset{margin:0;border:1px solid var(--line);border-radius:7px;font-size:11.5px;color:var(--muted)}
.tc-eval fieldset label{display:inline-flex;align-items:center;gap:5px;margin:4px 12px 4px 0;font-weight:400;color:var(--ink);white-space:nowrap}
.tc-replay{margin:0 14px 14px;padding:13px 14px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1.5px dashed #9ab9ad;border-radius:10px;background:#f6fbf8}
.tc-replay h3{margin:0;font-size:13px}
.tc-replay p{margin:3px 0 0;color:var(--muted);font-size:11.5px}
.tc-compare{padding:15px;display:grid;gap:8px}
.tc-compare>strong{font-size:12.5px}
.tc-compare p{margin:0;display:flex;align-items:center;gap:8px;font-size:12px}

/* ================= 登录页 ================= */
.tc-login{min-height:100vh;display:grid;place-items:center;padding:20px;background:radial-gradient(circle at 18% 12%,#dcebe3 0,transparent 45%),radial-gradient(circle at 82% 88%,#d2e4db 0,transparent 42%),#edf2ef}
.tc-login form{width:min(400px,100%);padding:34px 30px;border:1px solid var(--line);border-radius:16px;background:#fff;box-shadow:0 24px 70px rgba(19,44,36,.14)}
.tc-login i{width:44px;height:44px;border-radius:12px;font-size:17px}
.tc-login small{display:block;margin:16px 0 4px;color:var(--g);font-size:10.5px;font-weight:800;letter-spacing:.14em}
.tc-login h1{margin:5px 0 8px;font-size:21px;font-weight:700}
.tc-login p{margin:0 0 18px;color:var(--muted);font-size:12.5px;line-height:1.7}
.tc-login label{display:grid;gap:7px;color:var(--muted);font-size:12px;font-weight:600}
.tc-login input{padding:11px 12px;border:1px solid var(--line-strong);border-radius:8px;background:#fbfdfc;transition:border-color .15s,box-shadow .15s}
.tc-login input:focus{border-color:var(--g);box-shadow:0 0 0 3px rgba(29,107,79,.14);outline:none}
.tc-login em{display:block;margin-top:10px;color:#a93a30;font-size:12px;font-style:normal}
.tc-login button{width:100%;margin-top:14px;padding:12px;border:0;border-radius:8px;color:#fff;background:var(--g);font-size:13px;font-weight:700;box-shadow:0 4px 12px rgba(21,90,65,.2);transition:background .15s}
.tc-login button:hover{background:var(--g-strong)}

/* ================= 行动总览与折叠区 ================= */
.trial-console{scroll-behavior:smooth}
.tc-panel:target{box-shadow:0 0 0 2px var(--g-line),var(--shadow)}
.tc-action-strip{display:grid;grid-template-columns:repeat(4,minmax(0,1fr)) auto;gap:10px}
.tc-action-cell{display:flex;align-items:center;gap:10px;padding:11px 14px;border:1px solid var(--line);border-radius:10px;color:var(--ink);background:#fff;text-decoration:none;box-shadow:var(--shadow)}
.tc-action-cell strong{font-size:19px;font-weight:700;font-variant-numeric:tabular-nums}
.tc-action-cell span{color:var(--muted);font-size:11px;line-height:1.4}
.tc-action-cell.ok strong{color:#1c7a4e}
.tc-action-cell.warning{border-color:#ecd8a8;background:#fdf9ef}
.tc-action-cell.warning strong{color:#97690f}
.tc-action-cell.danger{border-color:#eec7c2;background:#fdf1f0}
.tc-action-cell.danger strong{color:#ae382d}
a.tc-action-cell:hover{border-color:var(--g-line);box-shadow:0 0 0 1px var(--g-line)}
.tc-action-cell.meta{flex-direction:column;align-items:flex-start;justify-content:center;gap:1px;border-style:dashed;background:transparent;box-shadow:none}
.tc-action-cell.meta strong{font-size:12px;color:var(--muted)}
.tc-candidates-conflict-note{display:flex;align-items:center;gap:10px;margin:0 14px 12px;padding:10px 12px;border:1px solid #eec7c2;border-left-width:3px;border-radius:8px;color:#a93a30;background:#fdecea;font-size:11.5px}
.tc-candidates-conflict-note span{color:#b26a62;font-size:11px}
.tc-waiting{opacity:.62}
.tc-facts-fold,.tc-tech-details{margin-top:10px;border:1px solid var(--line);border-radius:9px;background:#fff}
.tc-part-summary{margin-top:10px;border:1px solid var(--line);border-radius:9px;background:#fff;padding:10px 12px}
.tc-part-summary>header{margin-bottom:8px}
.tc-part-summary>header strong{font-size:13px}
.tc-part-summary-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:8px}
.tc-part-summary-section{border:1px solid var(--line);border-radius:8px;padding:8px 10px;background:var(--panel,#fafafa)}
.tc-part-summary-section.suggested{border-style:dashed;background:#fffaf0}
.tc-part-summary-section>header{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}
.tc-part-summary-section>header strong{font-size:12px}
.tc-part-summary-section>ul{margin:0;padding-left:16px}
.tc-part-summary-section>ul>li{font-size:12px;line-height:1.6}
.tc-facts-fold>summary,.tc-tech-details>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;cursor:pointer;list-style:none}
.tc-facts-fold>summary::-webkit-details-marker,.tc-tech-details>summary::-webkit-details-marker{display:none}
.tc-facts-fold>summary>span,.tc-tech-details>summary>span{display:flex;flex-direction:column;gap:2px;min-width:0}
.tc-facts-fold>summary strong,.tc-tech-details>summary strong{font-size:12px}
.tc-facts-fold>summary small,.tc-tech-details>summary small{color:var(--faint);font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tc-facts-fold>.tc-drawing-facts{padding:0 12px 12px}
.tc-tech-details-body{display:grid;gap:6px;padding:0 12px 12px}
.tc-tech-details-body>small{color:var(--faint);font-size:10.5px;overflow-wrap:anywhere}

/* ================= 报价判断表 ================= */
.tc-quote-table-wrap{margin-top:10px;border:1px solid var(--line);border-radius:9px;overflow:hidden}
.tc-quote-table{width:100%;border-collapse:collapse;font-size:12px}
.tc-quote-table th{width:76px;padding:8px 10px;border-bottom:1px solid #eef2ef;color:var(--muted);background:#f5f8f6;font-size:10.5px;font-weight:600;letter-spacing:.04em;text-align:left;vertical-align:top;white-space:nowrap}
.tc-quote-table td{padding:8px 12px;border-bottom:1px solid #eef2ef;vertical-align:top}
.tc-quote-table tr:last-child th,.tc-quote-table tr:last-child td{border-bottom:0}
.tc-quote-table td strong{font-size:12.5px;font-weight:650;line-height:1.5;overflow-wrap:anywhere}
.tc-quote-table td small{display:block;margin-top:2px;color:var(--faint);font-size:10.5px;line-height:1.5}
.tc-quote-table tr.danger td strong{color:#ae382d}
.tc-quote-table tr.warning td strong{color:#97690f}
.tc-quote-table tr.ok td strong{color:#1c7a4e}

/* ================= 老板视角：状态句与决策卡 ================= */
.tc-brief-line{margin:0;padding:13px 16px;border:1px solid var(--g-line);border-left-width:3px;border-radius:10px;color:var(--ink);background:var(--g-soft);font-size:13px;line-height:1.7}
.tc-brief-line strong{color:var(--g)}
.tc-review-recommend{margin:10px 0 2px;padding:10px 12px;display:grid;gap:6px;border:1px solid var(--g-line);border-radius:9px;background:#f0f8f4}
.tc-review-recommend button{min-height:40px;padding:9px 14px;border:1px solid var(--g);border-radius:8px;color:#fff;background:var(--g);font-size:13px;font-weight:700;box-shadow:0 2px 8px rgba(21,90,65,.2);transition:background .15s}
.tc-review-recommend button:hover{background:var(--g-strong)}
.tc-review-recommend small{color:var(--muted);font-size:11px;line-height:1.5}
.tc-drawing-review-candidates>div.tc-recommended{border-color:var(--g-line);box-shadow:0 0 0 1px var(--g-line)}
.tc-rec-badge{margin-left:7px;padding:2px 7px;border-radius:99px;color:#1c7a4e;background:#e9f6ef;font-size:10px;font-weight:800;font-style:normal;letter-spacing:.03em}

/* ================= 拍板队列与折叠面板 ================= */
.tc-decision-queue{display:grid;gap:10px;padding:14px}
.tc-decision-queue .tc-drawing-review-items{margin:0}
.tc-candidate-row{display:flex;align-items:center;gap:12px;padding:11px 13px;border:1px solid var(--g-line);border-radius:9px;background:#f6fbf8}
.tc-candidate-row>div{display:grid;gap:2px;min-width:0}
.tc-candidate-row small{color:var(--muted);font-size:10.5px;letter-spacing:.04em}
.tc-candidate-row strong{font-size:13.5px;overflow-wrap:anywhere}
.tc-candidate-row>span{margin-left:auto;color:var(--muted);font-size:11px;white-space:nowrap}
.tc-candidate-row>button{padding:8px 14px;border:1px solid var(--g);border-radius:8px;color:#fff;background:var(--g);font-size:12px;font-weight:700;white-space:nowrap;transition:background .15s}
.tc-candidate-row>button:hover{background:var(--g-strong)}
.tc-panel-fold>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:13px 16px;cursor:pointer;list-style:none}
.tc-panel-fold>summary::-webkit-details-marker{display:none}
.tc-panel-fold>summary>span{display:flex;flex-direction:column;gap:2px;min-width:0}
.tc-panel-fold>summary strong{font-size:12.5px}
.tc-panel-fold>summary small{color:var(--faint);font-size:11px}

/* ================= 报价草案 ================= */
.tc-quote-draft{margin-top:12px;border:1px solid var(--g-line);border-radius:10px;background:#fff;overflow:hidden}
.tc-quote-draft>header{padding:12px 16px;display:flex;align-items:center;justify-content:space-between;gap:10px;border-bottom:1px solid var(--line);background:var(--g-soft)}
.tc-quote-draft>header strong{display:block;font-size:13.5px}
.tc-quote-draft>header small{display:block;margin-top:2px;color:var(--muted);font-size:11px}
.tc-draft-lines{padding:6px 16px}
.tc-draft-lines>div{display:flex;align-items:baseline;gap:10px;padding:8px 0;border-bottom:1px solid #eef2ef;font-size:12.5px}
.tc-draft-lines>div:last-child{border-bottom:0}
.tc-draft-lines em{flex:0 0 auto;padding:2px 7px;border-radius:99px;font-size:10px;font-weight:800;font-style:normal}
.tc-src-knowledge{color:#1c7a4e;background:#e9f6ef}
.tc-src-estimated{color:#8a6310;background:#fdf5df}
.tc-src-missing{color:#ae382d;background:#fdecea}
.tc-draft-lines>div>span{min-width:0}
.tc-draft-lines small{display:block;color:var(--faint);font-size:10.5px}
.tc-draft-lines b{margin-left:auto;font-variant-numeric:tabular-nums;white-space:nowrap}
.tc-draft-total{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:13px 16px;background:#f0f8f4;border-top:1px solid var(--g-line)}
.tc-draft-total strong{display:block;font-size:17px;font-variant-numeric:tabular-nums}
.tc-draft-total small{display:block;margin-top:2px;color:var(--muted);font-size:11px}
.tc-draft-total button{padding:9px 16px;border:1px solid var(--g);border-radius:8px;color:#fff;background:var(--g);font-size:12.5px;font-weight:700;white-space:nowrap}
.tc-draft-missing{display:flex;flex-wrap:wrap;gap:6px;padding:10px 16px 12px}
.tc-draft-missing span{padding:4px 9px;border:1px dashed #d9a83f;border-radius:99px;color:#8a6310;background:#fdf9ef;font-size:11px}
@media(max-width:540px){.tc-draft-total{flex-direction:column;align-items:flex-start;gap:8px}}

.tc-guard-hint{margin:8px 0 0;padding:9px 11px;border-radius:8px;color:#8a6310;background:#fdf5df;font-size:11.5px;line-height:1.6}

.tc-goto-quote{display:block;width:100%;padding:13px 16px;border:1px solid var(--g);border-radius:10px;color:#fff;background:var(--g);font-size:13.5px;font-weight:700;text-align:center;box-shadow:0 3px 10px rgba(21,90,65,.2);transition:background .15s}
.tc-goto-quote:hover{background:var(--g-strong)}
.tc-row-quote{display:block;margin-top:3px;max-width:52ch;color:var(--faint);font-size:11px;font-style:normal;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tc-recommended-reply{margin-top:12px;max-width:none;padding:12px;border:1px solid var(--line);border-radius:10px;background:#fff;overflow:visible;white-space:normal}
.tc-recommended-reply>strong{display:block;margin-bottom:8px;color:var(--ink);font-size:13px}
.tc-recommended-reply textarea{box-sizing:border-box;width:100%;resize:vertical;border:1px solid var(--line);border-radius:8px;padding:10px;color:var(--ink);font:inherit;line-height:1.6;background:var(--soft)}
.tc-recommended-reply>div{display:flex;align-items:center;gap:10px;margin-top:8px}
.tc-recommended-reply small{color:var(--g);font-size:11px}
.tc-draft-pending{color:var(--muted);font-size:11px}

/* ================= 报价优先老板工作台 ================= */
.tc-quote-workspace{padding:18px;display:grid;gap:14px;background:#f8fbf9}
.tc-quote-workspace-head{display:flex;align-items:flex-start;justify-content:space-between;gap:18px;padding-bottom:14px;border-bottom:1px solid var(--line)}
.tc-quote-workspace-head>div:first-child small{color:var(--g);font-size:10.5px;font-weight:800;letter-spacing:.12em}
.tc-quote-workspace-head h2{margin:2px 0 2px;font-size:20px}
.tc-quote-workspace-head p{margin:0;color:var(--muted);font-size:11.5px}
.tc-quote-workspace-head>div:last-child{display:grid;justify-items:end;gap:5px}
.tc-quote-workspace-head>div:last-child small{color:var(--faint);font-size:10.5px}
.tc-workspace-stale{padding:11px 13px;display:grid;gap:2px;border:1px solid #ecd8a8;border-left-width:3px;border-radius:9px;color:#8a6310;background:#fdf5df}
.tc-workspace-stale strong{font-size:12px}.tc-workspace-stale span{font-size:11px}
.tc-quote-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px}
.tc-quote-kpis article{min-width:0;padding:12px 13px;border:1px solid var(--line);border-radius:10px;background:#fff}
.tc-quote-kpis small,.tc-quote-kpis span{display:block;color:var(--faint);font-size:10.5px}
.tc-quote-kpis strong{display:block;margin:4px 0 2px;font-size:16px;line-height:1.35;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.tc-quote-part-facts{padding:13px 14px;border:1px solid var(--g-line);border-radius:10px;background:#fff}
.tc-quote-part-facts>header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;margin-bottom:10px}
.tc-quote-part-facts h3{margin:0;font-size:13px}.tc-quote-part-facts header small{display:block;margin-top:3px;color:var(--muted);font-size:10.5px}
.tc-quote-part-facts>div{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.tc-quote-part-facts article{min-width:0;padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:#f8fbf9}
.tc-quote-part-facts article strong{font-size:11px}.tc-quote-part-facts article p{margin:3px 0 0;color:var(--muted);font-size:11.5px;line-height:1.55;overflow-wrap:anywhere}
.tc-quote-blockers,.tc-quote-next-actions,.tc-quote-summary-grid>section,.tc-quote-detail-grid>section{padding:13px 14px;border:1px solid var(--line);border-radius:10px;background:#fff}
.tc-quote-blockers{border-color:#eec7c2;background:#fffafa}
.tc-quote-blockers>header,.tc-quote-next-actions>header,.tc-quote-detail-grid>section>header{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px}
.tc-quote-summary-grid,.tc-quote-detail-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.tc-quote-summary-grid h3,.tc-quote-next-actions h3,.tc-quote-detail-grid h3{margin:0 0 8px;font-size:13px}
.tc-quote-summary-grid ol{margin:0;padding-left:19px}.tc-quote-summary-grid li{margin:4px 0;font-size:12px;line-height:1.6}
.tc-core-conclusion{margin:4px 0;font-size:12px;line-height:1.6}
.tc-process-line{margin:0 0 8px;color:var(--ink);font-size:13px;font-weight:650;line-height:1.7}
.tc-quote-summary-grid section>small{color:var(--muted);font-size:11px;line-height:1.6}
.tc-quote-issue,.tc-quote-list-item{margin-top:7px;padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:#fafcfb}
.tc-quote-issue.tc-danger{border-color:#efd0cc;background:#fff7f6}
.tc-quote-issue>div>strong,.tc-quote-list-item>strong{font-size:12px}
.tc-quote-issue p,.tc-quote-list-item p{margin:3px 0 0;color:var(--muted);font-size:11.5px;line-height:1.55}
.tc-quote-issue>small,.tc-quote-list-item>small{display:block;margin-top:4px;color:var(--faint);font-size:10.5px}
.tc-muted-copy{margin:0;color:var(--faint);font-size:11.5px}
.tc-overflow-items{margin-top:8px;border-top:1px dashed var(--line)}
.tc-overflow-items>summary{padding:9px 2px 2px;cursor:pointer;color:var(--g);font-size:11px;font-weight:700}
.tc-overflow-items>div{padding-top:2px}
.tc-quote-reply{margin:0}
.tc-quote-reply button{padding:9px 14px;border:1px solid var(--g);border-radius:8px;color:#fff;background:var(--g);font-size:12px;font-weight:700}
.tc-send-confirm{align-items:flex-end!important;flex-wrap:wrap;padding:11px;border:1px solid #ecd8a8;border-radius:8px;background:#fffaf0}
.tc-send-confirm>div{flex:1 1 100%;display:grid;gap:4px}.tc-send-confirm blockquote{margin:6px 0;padding:9px 11px;border-left:3px solid var(--g);background:#fff;font-size:12px;white-space:pre-wrap}
.tc-send-confirm button:first-of-type{color:var(--g);background:#fff}
.tc-review-workbench>summary{padding:13px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px;cursor:pointer;list-style:none}
.tc-review-workbench>summary::-webkit-details-marker{display:none}.tc-review-workbench>summary>span{display:grid;gap:2px}.tc-review-workbench>summary strong{font-size:13px}.tc-review-workbench>summary small{color:var(--faint);font-size:11px}
.tc-review-workbench[open]>summary{border-bottom:1px solid var(--line);background:#fbfdfc}

/* ================= 响应式 ================= */
@media(max-width:1080px){.tc-two{grid-template-columns:1fr}.tc-candidates{grid-template-columns:repeat(2,1fr)}.tc-run-grid{grid-template-columns:230px 1fr}.tc-quote-kpis,.tc-quote-part-facts>div{grid-template-columns:1fr 1fr}}
@media(max-width:760px){
  .tc-side{display:none}
  .tc-shell>main{margin-left:0}
  .tc-head{position:static;min-height:0;padding:14px 16px}
  .tc-head h1{font-size:19px}
  .tc-mobile{position:sticky;top:0;z-index:30;padding:6px;display:grid;grid-template-columns:repeat(4,1fr);gap:4px;border-bottom:1px solid var(--line);background:rgba(255,255,255,.92);backdrop-filter:blur(8px)}
  .tc-mobile button{padding:9px 3px;border:0;border-radius:7px;color:var(--muted);background:transparent;font-size:11px;font-weight:600}
  .tc-mobile button.active{color:var(--g);background:var(--g-soft)}
  .tc-content{padding:12px}
  .tc-run-grid{grid-template-columns:1fr}
  .tc-action-strip{grid-template-columns:1fr 1fr}
  .tc-action-cell.meta{display:none}
  .tc-quote-summary-grid,.tc-quote-detail-grid{grid-template-columns:1fr}
}
@media(max-width:540px){
  .tc-stats,.tc-metrics{grid-template-columns:1fr 1fr}
  .tc-candidates,.tc-flow,.tc-drawing-facts{grid-template-columns:1fr}
  .tc-msg{max-width:94%}
  .tc-panel>header{align-items:flex-start}
  .tc-drawing-revision-status>header{flex-direction:column}
  .tc-candidate-row{flex-wrap:wrap}
  .tc-candidate-row>span{margin-left:0}
  .tc-replay{align-items:flex-start;flex-direction:column;gap:10px}
  .tc-quote-kpis{grid-template-columns:1fr}
  .tc-quote-part-facts>div{grid-template-columns:1fr}
  .tc-quote-workspace{padding:12px}
  .tc-quote-workspace-head{flex-direction:column}.tc-quote-workspace-head>div:last-child{justify-items:start}
}
`;

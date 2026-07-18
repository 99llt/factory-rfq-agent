"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import type { UsageGateway } from "../usage/usage-contracts";
import { OwnerUsagePanel } from "./owner-usage";
import type {
  AgentRun,
  CandidateRequirement,
  DrawingAnalysis,
  DrawingDisposition,
  EvaluationMetrics,
  EvaluationVerdict,
  InquirySummary,
  OwnerSession,
  OwnerTask,
  ReplayComparison,
  RequirementField,
  StoredDrawingAnalysis,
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
const DRAWING_FACTS: Record<string, string> = {
  drawing_number: "图号",
  revision: "版本",
  part_name: "零件名称",
  material: "材料",
  declared_unit: "单位",
  general_tolerance: "一般公差",
  dimensional_tolerance: "尺寸公差",
  geometric_tolerance: "形位公差",
  unresolved_annotation: "待视觉确认的图纸标注",
  surface_roughness: "表面粗糙度",
  thread: "螺纹",
  surface_treatment: "表面处理",
  heat_treatment: "热处理",
  inspection_requirement: "检验要求",
  technical_note: "技术备注",
};
const DRAWING_ISSUE_LABELS: Record<string, string> = {
  drawing_annotation_requires_visual_review: "图纸标注需要人工复核",
  possible_geometric_tolerance_graphics_require_visual_review: "可能存在形位公差图形，需要人工复核",
  drawing_requires_3d_model: "需要 3D 模型才能完整评估",
  drawing_unit_not_declared: "图纸未声明单位",
  drawing_technical_status_uncertain: "图纸技术状态不确定",
  drawing_fact_conflict: "图纸信息存在冲突",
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
const drawingIssueLabel = (code: string) => DRAWING_ISSUE_LABELS[code] ?? "其他内部诊断";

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

type DrawingUploadStatus = "selected" | "uploading" | "analyzing" | "ready" | "error";

interface DrawingUploadItem {
  key: string;
  analysisCommandId: string;
  file: File;
  status: DrawingUploadStatus;
  attachment: UploadedAttachment | null;
  analysis: DrawingAnalysis | null;
  error: string | null;
}

const drawingStatusText = (status: DrawingUploadStatus) => ({
  selected: "等待上传",
  uploading: "校验并上传中",
  analyzing: "图纸分析中",
  ready: "分析完成",
  error: "处理失败",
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

type WorkspaceRefreshTimer = ReturnType<typeof globalThis.setTimeout>;

interface WorkspaceAutoRefreshInput {
  gateway: Pick<TrialConsoleGateway, "loadWorkspace">;
  token: string;
  onSnapshot: (snapshot: TrialSnapshot) => void;
  onError: (error: unknown) => void;
  getConversationId?: () => string | null;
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
  intervalMs = 1_500,
  schedule = (callback, delayMs) => globalThis.setTimeout(callback, delayMs),
  cancel = (timer) => globalThis.clearTimeout(timer),
}: WorkspaceAutoRefreshInput): () => void {
  let active = true;
  let timer: WorkspaceRefreshTimer | null = null;
  const refresh = async () => {
    if (!active) return;
    try {
      const snapshot = await gateway.loadWorkspace(token, getConversationId?.());
      if (active) onSnapshot(snapshot);
    } catch (error) {
      if (active) onError(error);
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

function Panel({ title, detail, children, aside }: { title: string; detail?: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return <section className="tc-panel">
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

function DrawingAnalysisView({ analysis }: { analysis: DrawingAnalysis }) {
  return <div className="tc-drawing-result">
<div className="tc-drawing-result-head">
<Badge tone={drawingDispositionTone(analysis.disposition)}>{DRAWING_DISPOSITIONS[analysis.disposition]}</Badge>
<small>{analysis.disposition} · {analysis.pagesProcessed} 页 · {analysis.parserVersion}</small>
</div>
{analysis.requiresOwnerReview && <p className="tc-drawing-review">该结果只能作为候选信息，关键要求需要老板复核。</p>}
{analysis.facts.length > 0 ? <div className="tc-drawing-facts">{analysis.facts.map((fact, index) => <article key={`${fact.evidenceReference}:${fact.kind}:${index}`}>
<header><strong>{DRAWING_FACTS[fact.kind] ?? fact.kind}</strong><span>{Math.round(fact.confidence * 100)}%</span></header>
<b>{fact.value}</b>
<small>{fact.kind} · 第 {fact.page} 页 · {fact.evidenceKind}{fact.requiresOwnerConfirmation ? " · 待老板确认" : ""}</small>
{fact.normalizedBoundingBox && <small>框 {formatBoundingBox(fact.normalizedBoundingBox)}</small>}
<blockquote>{fact.evidenceText}</blockquote>
<code>{fact.evidenceReference}</code>
</article>)}</div> : <p className="tc-drawing-empty">没有提取出可安全展示的加工要求。</p>}
{analysis.blockerCodes.length > 0 && <DrawingIssueSection tone="danger" title="需要复核" codes={analysis.blockerCodes} />}
{analysis.warnings.length > 0 && <DrawingIssueSection tone="warning" title="处理提示" codes={analysis.warnings} />}
</div>;
}

function StoredDrawingAnalysisView({ analysis }: { analysis: StoredDrawingAnalysis }) {
  return <article className="tc-drawing-item">
<header>
<div><strong>附件 {analysis.attachmentId}</strong><small>消息 {analysis.messageId} · SHA-256 {analysis.attachmentSha256}</small></div>
<Badge tone={drawingDispositionTone(analysis.disposition)}>{DRAWING_DISPOSITIONS[analysis.disposition]}</Badge>
</header>
<div className="tc-drawing-result">
<div className="tc-drawing-result-head"><small>{analysis.disposition} · {analysis.pagesProcessed} 页 · {analysis.parserVersion}</small></div>
{analysis.requiresOwnerReview && <p className="tc-drawing-review">该结果只能作为候选信息，关键要求需要老板复核。</p>}
{analysis.facts.length > 0 ? <div className="tc-drawing-facts">{analysis.facts.map((fact, index) => <article key={`${fact.evidenceReference}:${fact.kind}:${index}`}>
<header><strong>{DRAWING_FACTS[fact.kind] ?? fact.kind}</strong><span>{Math.round(fact.confidence * 100)}%</span></header>
<b>{fact.value}</b>
<small>{fact.kind}{fact.evidence ? ` · 第 ${fact.evidence.page} 页 · ${fact.evidence.kind}` : ""}{fact.requiresOwnerConfirmation ? " · 待老板确认" : ""}</small>
{fact.evidence?.normalizedBoundingBox && <small>框 {formatBoundingBox(fact.evidence.normalizedBoundingBox)}</small>}
{fact.evidence?.excerpt && <blockquote>{fact.evidence.excerpt}</blockquote>}
<code>{fact.evidenceReference}</code>
</article>)}</div> : <p className="tc-drawing-empty">没有提取出可安全展示的加工要求。</p>}
{analysis.blockerCodes.length > 0 && <DrawingIssueSection tone="danger" title="需要复核" codes={analysis.blockerCodes} />}
{analysis.warnings.length > 0 && <DrawingIssueSection tone="warning" title="处理提示" codes={analysis.warnings} />}
</div>
</article>;
}

function formatBoundingBox(value: [number, number, number, number]): string {
  return value.map((coordinate) => coordinate.toFixed(3)).join(", ");
}

function Conversation({ inquiry, worker, busy, send, uploadAttachment, analyzeDrawing, evaluate }: {
  inquiry: TrialInquiry | null;
  worker: TrialSnapshot["workerState"];
  busy: boolean;
  send: (body: string, attachmentIds: string[], commandId: string) => Promise<boolean>;
  uploadAttachment: (file: File) => Promise<UploadedAttachment>;
  analyzeDrawing: (attachmentId: string, commandId: string) => Promise<DrawingAnalysis>;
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
      return [{ key, analysisCommandId: id(), file, status: "selected" as const, attachment: null, analysis: null, error: null }];
    });
    const available = Math.max(0, MAX_DRAWINGS_PER_MESSAGE - drawings.length);
    setDrawingSelectionError(added.length > available ? `每条询盘最多处理 ${MAX_DRAWINGS_PER_MESSAGE} 份附件，请分次发送。` : "");
    setDrawings([...drawings, ...added.slice(0, available)]);
  };
  const processDrawings = async () => {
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
        updateDrawing(item.key, { status: "analyzing", error: null });
        const analysis = await analyzeDrawing(attachment.id, item.analysisCommandId);
        updateDrawing(item.key, { status: "ready", attachment, analysis, error: null });
      } catch (error) {
        updateDrawing(item.key, {
          status: "error",
          attachment,
          analysis: null,
          error: `图纸上传或分析失败：${error instanceof Error ? error.message : "未知错误"}`,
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
{item.analysis && <DrawingAnalysisView analysis={item.analysis} />}
</article>)}</div>}
<button type="button" disabled={drawingBusy || busy || !drawings.some((item) => item.status === "selected" || item.status === "error")} onClick={() => { void processDrawings(); }}>{drawingBusy ? "正在逐个上传并分析…" : "上传并分析图纸"}</button>
{drawings.length > 0 && !drawingsReady && <small className="tc-drawing-hint">请先完成全部图纸的上传与分析，失败项可重试或移除。</small>}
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

function InquiryView({ inquiry, busy, confirm }: { inquiry: TrialInquiry | null; busy: boolean; confirm: (candidate: CandidateRequirement) => void }) {
  return <div className="tc-stack">
<div className="tc-stats">
<div>询单<strong>{inquiry?.id ?? "未创建"}</strong>
</div>
<div>版本<strong>{inquiry ? `v${inquiry.version}` : "—"}</strong>
</div>
<div>累计澄清<strong>{inquiry?.clarificationAttempts ?? 0}</strong>
</div>
<div>缺失字段<strong>{inquiry?.missingFields.length ?? 6}</strong>
</div>
</div>
<Panel title="候选要求" detail="每个值保留原话证据；老板确认后才写入正式要求。" aside={<Badge tone="warning">候选 ≠ 正式事实</Badge>}>
<div className="tc-candidates">{(Object.keys(FIELDS) as RequirementField[]).map((field) => { const c = inquiry?.candidates.find((x) => x.field === field); return <article key={field}>
<header>
<div>
<small>{FIELDS[field]}</small>
<h3>{c?.value || "等待客户提供"}</h3>
</div>
<Badge tone={c?.status ?? "neutral"}>{c?.status ?? "未识别"}</Badge>
</header>{c ? <>
<p>置信度 {c.confidence === null ? "—" : `${Math.round(c.confidence * 100)}%`} · 候选 v{c.version}</p>{c.conflictingValues.length > 0 && <div className="tc-conflict">
<b>冲突与版本</b>{c.conflictingValues.join(" ↔ ")}</div>}<details>
<summary>原话 / 图纸证据 · {c.evidence.length}</summary>{c.evidence.map((e) => <blockquote key={`${e.messageId}:${e.drawingReference ?? "message"}`}>“{e.quote}”<small>{e.receivedAt}{e.drawingReference && <> · <code>{e.drawingReference}</code></>}</small>
</blockquote>)}</details>{c.status !== "confirmed" && <button disabled={busy} onClick={() => confirm(c)}>{c.status === "conflict" ? "确认此值为最终值" : "确认当前候选值"}</button>}</> : <p>将按该字段的小型澄清 Skill 引导客户。</p>}</article> })}</div>
</Panel>
<Panel title="图纸识别记录" detail="图纸结果随询单持久化；刷新页面后仍可按附件哈希和证据引用追溯。" aside={<Badge tone="warning">结果需老板复核</Badge>}>
{!inquiry?.drawingAnalyses?.length ? <Empty title="当前没有图纸识别记录" detail="客户消息附带图纸并经 Worker 处理后，识别结果会显示在这里。" /> : <div className="tc-drawing-list">{inquiry.drawingAnalyses.map((analysis) => <StoredDrawingAnalysisView key={`${analysis.messageId}:${analysis.attachmentId}:${analysis.attachmentSha256}`} analysis={analysis} />)}</div>}
</Panel>
<Panel title="冲突与版本" detail="客户修改说法时保留全部原值，不静默覆盖。">{!inquiry?.candidates.some((c) => c.status === "conflict") && <Empty title="当前没有待确认冲突" detail="发现数量、材料或交期前后矛盾时会在这里要求确认。" />}</Panel>
</div>;
}

function OwnerView({ inquiry, tasks, busy, command }: { inquiry: TrialInquiry | null; tasks: OwnerTask[]; busy: boolean; command: (kind: "quote" | "review" | "accept" | "release", input: { taskId?: string; amount?: string; validDays?: number; note?: string }) => void }) {
  const [amount, setAmount] = useState(""); const [note, setNote] = useState(""); const [checked, setChecked] = useState(false);
  const open = tasks.filter((t) => t.state === "open");
  return <div className="tc-stack">
<Panel title="老板处理流程" detail="单用户全权限，但两次审核是独立节点。" aside={<Badge tone="violet">固定老板</Badge>}>
<ol className="tc-flow">{["手工录入测试报价", "报价一审", "客户接受候选", "生产二审"].map((x, i) => <li key={x}>
<b>{i + 1}</b>
<span>{x}</span>
</li>)}</ol>
<div className="tc-note">未经审批不会发送价格或放行生产。报价一审与生产二审不能合并。</div>
</Panel>
<div className="tc-two">
<Panel title="待处理事项" detail={`${open.length} 项真实状态机待办`}>{!open.length ? <Empty title="当前没有老板待办" detail="Agent 转人工、报价待审或生产二审会出现在这里。" /> : <div className="tc-tasks">{open.map((t) => <article key={t.id}>
<Badge tone={t.kind}>{t.kind}</Badge>
<time>{t.createdAt}</time>
<h3>{t.title}</h3>
<p>{t.reason}</p>
<small>证据：{t.evidenceSummary}</small>{t.kind === "quote_review" && <button disabled={busy} onClick={() => command("review", { taskId: t.id, note })}>批准报价一审</button>}{t.kind === "customer_acceptance" && <button disabled={busy} onClick={() => command("accept", { taskId: t.id })}>确认客户接受</button>}{t.kind === "production_review" && <button disabled={busy || !checked} onClick={() => command("release", { taskId: t.id, note })}>批准生产二审</button>}</article>)}</div>}</Panel>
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
<Panel title="生产二审核对">
<label className="tc-check">
<input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />我已独立核对客户接受版本和生产前置条件</label>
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
  const [pinnedId, setPinnedId] = useState<string | null>(null); const pinnedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!session) return;
    return startWorkspaceAutoRefresh({
      gateway,
      token: session.accessToken,
      onSnapshot: setData,
      onError: (error) => setError(error instanceof Error ? error.message : "加载失败"),
      getConversationId: () => pinnedRef.current,
    });
  }, [gateway, session]);
  if (!session) return <Login gateway={gateway} ready={setSession} />;
  const exec = async (work: () => Promise<TrialSnapshot>, message: string) => { setBusy(true); setError(""); try { setData(await work()); setNotice(message); return true; } catch (e) { setError(e instanceof Error ? e.message : "操作失败"); return false; } finally { setBusy(false); } };
  const selectInquiry = (conversationId: string | null) => {
    pinnedRef.current = conversationId; setPinnedId(conversationId); setError("");
    void exec(() => gateway.loadWorkspace(session.accessToken, conversationId), conversationId ? "已固定查看选中询单" : "已恢复跟随最新询单");
  };
  const current = data.inquiry; const requireInquiry = () => { if (!current) throw new Error("请先发送测试询盘"); return current; };
  const isCustomerDemo = current?.sourceChannel === "customer_demo";
  const evalRun = (runId: string, x: RunEvaluationInput) => { void exec(() => gateway.evaluateResponse(session.accessToken, { commandId: id(), runId, ...x }), "评价已保存"); };
  const ownerCommand = (kind: "quote" | "review" | "accept" | "release", input: { taskId?: string; amount?: string; validDays?: number; note?: string }) => { const q = requireInquiry(); const base = { commandId: id(), inquiryId: q.id, expectedVersion: q.version }; const work = kind === "quote" ? () => gateway.submitManualQuote(session.accessToken, { ...base, amount: input.amount!, currency: "CNY", validDays: input.validDays!, note: input.note ?? "" }) : kind === "review" ? () => gateway.approveQuote(session.accessToken, { ...base, taskId: input.taskId!, note: input.note ?? "" }) : kind === "accept" ? () => gateway.confirmCustomerAcceptance(session.accessToken, { ...base, taskId: input.taskId! }) : () => gateway.approveProduction(session.accessToken, { ...base, taskId: input.taskId!, note: input.note ?? "" }); void exec(work, "老板操作已记录"); };
  let content;
  if (view === "conversation") {
    content = <Conversation
      inquiry={current}
      worker={data.workerState}
      busy={busy}
      uploadAttachment={(file) => gateway.uploadAttachment(session.accessToken, { file, customerRef: "trial-customer" })}
      analyzeDrawing={(attachmentId, commandId) => gateway.analyzeDrawing(session.accessToken, { commandId, attachmentId, customerRef: "trial-customer" })}
      send={(body, attachmentIds, commandId) => exec(() => gateway.sendCustomerMessage(session.accessToken, { commandId, conversationId: current?.conversationId ?? null, body, attachmentIds }), "客户消息和图纸已进入处理链路")}
      evaluate={(runId, verdict) => evalRun(runId, { verdict, expectedAction: null, expectedFields: [], expectedCandidates: [], issueTags: [], note: "" })}
    />;
  } else if (view === "inquiry") {
    content = <InquiryView inquiry={current} busy={busy} confirm={(candidate) => {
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
.tc-channel-warning{margin-bottom:12px;padding:13px 15px;display:flex;align-items:center;gap:12px;border:2px solid #d7822f;border-radius:9px;color:#713d0d;background:#fff3df}.tc-channel-warning strong{font-size:12px}.tc-channel-warning span{font-size:10px;font-weight:700}
.tc-inquiries{display:flex;gap:10px;margin-bottom:14px;padding-bottom:4px;overflow-x:auto}.tc-inquiry{flex:0 0 230px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;text-align:left;background:#fff}.tc-inquiry:hover{border-color:#9dbfb2}.tc-inquiry.active{border-color:var(--g);box-shadow:0 0 0 1px var(--g)}.tc-inquiry header{display:flex;justify-content:space-between;gap:8px;align-items:baseline}.tc-inquiry header strong{font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tc-inquiry header time{flex:0 0 auto;color:var(--muted);font-size:9px}.tc-inquiry>small{display:block;margin:5px 0 7px;color:var(--muted);font-size:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tc-inquiry-badges{display:flex;flex-wrap:wrap;gap:5px}.tc-metrics-note{margin:4px 0 12px;color:var(--muted);font-size:10px}
.trial-console{--g:#1f6b52;--ink:#17231f;--muted:#697872;--line:#dfe7e3;--bg:#f3f6f4;color:var(--ink);font:14px Inter,"PingFang SC","Microsoft YaHei",sans-serif;box-sizing:border-box}.trial-console *{box-sizing:border-box}.trial-console button,.trial-console input,.trial-console textarea{font:inherit}.trial-console button{cursor:pointer}.trial-console button:disabled{cursor:not-allowed;opacity:.5}.tc-shell{min-height:100vh;background:var(--bg)}.tc-side{position:fixed;inset:0 auto 0 0;width:230px;padding:24px 15px;display:flex;flex-direction:column;color:#eef7f3;background:linear-gradient(160deg,#173f34,#102c25)}.tc-brand{display:flex;gap:11px;align-items:center;margin:0 7px 28px}.tc-brand i,.tc-login i{display:grid;width:38px;height:38px;place-items:center;border-radius:10px;color:#fff;background:#2c8063;font-style:normal;font-weight:800}.tc-brand strong,.tc-brand small,.tc-side nav strong,.tc-side nav small{display:block}.tc-brand small,.tc-side nav small{margin-top:3px;color:#91a8a0;font-size:10px}.tc-side nav{display:grid;gap:7px}.tc-side nav button{padding:11px;border:1px solid transparent;border-radius:9px;color:#d8e4df;text-align:left;background:transparent}.tc-side nav button.active,.tc-side nav button:hover{border-color:#ffffff14;background:#ffffff12}.tc-worker{margin-top:auto;padding:13px;border:1px solid #ffffff17;border-radius:9px;font-size:11px}.tc-worker small{display:block;margin:5px 0 0 13px;color:#8da29a}.tc-dot{display:inline-block;width:7px;height:7px;margin-right:6px;border-radius:50%;background:#e17b71}.tc-dot.tc-online{background:#55ce91}.tc-dot.tc-busy{background:#eeb95d}.tc-shell>main{margin-left:230px}.tc-head{min-height:104px;padding:21px 28px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);background:#ffffffd9}.tc-head small{color:var(--g);font-size:10px;font-weight:800}.tc-head h1{margin:6px 0 3px;font-size:24px}.tc-head p{margin:0;color:var(--muted);font-size:11px}.tc-head>button{padding:10px;border:1px solid var(--line);border-radius:8px;background:#fff}.tc-content{max-width:1450px;margin:auto;padding:20px 24px 40px}.tc-mobile{display:none}.tc-stack{display:grid;gap:15px}.tc-two{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:15px;align-items:start}.tc-panel{min-width:0;border:1px solid var(--line);border-radius:11px;background:#fff;overflow:hidden}.tc-panel>header{min-height:62px;padding:14px 17px;display:flex;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line)}.tc-panel h2{margin:0;font-size:14px}.tc-panel header p{margin:4px 0 0;color:#89968f;font-size:9px}.tc-badge{display:inline-block;padding:4px 7px;border:1px solid #d8e1dd;border-radius:15px;color:#607069;background:#f5f7f6;font-size:8px;font-weight:800}.tc-success,.tc-online,.tc-confirmed,.tc-improved,.tc-completed{color:#216b4d;border-color:#c8e2d6;background:#edf7f2}.tc-warning,.tc-candidate,.tc-unknown,.tc-running,.tc-busy{color:#8a601f;border-color:#e8d9b8;background:#fbf5e8}.tc-danger,.tc-conflict,.tc-failed,.tc-regressed,.tc-production_review{color:#983f37;border-color:#e8c9c6;background:#fbefee}.tc-violet,.tc-quote_review{color:#675199;border-color:#ded6ee;background:#f4f1fa}.tc-empty{min-height:185px;padding:26px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:#85928c;text-align:center}.tc-empty b{font-size:22px}.tc-empty strong{margin:8px 0 5px;font-size:12px}.tc-empty span{max-width:360px;font-size:9px;line-height:1.6}.tc-alert,.tc-busy{margin-bottom:10px;padding:10px 12px;border:1px solid #cce3d8;border-radius:8px;color:#226a4f;background:#eef8f3;font-size:10px}.tc-alert.error{color:#923e37;border-color:#e8cac7;background:#fbeeed}.tc-alert button{float:right;border:0;background:transparent}.tc-busy{color:#536d63;border-color:#d8e4df;background:#f5f8f7}.tc-chat{min-height:410px;padding:15px;display:flex;flex-direction:column;gap:10px}.tc-msg{max-width:78%;padding:10px 12px;border:1px solid var(--line);border-radius:5px 12px 12px;background:#f7f9f8}.tc-msg.tc-customer{align-self:flex-end;border-radius:12px 5px 12px;background:#eaf4f0}.tc-msg small{color:#89968f;font-size:8px}.tc-msg p{margin:6px 0;line-height:1.65}.tc-msg button{margin-right:4px;padding:4px 6px;border:1px solid var(--line);border-radius:5px;background:#fff;font-size:8px}.tc-msg button.active{color:var(--g);border-color:#9fc8b8}.tc-compose,.tc-form{padding:14px;display:grid;gap:10px;border-top:1px solid var(--line)}.tc-compose label,.tc-form label{display:grid;gap:5px;font-size:9px;font-weight:700}.tc-compose textarea,.tc-form input,.tc-form textarea{width:100%;padding:9px;border:1px solid #d2ddd8;border-radius:7px;resize:vertical}.tc-compose button,.tc-form>button,.tc-candidates article>button,.tc-tasks article>button,.tc-replay button{min-height:38px;padding:8px 12px;border:1px solid var(--g);border-radius:7px;color:#fff;background:var(--g);font-size:10px;font-weight:800}.tc-drawing-picker{padding:10px;border:1px dashed #9ebdaf;border-radius:8px;background:#f6faf8}.tc-drawing-picker input{padding:7px;background:#fff}.tc-drawing-picker small,.tc-drawing-hint{color:var(--muted);font-size:8px;line-height:1.5}.tc-drawing-list{display:grid;gap:8px}.tc-drawing-item{padding:10px;border:1px solid var(--line);border-radius:8px;background:#fbfcfb}.tc-drawing-item>header,.tc-drawing-result-head,.tc-drawing-facts article>header{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}.tc-drawing-item>header strong,.tc-drawing-item>header small{display:block}.tc-drawing-item>header small{margin-top:3px;color:var(--muted);font-size:8px}.tc-drawing-item>header>div:last-child{display:flex;align-items:center;gap:5px}.tc-drawing-item>header button{min-height:auto;padding:4px 6px;border:1px solid var(--line);border-radius:5px;color:var(--muted);background:#fff;font-size:8px}.tc-drawing-error,.tc-drawing-review,.tc-drawing-empty{margin:8px 0 0;padding:7px;border-radius:6px;font-size:8px;line-height:1.5}.tc-drawing-error{color:#913f38;background:#fbeeed}.tc-drawing-review{color:#815d21;background:#faf4e7}.tc-drawing-empty{color:var(--muted);background:#f3f6f4}.tc-drawing-result{margin-top:9px;padding-top:9px;border-top:1px solid var(--line)}.tc-drawing-result-head small{color:var(--muted);font-size:8px}.tc-drawing-facts{margin-top:8px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}.tc-drawing-facts article{min-width:0;padding:8px;border:1px solid #dbe6e1;border-radius:7px;background:#fff}.tc-drawing-facts article header{font-size:8px}.tc-drawing-facts article header span{color:var(--g);font-weight:800}.tc-drawing-facts article>b,.tc-drawing-facts article>small,.tc-drawing-facts article>code{display:block;margin-top:5px}.tc-drawing-facts article>b{font-size:10px}.tc-drawing-facts article>small,.tc-drawing-facts article>code{color:var(--muted);font-size:7px;overflow-wrap:anywhere}.tc-drawing-facts blockquote{margin:6px 0;padding:6px;border-left:2px solid #7eb09e;background:#f0f6f3;font-size:8px;line-height:1.5}.tc-drawing-codes{margin-top:7px;padding:7px;border-radius:6px;font-size:8px}.tc-drawing-codes strong,.tc-drawing-codes code{display:block}.tc-drawing-codes code{margin-top:4px;overflow-wrap:anywhere}.tc-drawing-codes.danger{color:#913f38;background:#fbeeed}.tc-drawing-codes.warning{color:#815d21;background:#faf4e7}.tc-drawing-codes>span{display:block;margin-top:3px;font-size:10px}.tc-drawing-codes details{margin-top:5px}.tc-drawing-codes summary{cursor:pointer;font-weight:700;font-size:9px}.tc-drawing-codes ul{margin:6px 0 0;padding-left:14px}.tc-drawing-codes li{margin-top:4px}.tc-drawing-codes li span{font-size:9px}.tc-drawing-codes li code{opacity:.75}.tc-chain{list-style:none;margin:0;padding:11px 17px}.tc-chain li{display:flex;gap:10px;align-items:center;padding:8px 0}.tc-chain li>b,.tc-flow li>b{display:grid;width:26px;height:26px;place-items:center;border-radius:8px;color:var(--g);background:#eaf4f0;font-size:9px}.tc-chain span{font-size:10px}.tc-chain small{display:block;color:#89968f;font-size:8px}.tc-note{margin:0 14px 14px;padding:10px;border-radius:7px;color:#805b22;background:#faf4e7;font-size:9px;line-height:1.6}.tc-stats,.tc-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.tc-stats>div,.tc-metrics>div{padding:14px;border:1px solid var(--line);border-radius:9px;color:var(--muted);background:#fff;font-size:9px}.tc-stats strong,.tc-metrics strong{display:block;margin-top:6px;color:var(--ink);font-size:16px}.tc-candidates{padding:13px;display:grid;grid-template-columns:repeat(3,1fr);gap:10px}.tc-candidates>article,.tc-tasks>article{padding:12px;border:1px solid var(--line);border-radius:8px;background:#fbfcfb}.tc-candidates article>header{display:flex;justify-content:space-between;gap:8px}.tc-candidates h3{margin:4px 0;font-size:11px}.tc-candidates p,.tc-candidates summary,.tc-candidates blockquote{font-size:8px;line-height:1.55}.tc-candidates details{margin:8px 0}.tc-candidates blockquote{margin:6px 0;padding:7px;border-left:2px solid #7eb09e;background:#f0f6f3}.tc-candidates blockquote small{display:block;color:#88958f}.tc-conflict{padding:7px;border-radius:6px;color:#8f4039;background:#faeceb;font-size:8px}.tc-flow{list-style:none;margin:0;padding:16px;display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.tc-flow li{display:flex;gap:8px;align-items:center;font-size:9px}.tc-tasks{padding:13px;display:grid;gap:9px}.tc-tasks time{float:right;color:#89968f;font-size:8px}.tc-tasks h3{margin:9px 0 4px;font-size:11px}.tc-tasks p,.tc-tasks small{display:block;color:var(--muted);font-size:9px}.tc-tasks button{width:100%;margin-top:9px}.tc-check{display:flex;padding:15px;gap:8px;font-size:9px}.tc-metrics{grid-template-columns:repeat(5,1fr)}.tc-run-grid{display:grid;grid-template-columns:260px minmax(0,1fr);gap:15px;align-items:start}.tc-run-list{display:grid}.tc-run-list>button{padding:10px;border:0;border-bottom:1px solid var(--line);text-align:left;background:#fff}.tc-run-list>button.active{box-shadow:inset 3px 0 var(--g);background:#eef6f3}.tc-run-list strong,.tc-run-list small{display:block;margin-top:5px;font-size:9px}.tc-run-list small{color:#89968f}.tc-legend,.tc-versions{padding:9px 13px;color:#607069;background:#f2f6f4;font-size:8px}.tc-nodes{list-style:none;margin:0;padding:13px}.tc-nodes>li{display:grid;grid-template-columns:24px 1fr;gap:8px;margin-bottom:10px}.tc-nodes>li>b{display:grid;width:24px;height:24px;place-items:center;border-radius:50%;color:#fff;background:var(--g);font-size:8px}.tc-nodes article{padding:10px;border:1px solid var(--line);border-radius:8px}.tc-nodes header{display:flex;justify-content:space-between;font-size:9px}.tc-nodes header span{color:#89968f}.tc-nodes p{font-size:9px}.tc-nodes p em{margin-right:7px;color:var(--g);font-style:normal;font-weight:800}.tc-nodes details,.tc-nodes summary{font-size:8px}.tc-nodes dl{display:grid;grid-template-columns:80px 1fr;gap:5px}.tc-nodes dd{margin:0}.tc-nodes h4{margin:8px 0 4px}.tc-nodes blockquote{margin:4px 0;padding:6px;border-left:2px solid #82b09f;background:#f2f6f4}.tc-eval{margin:0 13px 13px;border:1px solid var(--line);border-radius:8px}.tc-verdicts{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}.tc-verdicts button{padding:7px;border:1px solid var(--line);border-radius:6px;background:#fff}.tc-verdicts button.active{color:var(--g);border-color:#8fbca9;background:#eaf5f0}.tc-eval fieldset{border:1px solid var(--line);border-radius:6px;font-size:8px}.tc-eval fieldset label{display:inline-flex;margin:4px 10px 4px 0}.tc-replay{margin:0 13px 13px;padding:11px;display:flex;align-items:center;justify-content:space-between;border:1px dashed #9ab9ad;border-radius:8px}.tc-replay h3,.tc-replay p{margin:0}.tc-replay p{margin-top:3px;color:var(--muted);font-size:8px}.tc-compare{padding:14px}.tc-compare p{font-size:9px}.tc-login{min-height:100vh;display:grid;place-items:center;padding:20px;background:linear-gradient(145deg,#eff6f3,#dcebe5)}.tc-login form{width:min(420px,100%);padding:30px;border:1px solid var(--line);border-radius:16px;background:#fff;box-shadow:0 20px 60px #153c2e20}.tc-login small{display:block;margin:18px 0 5px;color:var(--g);font-size:9px}.tc-login h1{margin:6px 0}.tc-login p{color:var(--muted);font-size:11px;line-height:1.6}.tc-login label{display:grid;gap:6px;font-size:9px;font-weight:800}.tc-login input{padding:10px;border:1px solid #cad8d2;border-radius:7px}.tc-login em{display:block;margin-top:8px;color:#963f37}.tc-login button{width:100%;margin-top:12px;padding:11px;border:0;border-radius:7px;color:#fff;background:var(--g)}
@media(max-width:1000px){.tc-two{grid-template-columns:1fr}.tc-candidates{grid-template-columns:repeat(2,1fr)}.tc-run-grid{grid-template-columns:220px 1fr}}@media(max-width:760px){.tc-side{display:none}.tc-shell>main{margin-left:0}.tc-head{padding:16px}.tc-head p{font-size:9px}.tc-mobile{position:sticky;top:0;z-index:5;padding:6px;display:grid;grid-template-columns:repeat(4,1fr);border-bottom:1px solid var(--line);background:#fff}.tc-mobile button{padding:9px 3px;border:0;border-radius:6px;background:#fff;font-size:9px}.tc-mobile button.active{color:var(--g);background:#eaf4f0}.tc-content{padding:10px}.tc-run-grid{grid-template-columns:1fr}}@media(max-width:540px){.tc-head>button{font-size:9px}.tc-stats,.tc-metrics{grid-template-columns:1fr 1fr}.tc-candidates,.tc-flow,.tc-drawing-facts{grid-template-columns:1fr}.tc-msg{max-width:92%}.tc-panel>header{align-items:flex-start}.tc-replay{align-items:flex-start;flex-direction:column;gap:9px}}
.tc-side-link{display:block;padding:11px;border:1px solid transparent;border-radius:9px;color:#d8e4df;text-align:left;text-decoration:none}.tc-side-link:hover{border-color:#ffffff14;background:#ffffff12}.tc-side-link strong,.tc-side-link small{display:block}.tc-side-link small{margin-top:3px;color:#91a8a0;font-size:9px}
`;

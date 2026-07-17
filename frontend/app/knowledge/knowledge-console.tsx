"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import type {
  CandidateDecisionAction,
  ChunkDecisionAction,
  KnowledgeAnswer,
  KnowledgeCategory,
  KnowledgeDocument,
  KnowledgeGateway,
  KnowledgePublishInput,
  KnowledgeReview,
  SourceLocator,
} from "./knowledge-contracts";

const CATEGORIES: Array<{ value: KnowledgeCategory; label: string }> = [
  { value: "process_technology", label: "工艺技术" },
  { value: "quality_standard", label: "质量规范" },
  { value: "equipment_material", label: "设备材料" },
  { value: "quoting_commercial", label: "报价商务" },
  { value: "packaging_logistics", label: "包装物流" },
  { value: "other", label: "其他" },
];

const STATUS: Record<KnowledgeDocument["status"], { label: string; tone: string }> = {
  queued: { label: "等待处理", tone: "waiting" },
  processing: { label: "正在处理", tone: "working" },
  review_required: { label: "待审核", tone: "review" },
  published: { label: "已发布", tone: "published" },
  rejected: { label: "已拒绝", tone: "muted" },
  failed: { label: "处理失败", tone: "failed" },
  deactivated: { label: "已停用", tone: "muted" },
};

const RECORD_TYPES: Record<string, string> = {
  material: "材料台账",
  material_price: "材料价格",
  machine: "设备能力",
  process_capability: "工艺能力",
  quality_boundary: "质量边界",
};

type View = "documents" | "review" | "answers";

function categoryLabel(category: KnowledgeCategory): string {
  return CATEGORIES.find((item) => item.value === category)?.label ?? category;
}

function dateTime(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

function fileSize(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${Math.round(value / 102.4) / 10} KB`;
  return `${Math.round(value / 1024 / 102.4) / 10} MB`;
}

function sourceLabel(source: SourceLocator): string {
  const parts: string[] = [];
  if (source.page) parts.push(`第 ${source.page} 页`);
  if (source.sheet) parts.push(`工作表 ${source.sheet}`);
  if (source.cellRange) parts.push(source.cellRange);
  if (source.section) parts.push(source.section);
  if (source.lineStart) parts.push(`第 ${source.lineStart}${source.lineEnd ? `–${source.lineEnd}` : ""} 行`);
  return parts.join(" · ") || "原始资料";
}

export function changedConflict(error: unknown): { candidateId: string; recordId: string | null } | null {
  if (!(error instanceof Error) || !("currentConflictRecordId" in error) || !("candidateId" in error)) return null;
  const recordId = error.currentConflictRecordId;
  const candidateId = error.candidateId;
  return (typeof recordId === "string" || recordId === null) && typeof candidateId === "string"
    ? { candidateId, recordId }
    : null;
}

function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="kc-empty"><b>知</b><strong>{title}</strong><span>{detail}</span></div>;
}

function Status({ status }: { status: KnowledgeDocument["status"] }) {
  const copy = STATUS[status];
  return <span className={`kc-status kc-${copy.tone}`}><i />{copy.label}</span>;
}

function UploadDialog({
  gateway,
  versionTarget,
  close,
  completed,
}: {
  gateway: KnowledgeGateway;
  versionTarget: KnowledgeDocument | null;
  close: () => void;
  completed: (document: KnowledgeDocument) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState(versionTarget?.title ?? "");
  const [category, setCategory] = useState<KnowledgeCategory>(versionTarget?.category ?? "process_technology");
  const [notes, setNotes] = useState(versionTarget?.notes ?? "");
  const [cloudAiAllowed, setCloudAiAllowed] = useState(true);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!file || !confirmed || (!versionTarget && !title.trim())) return;
    setBusy(true);
    setError("");
    try {
      const document = versionTarget
        ? await gateway.uploadVersion(versionTarget.id, { file, notes, cloudAiAllowed })
        : await gateway.uploadDocument({ file, title: title.trim(), category, notes, cloudAiAllowed });
      completed(document);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "上传失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  };

  return <div className="kc-modal-layer" role="presentation">
    <button className="kc-scrim" aria-label="关闭上传窗口" type="button" onClick={close} />
    <form className="kc-modal" onSubmit={submit} role="dialog" aria-modal="true" aria-labelledby="knowledge-upload-title">
      <header><div><span>知识入库</span><h2 id="knowledge-upload-title">{versionTarget ? `上传 ${versionTarget.title} 的新版本` : "上传工厂知识资料"}</h2><p>上传后先由程序处理，再由你审核；不会直接进入 Agent 检索。</p></div><button type="button" onClick={close} aria-label="关闭">×</button></header>
      <label className="kc-drop">
        <input type="file" accept=".pdf,.docx,.xlsx,.csv,.tsv,.md,.txt,.json,.xml" onChange={(event) => setFile(event.target.files?.[0] ?? null)} />
        <b>{file ? "已选择文件" : "点击选择资料"}</b>
        <strong>{file?.name ?? "PDF、Word、Excel、CSV、Markdown 或纯文本"}</strong>
        <small>{file ? `${fileSize(file.size)} · ${file.type || "自动识别格式"}` : "扫描件首版不能 OCR；CAD/NC 文件仅归档，不进入检索"}</small>
      </label>
      {!versionTarget && <div className="kc-form-grid">
        <label><span>资料名称</span><input required maxLength={512} value={title} onChange={(event) => setTitle(event.target.value)} placeholder="例如：VMC 设备能力表" /></label>
        <label><span>资料大类</span><select value={category} onChange={(event) => setCategory(event.target.value as KnowledgeCategory)}>{CATEGORIES.map((item) => <option value={item.value} key={item.value}>{item.label}</option>)}</select></label>
      </div>}
      <label className="kc-wide-field"><span>备注（可选）</span><textarea rows={3} maxLength={4000} value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="版本来源、适用机型、有效期等" /></label>
      <label className="kc-cloud-choice"><input type="checkbox" checked={cloudAiAllowed} onChange={(event) => setCloudAiAllowed(event.target.checked)} /><span><strong>允许调用 DeepSeek 云端分析</strong><small>{cloudAiAllowed ? "用于细分类和结构化抽取；文件解析、切片和向量生成仍在本地。" : "不发送云端；系统只做本地解析、切片和 RAG 向量化，不自动生成 SQL 台账候选。"}</small></span></label>
      <label className="kc-confirm"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /><span>我确认这是<strong>工厂通用资料</strong>；客户图纸、合同和单次询单附件请放到对应询单。</span></label>
      {error && <div className="kc-alert error" role="alert">{error}</div>}
      <footer><button type="button" className="kc-secondary" onClick={close}>取消</button><button className="kc-primary" disabled={!file || !confirmed || busy || (!versionTarget && !title.trim())}>{busy ? "正在上传…" : versionTarget ? "上传新版本" : "上传并进入处理队列"}</button></footer>
    </form>
  </div>;
}

interface ChunkDraft {
  id: string;
  action: ChunkDecisionAction | "";
  content: string;
  original: string;
  source: SourceLocator;
}

interface FactDraft {
  id: string;
  action: CandidateDecisionAction | "";
  payload: string;
  recordType: string;
  recordKey: string;
  confidence: number;
  conflictRecordId: string | null;
  source: SourceLocator;
}

export function ReviewWorkspace({
  review,
  busy,
  publish,
}: {
  review: KnowledgeReview;
  busy: boolean;
  publish: (input: KnowledgePublishInput) => Promise<void>;
}) {
  const [chunks, setChunks] = useState<ChunkDraft[]>(review.chunks.map((chunk) => ({
    id: chunk.id,
    action: chunk.reviewAction ?? "",
    content: chunk.reviewedContent ?? chunk.content,
    original: chunk.content,
    source: chunk.source,
  })));
  const [facts, setFacts] = useState<FactDraft[]>(review.structuredFacts.map((fact) => ({
    id: fact.id,
    action: fact.reviewAction ?? "",
    payload: JSON.stringify(fact.reviewedPayload ?? fact.payload, null, 2),
    recordType: fact.recordType,
    recordKey: fact.reviewedRecordKey ?? fact.recordKey,
    confidence: fact.confidence,
    conflictRecordId: fact.conflictRecordId,
    source: fact.source,
  })));
  const [confirmed, setConfirmed] = useState(review.document.factoryGenericConfirmed);
  const [error, setError] = useState("");

  const submit = async () => {
    setError("");
    if (!confirmed) {
      setError("发布前必须确认资料属于工厂通用知识。");
      return;
    }
    if (chunks.some((chunk) => !chunk.action)) {
      setError("请逐条选择每个 RAG 段落是接受、修改还是忽略。");
      return;
    }
    if (facts.some((fact) => !fact.action)) {
      setError("请逐条选择每个 SQL 台账候选的审核结果。");
      return;
    }
    try {
      const decisions = facts.map((fact) => {
        let payload: Record<string, unknown> | undefined;
        if (fact.action !== "ignore") {
          const parsed: unknown = JSON.parse(fact.payload);
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(`${RECORD_TYPES[fact.recordType] ?? "台账"}内容必须是 JSON 对象。`);
          payload = parsed as Record<string, unknown>;
        }
        return {
          candidateId: fact.id,
          action: fact.action as CandidateDecisionAction,
          payload,
          conflictRecordId: fact.conflictRecordId ?? undefined,
        };
      });
      await publish({
        decisions,
        chunkDecisions: chunks.map((chunk) => ({
          chunkId: chunk.id,
          action: chunk.action as ChunkDecisionAction,
          content: chunk.action === "accept" && chunk.content !== chunk.original ? chunk.content : undefined,
        })),
        factoryGenericConfirmed: true,
      });
    } catch (cause) {
      const conflict = changedConflict(cause);
      if (conflict) {
        setFacts((items) => items.map((fact) => fact.id === conflict.candidateId
          ? { ...fact, action: "", conflictRecordId: conflict.recordId }
          : fact));
        setError(conflict.recordId
          ? "发布时发现新的台账冲突。请重新选择替换旧数据、两条都保留或忽略。"
          : "原有台账冲突已经消失。请重新选择接受或忽略这条候选。"
        );
      } else {
        setError(cause instanceof Error ? cause.message : "审核发布失败。");
      }
    }
  };

  return <div className="kc-review-stack">
    <section className="kc-review-summary"><div><span>正在审核</span><h2>{review.document.title}</h2><p>{review.document.filename} · v{review.document.version} · {categoryLabel(review.document.category)}</p></div><div><b>{chunks.length}</b><span>RAG 段落</span></div><div><b>{facts.length}</b><span>台账候选</span></div></section>
    {review.document.warnings.length > 0 && <div className="kc-alert warning"><strong>处理提醒</strong>{review.document.warnings.join("；")}</div>}
    <section className="kc-review-section"><header><div><span>01</span><h3>RAG 知识段落</h3></div><p>逐段接受、修改或忽略。修改后会在本地重新生成向量。</p></header>
      {chunks.length === 0 ? <Empty title="没有 RAG 段落" detail="这份资料可能只生成结构化台账，或格式需要人工处理。" /> : <div className="kc-review-items">{chunks.map((chunk, index) => <article key={chunk.id} className={chunk.action === "ignore" ? "ignored" : ""}>
        <div className="kc-item-head"><b>段落 {index + 1}</b><span>{sourceLabel(chunk.source)}</span><select aria-label={`段落 ${index + 1} 的审核决定`} value={chunk.action} onChange={(event) => setChunks((items) => items.map((item) => item.id === chunk.id ? { ...item, action: event.target.value as ChunkDraft["action"] } : item))}><option value="">请选择审核结果</option><option value="accept">接受 / 修改</option><option value="ignore">忽略</option></select></div>
        <textarea aria-label={`段落 ${index + 1} 内容`} rows={5} disabled={chunk.action === "ignore"} value={chunk.content} onChange={(event) => setChunks((items) => items.map((item) => item.id === chunk.id ? { ...item, content: event.target.value } : item))} />
      </article>)}</div>}
    </section>
    <section className="kc-review-section"><header><div><span>02</span><h3>SQL 台账候选</h3></div><p>设备、材料、价格、工艺和质量边界进入结构化数据库。</p></header>
      {facts.length === 0 ? <Empty title="没有台账候选" detail="商务政策、包装规范和普通作业说明通常只进入 RAG。" /> : <div className="kc-review-items">{facts.map((fact) => <article key={fact.id} className={fact.action === "ignore" ? "ignored" : ""}>
        <div className="kc-item-head"><div><b>{RECORD_TYPES[fact.recordType] ?? fact.recordType}</b><small>{fact.recordKey} · 置信度 {Math.round(fact.confidence * 100)}%</small></div><span>{sourceLabel(fact.source)}</span><select aria-label={`${fact.recordKey} 的审核决定`} value={fact.action} onChange={(event) => setFacts((items) => items.map((item) => item.id === fact.id ? { ...item, action: event.target.value as FactDraft["action"] } : item))}>{fact.conflictRecordId ? <><option value="">请选择审核结果（存在冲突）</option><option value="replace">替换旧数据</option><option value="keep_both">两条都保留</option><option value="ignore">忽略新数据</option></> : <><option value="">请选择审核结果</option><option value="accept">接受</option><option value="ignore">忽略</option></>}</select></div>
        {fact.conflictRecordId && <div className="kc-conflict">发现同一业务键的已发布数据。请明确选择，不会静默覆盖。</div>}
        <textarea className="kc-code" aria-label={`${fact.recordKey} 数据`} rows={8} spellCheck={false} disabled={fact.action === "ignore"} value={fact.payload} onChange={(event) => setFacts((items) => items.map((item) => item.id === fact.id ? { ...item, payload: event.target.value } : item))} />
      </article>)}</div>}
    </section>
    <section className="kc-publish"><label><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /><span><strong>确认这是工厂通用资料</strong><small>不包含客户图纸、客户合同、客户隐私或单次询单专属要求。</small></span></label>{error && <div className="kc-alert error" role="alert">{error}</div>}<button className="kc-primary" disabled={busy || !confirmed} onClick={() => void submit()}>{busy ? "正在发布…" : "审核完成并发布"}</button></section>
  </div>;
}

function AnswerPreview({ gateway }: { gateway: KnowledgeGateway }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<KnowledgeAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!question.trim()) return;
    setBusy(true); setError(""); setAnswer(null);
    try { setAnswer(await gateway.previewAnswer(question.trim())); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "问答验证失败。"); }
    finally { setBusy(false); }
  };
  return <div className="kc-answer-grid"><section className="kc-answer-card"><span>检索验证</span><h2>用真实问题检查已发布知识</h2><p>只检索已审核发布的资料。找不到可靠证据时，系统应明确拒绝回答，而不是猜。</p><form onSubmit={submit}><label>测试问题<textarea rows={5} value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="例如：VMC-01 最大 X 行程是多少？" /></label><button className="kc-primary" disabled={busy || !question.trim()}>{busy ? "正在检索…" : "开始验证"}</button></form>{error && <div className="kc-alert error">{error}</div>}</section><section className="kc-answer-card result"><span>回答结果</span>{!answer ? <Empty title="等待测试问题" detail="发布资料后，在左侧输入一个工厂业务问题。" /> : <><div className={`kc-answer-state ${answer.refused ? "refused" : "answered"}`}>{answer.refused ? "证据不足 · 已拒答" : "找到已发布证据"}</div><blockquote>{answer.answer}</blockquote><h3>引用来源</h3>{answer.citations.length === 0 ? <p className="kc-muted">没有引用任何资料。</p> : <ol>{answer.citations.map((citation) => <li key={citation.chunkId}><strong>{citation.documentTitle} · v{citation.documentVersion}</strong><span>{sourceLabel(citation.source)} · 相似度 {Math.round(citation.similarity * 100)}%</span></li>)}</ol>}</>}</section></div>;
}

export function KnowledgeConsole({
  gateway,
  initialDocuments = [],
}: {
  gateway: KnowledgeGateway;
  initialDocuments?: KnowledgeDocument[];
}) {
  const [documents, setDocuments] = useState(initialDocuments);
  const [view, setView] = useState<View>("documents");
  const [loading, setLoading] = useState(initialDocuments.length === 0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [versionTarget, setVersionTarget] = useState<KnowledgeDocument | null>(null);
  const [review, setReview] = useState<KnowledgeReview | null>(null);

  const refresh = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try { setDocuments(await gateway.listDocuments()); setError(""); }
    catch (cause) { if (!quiet) setError(cause instanceof Error ? cause.message : "知识资料加载失败。"); }
    finally { if (!quiet) setLoading(false); }
  }, [gateway]);

  useEffect(() => {
    let active = true;
    void gateway.listDocuments()
      .then((items) => {
        if (active) {
          setDocuments(items);
          setError("");
        }
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : "知识资料加载失败。");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [gateway]);
  const hasActiveJobs = documents.some((document) => document.status === "queued" || document.status === "processing");
  useEffect(() => {
    if (!hasActiveJobs) return;
    const timer = globalThis.setInterval(() => { void refresh(true); }, 2500);
    return () => globalThis.clearInterval(timer);
  }, [hasActiveJobs, refresh]);

  const counts = useMemo(() => ({
    all: documents.length,
    processing: documents.filter((item) => item.status === "queued" || item.status === "processing").length,
    review: documents.filter((item) => item.status === "review_required").length,
    published: documents.filter((item) => item.status === "published").length,
  }), [documents]);

  const openReview = async (document: KnowledgeDocument) => {
    setView("review"); setReview(null); setLoading(true); setError("");
    try { setReview(await gateway.getReview(document.id)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "审核草稿加载失败。"); }
    finally { setLoading(false); }
  };

  const publish = async (input: KnowledgePublishInput) => {
    if (!review) return;
    setBusy(true); setError("");
    try {
      await gateway.publish(review.document.id, input);
      await refresh(true);
      setNotice(`${review.document.title} 已审核发布，Agent 现在可以引用。`);
      setReview(null); setView("documents");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "审核发布失败。");
      throw cause;
    } finally { setBusy(false); }
  };

  const documentAction = async (document: KnowledgeDocument, action: "retry" | "deactivate") => {
    setBusy(true); setError("");
    try {
      if (action === "retry") await gateway.retry(document.id);
      else await gateway.deactivate(document.id);
      await refresh(true);
      setNotice(action === "retry" ? `${document.title} 已重新进入处理队列。` : `${document.title} 已停用，Agent 不再检索它。`);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "操作失败。"); }
    finally { setBusy(false); }
  };

  return <div className="knowledge-console"><style>{CSS}</style><div className="kc-shell">
    <aside className="kc-sidebar"><Link className="kc-brand" href="/"><b>知</b><span><strong>知识资料</strong><small>Factory Knowledge</small></span></Link><nav aria-label="知识库导航"><button className={view === "documents" ? "active" : ""} onClick={() => setView("documents")}><i>库</i><span>资料库<small>{counts.all} 份资料</small></span></button><button className={view === "review" ? "active" : ""} onClick={() => setView("review")}><i>审</i><span>审核队列<small>{counts.review} 份待审核</small></span></button><button className={view === "answers" ? "active" : ""} onClick={() => setView("answers")}><i>问</i><span>问答验证<small>检查引用与拒答</small></span></button><Link href="/usage"><i>量</i><span>Token 用量<small>查看模型调用统计</small></span></Link></nav><div className="kc-safety"><strong><i /> 本地知识服务</strong><span>文件和向量保留在工厂环境</span><Link href="/">返回询单试运行</Link></div></aside>
    <main><header className="kc-header"><div><span>老板内测 · 无需登录</span><h1>{view === "documents" ? "工厂知识库" : view === "review" ? "资料审核" : "知识问答验证"}</h1><p>{view === "documents" ? "先上传，后处理，再审核发布。未经审核的内容不会被 Agent 检索。" : view === "review" ? "你决定哪些内容进入 RAG，哪些业务事实进入 SQL 台账。" : "用真实问题验证已发布资料的检索效果和来源。"}</p></div><div className="kc-header-actions"><button className="kc-secondary" onClick={() => void refresh()} disabled={loading}>{loading ? "正在刷新…" : "刷新状态"}</button><button className="kc-primary" onClick={() => { setVersionTarget(null); setUploadOpen(true); }}>＋ 上传资料</button></div></header>
      <div className="kc-content">{error && <div className="kc-alert error" role="alert"><button onClick={() => setError("")}>×</button>{error}</div>}{notice && <div className="kc-alert success"><button onClick={() => setNotice("")}>×</button>{notice}</div>}
        {view === "documents" && <><section className="kc-boundary"><div><span>LOCAL</span><h2>本地处理</h2><p>格式解析、文字清洗、段落切分、BGE 向量生成、pgvector 与 SQL 数据库存储。</p><small>资料原件和向量留在本地环境</small></div><div><span>CLOUD · 可关闭</span><h2>DeepSeek 云端</h2><p>只在你允许时用于细分类、结构化抽取和知识问答生成。</p><small>关闭后仍可本地解析并进入 RAG 审核</small></div></section><section className="kc-metrics"><div><span>全部资料</span><strong>{counts.all}</strong></div><div><span>后台处理中</span><strong>{counts.processing}</strong></div><div><span>等待你审核</span><strong>{counts.review}</strong></div><div><span>已经发布</span><strong>{counts.published}</strong></div></section><section className="kc-panel"><header><div><h2>知识资料</h2><p>列表直接读取数据库，刷新网页不会丢失。</p></div>{hasActiveJobs && <span className="kc-live"><i /> 自动刷新处理中</span>}</header>{loading && documents.length === 0 ? <Empty title="正在连接本地知识服务" detail="读取数据库中的资料列表……" /> : documents.length === 0 ? <Empty title="还没有知识资料" detail="上传第一份工厂通用资料，系统会自动进入处理队列。" /> : <div className="kc-table-wrap"><table><thead><tr><th>资料</th><th>大类 / AI 细分类</th><th>版本</th><th>处理结果</th><th>更新时间</th><th><span className="kc-sr">操作</span></th></tr></thead><tbody>{documents.map((document) => <tr key={document.id}><td><strong>{document.title}</strong><span>{document.filename} · {fileSize(document.sizeBytes)}</span></td><td><b>{categoryLabel(document.category)}</b><span>{document.fineCategories.length ? document.fineCategories.join(" · ") : "等待 AI 细分"}</span></td><td><strong>v{document.version}</strong><span>{document.activeVersion ? `当前发布 v${document.activeVersion}` : "尚未发布"}</span></td><td><Status status={document.status} /><span>{document.chunkCount} 段 RAG · {document.structuredFactCount} 条台账</span></td><td><strong>{dateTime(document.updatedAt)}</strong><span>{document.cloudAiAllowed ? "允许云端分析" : "仅本地处理"}</span></td><td><div className="kc-row-actions">{document.status === "review_required" && <button className="primary" onClick={() => void openReview(document)}>开始审核</button>}{document.status === "failed" && <button onClick={() => void documentAction(document, "retry")} disabled={busy}>重新处理</button>}{document.status === "published" && <><button onClick={() => { setVersionTarget(document); setUploadOpen(true); }}>上传新版本</button><button className="danger" onClick={() => void documentAction(document, "deactivate")} disabled={busy}>停用</button></>}{(document.status === "queued" || document.status === "processing") && <span>请等待后台处理</span>}</div></td></tr>)}</tbody></table></div>}</section></>}
        {view === "review" && (loading ? <Empty title="正在读取 AI 草稿" detail="加载 RAG 段落和 SQL 台账候选……" /> : review ? <ReviewWorkspace key={`${review.document.id}-${review.document.version}`} review={review} busy={busy} publish={publish} /> : <section className="kc-panel"><header><div><h2>审核队列</h2><p>选择一份待审核资料进入逐条确认。</p></div></header>{counts.review === 0 ? <Empty title="当前没有待审核资料" detail="后台处理完成后，资料会自动出现在这里。" /> : <div className="kc-review-queue">{documents.filter((item) => item.status === "review_required").map((document) => <button key={document.id} onClick={() => void openReview(document)}><span><Status status={document.status} /><small>{categoryLabel(document.category)} · v{document.version}</small></span><strong>{document.title}</strong><p>{document.chunkCount} 个 RAG 段落 · {document.structuredFactCount} 条 SQL 台账候选</p><b>进入审核 →</b></button>)}</div>}</section>)}
        {view === "answers" && <AnswerPreview gateway={gateway} />}
      </div>
    </main>
    {uploadOpen && <UploadDialog gateway={gateway} versionTarget={versionTarget} close={() => setUploadOpen(false)} completed={(document) => { setUploadOpen(false); setVersionTarget(null); setDocuments((items) => [document, ...items.filter((item) => item.id !== document.id)]); setNotice(`${document.title} 已上传，正在等待后台处理。`); }} />}
  </div></div>;
}

const CSS = String.raw`
.knowledge-console{--green:#176049;--green2:#24785c;--ink:#17231f;--muted:#697973;--line:#dde6e2;--soft:#f3f7f5;--orange:#d97745;min-height:100vh;color:var(--ink);background:#f1f5f3;font:14px Inter,"PingFang SC","Microsoft YaHei",sans-serif}.knowledge-console *{box-sizing:border-box}.knowledge-console button,.knowledge-console input,.knowledge-console textarea,.knowledge-console select{font:inherit}.knowledge-console button{cursor:pointer}.knowledge-console button:disabled{cursor:not-allowed;opacity:.55}.kc-shell{min-height:100vh}.kc-sidebar{position:fixed;inset:0 auto 0 0;width:238px;padding:25px 16px;display:flex;flex-direction:column;color:#ecf6f2;background:linear-gradient(165deg,#173f34,#0d2922)}.kc-brand{display:flex;align-items:center;gap:11px;margin:0 8px 31px;color:inherit;text-decoration:none}.kc-brand>b{display:grid;width:40px;height:40px;place-items:center;border-radius:11px;background:#2d8063;font-size:17px}.kc-brand strong,.kc-brand small{display:block}.kc-brand small{margin-top:3px;color:#8da79e;font-size:9px;letter-spacing:.08em}.kc-sidebar nav{display:grid;gap:7px}.kc-sidebar nav button{display:flex;align-items:center;gap:10px;padding:10px;border:1px solid transparent;border-radius:9px;color:#d9e7e2;text-align:left;background:transparent}.kc-sidebar nav button:hover,.kc-sidebar nav button.active{border-color:#ffffff17;background:#ffffff11}.kc-sidebar nav i{display:grid;width:28px;height:28px;place-items:center;border-radius:7px;background:#ffffff0d;font-style:normal;font-size:10px;font-weight:800}.kc-sidebar nav span,.kc-sidebar nav small{display:block}.kc-sidebar nav span{font-size:11px;font-weight:700}.kc-sidebar nav small{margin-top:3px;color:#8fa59d;font-size:8px;font-weight:400}.kc-safety{margin-top:auto;padding:13px;border:1px solid #ffffff16;border-radius:9px;background:#ffffff08}.kc-safety strong,.kc-safety span,.kc-safety a{display:block}.kc-safety strong{font-size:10px}.kc-safety strong i{display:inline-block;width:7px;height:7px;margin-right:6px;border-radius:50%;background:#55ce91}.kc-safety span{margin:6px 0 11px;color:#93a89f;font-size:8px;line-height:1.5}.kc-safety a{padding-top:10px;border-top:1px solid #ffffff12;color:#cfe0da;font-size:9px;text-decoration:none}.kc-shell>main{min-height:100vh;margin-left:238px}.kc-header{min-height:116px;padding:23px 30px;display:flex;align-items:center;justify-content:space-between;gap:22px;border-bottom:1px solid var(--line);background:#ffffffdc;backdrop-filter:blur(12px)}.kc-header>div>span,.kc-modal header span,.kc-answer-card>span,.kc-review-summary>div:first-child>span{color:var(--green2);font-size:9px;font-weight:800;letter-spacing:.09em;text-transform:uppercase}.kc-header h1{margin:7px 0 4px;font-size:25px}.kc-header p{margin:0;color:var(--muted);font-size:10px}.kc-header-actions{display:flex;gap:8px;flex:0 0 auto}.kc-primary,.kc-secondary{min-height:39px;padding:9px 14px;border-radius:7px;font-size:10px;font-weight:800}.kc-primary{border:1px solid var(--green);color:#fff;background:var(--green)}.kc-primary:hover{background:#0f4e3b}.kc-secondary{border:1px solid var(--line);color:var(--ink);background:#fff}.kc-content{max-width:1500px;margin:auto;padding:22px 26px 45px}.kc-boundary{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:13px}.kc-boundary>div{position:relative;overflow:hidden;min-height:145px;padding:21px 23px;border:1px solid var(--line);border-radius:12px;background:#fff}.kc-boundary>div:last-child{color:#fff;border-color:#215645;background:linear-gradient(140deg,#153e33,#245f4d)}.kc-boundary>div::after{position:absolute;right:-26px;bottom:-45px;width:150px;height:150px;border:22px solid #1f705014;border-radius:50%;content:""}.kc-boundary span{color:var(--green);font-size:8px;font-weight:900;letter-spacing:.12em}.kc-boundary>div:last-child span{color:#f2aa83}.kc-boundary h2{margin:9px 0 6px;font-size:18px}.kc-boundary p{max-width:620px;margin:0;color:var(--muted);font-size:10px;line-height:1.65}.kc-boundary>div:last-child p{color:#bed0c9}.kc-boundary small{display:block;margin-top:13px;color:var(--green);font-size:8px;font-weight:800}.kc-boundary>div:last-child small{color:#dbe9e4}.kc-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:13px}.kc-metrics div{padding:15px 17px;border:1px solid var(--line);border-radius:10px;background:#fff}.kc-metrics span{display:block;color:var(--muted);font-size:8px}.kc-metrics strong{display:block;margin-top:7px;font-size:22px}.kc-panel,.kc-review-section,.kc-answer-card{overflow:hidden;border:1px solid var(--line);border-radius:11px;background:#fff}.kc-panel>header,.kc-review-section>header{min-height:64px;padding:14px 17px;display:flex;align-items:center;justify-content:space-between;gap:16px;border-bottom:1px solid var(--line)}.kc-panel h2,.kc-review-section h3{margin:0;font-size:14px}.kc-panel header p,.kc-review-section header p{margin:5px 0 0;color:var(--muted);font-size:9px}.kc-live{color:var(--green);font-size:8px;font-weight:800}.kc-live i{display:inline-block;width:7px;height:7px;margin-right:5px;border-radius:50%;background:#42b77e;animation:kc-pulse 1.5s infinite}@keyframes kc-pulse{50%{opacity:.35}}.kc-table-wrap{overflow-x:auto}.kc-table-wrap table{width:100%;min-width:1050px;border-collapse:collapse}.kc-table-wrap th{padding:9px 13px;color:#84918c;background:#f7f9f8;font-size:7px;text-align:left;text-transform:uppercase}.kc-table-wrap td{padding:13px;border-top:1px solid #edf1ef;vertical-align:middle}.kc-table-wrap tbody tr:first-child td{border-top:0}.kc-table-wrap td>strong,.kc-table-wrap td>b,.kc-table-wrap td>span{display:block}.kc-table-wrap td>strong,.kc-table-wrap td>b{font-size:10px}.kc-table-wrap td>b{color:var(--green)}.kc-table-wrap td>span{margin-top:5px;color:var(--muted);font-size:8px}.kc-status{display:inline-flex!important;align-items:center;gap:5px;width:max-content;padding:4px 7px;border:1px solid #d9e2de;border-radius:15px;color:#607069;background:#f5f7f6;font-size:8px!important;font-weight:800}.kc-status i{width:6px;height:6px;border-radius:50%;background:currentColor}.kc-published{color:#216b4d;border-color:#c8e2d6;background:#edf7f2}.kc-review{color:#8a601f;border-color:#e8d9b8;background:#fbf5e8}.kc-working,.kc-waiting{color:#376486;border-color:#cadce8;background:#eff6fa}.kc-failed{color:#983f37;border-color:#e8c9c6;background:#fbefee}.kc-row-actions{display:flex;align-items:center;gap:5px;justify-content:flex-end}.kc-row-actions button{padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:#fff;font-size:8px;white-space:nowrap}.kc-row-actions button.primary{color:#fff;border-color:var(--green);background:var(--green)}.kc-row-actions button.danger{color:#963f37}.kc-row-actions span{color:var(--muted);font-size:8px;white-space:nowrap}.kc-empty{min-height:210px;padding:28px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:#819089;text-align:center}.kc-empty b{display:grid;width:42px;height:42px;place-items:center;border-radius:12px;color:var(--green);background:#e9f3ef}.kc-empty strong{margin:12px 0 5px;color:var(--ink);font-size:12px}.kc-empty span{max-width:430px;font-size:9px;line-height:1.6}.kc-alert{position:relative;margin-bottom:12px;padding:11px 36px 11px 13px;border:1px solid #cce3d8;border-radius:8px;color:#226a4f;background:#eef8f3;font-size:9px;line-height:1.6}.kc-alert button{position:absolute;right:10px;border:0;background:transparent}.kc-alert.error{color:#923e37;border-color:#e8cac7;background:#fbeeed}.kc-alert.warning{color:#7d5a24;border-color:#e7d6b5;background:#fbf4e6}.kc-alert strong{margin-right:8px}.kc-review-queue{padding:14px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.kc-review-queue>button{padding:14px;border:1px solid var(--line);border-radius:9px;text-align:left;background:#fff}.kc-review-queue>button:hover{border-color:#8ab7a6;background:#f6faf8}.kc-review-queue>button>span{display:flex;align-items:center;justify-content:space-between}.kc-review-queue small{color:var(--muted);font-size:8px}.kc-review-queue strong{display:block;margin:14px 0 6px}.kc-review-queue p{color:var(--muted);font-size:8px}.kc-review-queue>button>b{display:block;margin-top:12px;color:var(--green);font-size:9px}.kc-review-stack{display:grid;gap:13px}.kc-review-summary{display:grid;grid-template-columns:minmax(0,1fr) 120px 120px;align-items:center;gap:12px;padding:19px 22px;border-radius:11px;color:#fff;background:linear-gradient(135deg,#153f34,#23604d)}.kc-review-summary h2{margin:7px 0 4px;font-size:20px}.kc-review-summary p{margin:0;color:#bfd2ca;font-size:9px}.kc-review-summary>div:not(:first-child){padding:10px;border-left:1px solid #ffffff20;text-align:center}.kc-review-summary>div:not(:first-child) b,.kc-review-summary>div:not(:first-child) span{display:block}.kc-review-summary>div:not(:first-child) b{font-size:22px}.kc-review-summary>div:not(:first-child) span{margin-top:4px;color:#afc6bd;font-size:8px}.kc-review-section>header>div{display:flex;align-items:center;gap:10px}.kc-review-section>header>div>span{display:grid;width:28px;height:28px;place-items:center;border-radius:8px;color:var(--green);background:#e9f3ef;font-size:8px;font-weight:900}.kc-review-items{padding:13px;display:grid;gap:10px}.kc-review-items article{padding:12px;border:1px solid var(--line);border-radius:8px;background:#fbfcfb}.kc-review-items article.ignored{opacity:.58;background:#f0f2f1}.kc-item-head{display:grid;grid-template-columns:minmax(160px,1fr) minmax(130px,auto) 145px;align-items:center;gap:12px;margin-bottom:10px}.kc-item-head>b,.kc-item-head div>b{font-size:10px}.kc-item-head div small{display:block;margin-top:4px;color:var(--muted);font-size:8px}.kc-item-head>span{color:var(--muted);font-size:8px}.kc-item-head select{width:100%;padding:7px;border:1px solid #ccd9d4;border-radius:6px;background:#fff;font-size:8px}.kc-review-items textarea,.kc-wide-field textarea,.kc-answer-card textarea{width:100%;padding:10px;border:1px solid #d4dfda;border-radius:7px;resize:vertical;font-size:9px;line-height:1.65}.kc-review-items textarea:disabled{background:#eef1f0}.kc-code{font-family:ui-monospace,Consolas,monospace!important}.kc-conflict{margin-bottom:8px;padding:8px;border-left:3px solid #cf674f;color:#8f4039;background:#faeceb;font-size:8px}.kc-publish{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px;padding:17px;border:1px solid #a9c9bc;border-radius:10px;background:#f2f8f5}.kc-publish>label{display:flex;align-items:flex-start;gap:9px}.kc-publish input{margin-top:3px;accent-color:var(--green)}.kc-publish strong,.kc-publish small{display:block}.kc-publish strong{font-size:10px}.kc-publish small{margin-top:4px;color:var(--muted);font-size:8px}.kc-publish .kc-alert{grid-column:1/-1;margin:0}.kc-answer-grid{display:grid;grid-template-columns:minmax(0,.9fr) minmax(0,1.1fr);gap:13px}.kc-answer-card{padding:23px}.kc-answer-card h2{margin:8px 0;font-size:20px}.kc-answer-card>p{color:var(--muted);font-size:10px;line-height:1.7}.kc-answer-card form{display:grid;gap:10px;margin-top:20px}.kc-answer-card label{font-size:9px;font-weight:800}.kc-answer-card label textarea{display:block;margin-top:7px}.kc-answer-card .kc-empty{min-height:330px}.kc-answer-state{margin:13px 0;padding:9px;border-radius:7px;font-size:9px;font-weight:800}.kc-answer-state.answered{color:#216b4d;background:#edf7f2}.kc-answer-state.refused{color:#8a601f;background:#fbf5e8}.kc-answer-card blockquote{margin:0;padding:16px;border-left:3px solid var(--green);background:#f5f8f7;font-size:11px;line-height:1.8}.kc-answer-card h3{margin:22px 0 8px;font-size:11px}.kc-answer-card ol{margin:0;padding:0;list-style:none}.kc-answer-card li{padding:9px 0;border-top:1px solid var(--line)}.kc-answer-card li strong,.kc-answer-card li span{display:block;font-size:8px}.kc-answer-card li span{margin-top:4px;color:var(--muted)}.kc-muted{color:var(--muted);font-size:9px}.kc-modal-layer{position:fixed;inset:0;z-index:100;display:grid;place-items:center;padding:18px}.kc-scrim{position:absolute;inset:0;border:0;background:#0b1713aa;backdrop-filter:blur(3px)}.kc-modal{position:relative;z-index:1;width:min(690px,96vw);max-height:94vh;overflow-y:auto;border-radius:13px;background:#fff;box-shadow:0 30px 90px #07140f55}.kc-modal>header{display:flex;align-items:flex-start;justify-content:space-between;padding:20px 22px;border-bottom:1px solid var(--line)}.kc-modal h2{margin:6px 0 4px;font-size:19px}.kc-modal header p{margin:0;color:var(--muted);font-size:9px}.kc-modal header button{width:31px;height:31px;border:1px solid var(--line);border-radius:7px;background:#fff;font-size:18px}.kc-drop{display:grid;min-height:135px;place-items:center;align-content:center;gap:6px;margin:17px 22px;border:1px dashed #a4b7af;border-radius:10px;background:var(--soft);text-align:center;cursor:pointer}.kc-drop:hover{border-color:var(--green)}.kc-drop input{position:absolute;width:1px;height:1px;opacity:0}.kc-drop b{color:var(--green);font-size:9px}.kc-drop strong{max-width:80%;overflow-wrap:anywhere;font-size:10px}.kc-drop small{color:var(--muted);font-size:8px}.kc-form-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;padding:0 22px}.kc-form-grid label>span,.kc-wide-field>span{display:block;margin-bottom:6px;color:#50645c;font-size:8px;font-weight:800}.kc-form-grid input,.kc-form-grid select{width:100%;min-height:38px;padding:8px 10px;border:1px solid #cedad5;border-radius:7px;background:#fff;font-size:9px}.kc-wide-field{display:block;margin:13px 22px}.kc-cloud-choice,.kc-confirm{display:flex;align-items:flex-start;gap:9px;margin:13px 22px;padding:12px;border-radius:8px;background:#eef6f3}.kc-confirm{background:#fff2e9}.kc-cloud-choice input,.kc-confirm input{margin-top:3px;accent-color:var(--green)}.kc-cloud-choice strong,.kc-cloud-choice small{display:block}.kc-cloud-choice strong,.kc-confirm{font-size:9px}.kc-cloud-choice small{margin-top:4px;color:var(--muted);font-size:8px;line-height:1.5}.kc-modal .kc-alert{margin:10px 22px}.kc-modal>footer{display:flex;justify-content:flex-end;gap:8px;padding:14px 22px;border-top:1px solid var(--line)}.kc-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
.kc-sidebar nav>a{display:flex;align-items:center;gap:10px;padding:10px;border:1px solid transparent;border-radius:9px;color:#d9e7e2;text-align:left;text-decoration:none;background:transparent}.kc-sidebar nav>a:hover{border-color:#ffffff17;background:#ffffff11}
@media(max-width:1050px){.kc-sidebar{width:205px}.kc-shell>main{margin-left:205px}.kc-boundary,.kc-answer-grid{grid-template-columns:1fr}.kc-review-queue{grid-template-columns:1fr 1fr}}
@media(max-width:760px){.kc-sidebar{position:static;width:auto;padding:13px}.kc-brand{margin:0 0 12px}.kc-sidebar nav{grid-template-columns:repeat(3,1fr)}.kc-sidebar nav button{justify-content:center}.kc-sidebar nav small,.kc-safety{display:none}.kc-shell>main{margin-left:0}.kc-header{display:block;padding:18px}.kc-header-actions{margin-top:14px}.kc-header-actions button{flex:1}.kc-content{padding:14px 11px 35px}.kc-boundary,.kc-metrics{grid-template-columns:1fr 1fr}.kc-review-summary{grid-template-columns:1fr 90px 90px}.kc-item-head{grid-template-columns:1fr}.kc-review-queue{grid-template-columns:1fr}.kc-publish{grid-template-columns:1fr}.kc-publish button{width:100%}.kc-form-grid{grid-template-columns:1fr}}
@media(max-width:480px){.kc-sidebar nav button{padding:8px 3px}.kc-sidebar nav i{display:none}.kc-header-actions{display:grid}.kc-boundary,.kc-metrics{grid-template-columns:1fr}.kc-review-summary{grid-template-columns:1fr 1fr}.kc-review-summary>div:first-child{grid-column:1/-1}.kc-review-summary>div:not(:first-child){border-left:0;border-top:1px solid #ffffff20}.kc-modal-layer{padding:8px}.kc-modal{width:100%}}
@media(prefers-reduced-motion:reduce){*{animation-duration:.001ms!important;transition-duration:.001ms!important}}
`;

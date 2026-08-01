"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { drawingFactLabel, readableDrawingValue } from "../drawing-readable";
import type {
  CandidateRequirement,
  DrawingReviewAcceptedCandidate,
  DrawingReviewDecisionInput,
  InquirySummary,
  OwnerQuoteIssue,
  OwnerQuoteWorkspace,
  OwnerTask,
  PartSummary,
  PartSummarySection,
  StoredDrawingAnalysis,
  StoredDrawingReviewCandidate,
  StoredDrawingReviewEvidence,
  StoredDrawingReviewItem,
  TrialMessage,
  TrialInquiry,
} from "./trial-contracts";

type DrawingReviewDecisionDraft = Omit<
  DrawingReviewDecisionInput,
  "commandId" | "messageId" | "reviewItemId" | "expectedAnalysisRevisionId"
>;

export type QuoteReviewSubmission = {
  analysis: StoredDrawingAnalysis;
  item: StoredDrawingReviewItem;
  decision: DrawingReviewDecisionDraft;
};

type LoadDrawingEvidence = (
  messageId: string,
  analysisRevisionId: string,
  evidenceReference: string,
  mode: "crop" | "page",
) => Promise<Blob>;

type TodoKind = "blocker" | "customer" | "internal" | "action";
type TodoItem = { issue: OwnerQuoteIssue; kind: TodoKind; blocksQuote: boolean };
type InquiryChoice = Pick<InquirySummary, "conversationId" | "inquiryId" | "customerLabel">;

const TECHNICAL_COPY = /unresolved_annotation|dimension text cluster|possible control-frame text cluster|drawing_requires_3d_model|drawing_unit_not_declared/i;
const REVIEW_REASON_LABELS: Record<string, string> = {
  coordination_budget_conservative_scope: "候选较多，需要核对所属特征",
  canonical_values_equal: "规范化后的候选值一致",
  canonical_value_scope_not_proven: "候选值一致，但所属特征尚未确认",
  field_allows_multiple_values: "这些要求可以同时存在",
  approved_process_compatibility: "这些表面处理可以组合使用",
  same_field_scope_not_proven: "尚无法确定这些值是否属于同一特征",
  subjects_clearly_differ: "这些值来自不同特征",
  document_single_value_differs: "图纸中应唯一的信息出现不同值",
  same_subject_values_are_incompatible: "同一特征出现不能同时成立的值",
  local_manufacturing_annotation_unreadable: "该处制造标注无法可靠识别",
};

const REVIEW_CODE_LABELS: Record<string, string> = {
  drawing_annotation_requires_visual_review: "图纸标注需要人工复核",
  possible_geometric_tolerance_graphics_require_visual_review: "形位公差图形需要复核",
  drawing_requires_3d_model: "需要 3D 模型才能完整评估",
  drawing_unit_not_declared: "图纸未声明单位",
  drawing_technical_status_uncertain: "图纸技术状态不确定",
  drawing_fact_conflict: "图纸信息存在冲突",
  drawing_fact_low_confidence: "关键图纸信息置信度较低",
  drawing_fact_requires_review: "图纸识别结果需要确认",
  critical_visual_recheck_inconclusive: "关键字段复查无结论",
  ocr_text_requires_owner_confirmation: "OCR 文字需要确认",
  no_machining_facts_detected: "未从图纸识别到加工信息",
  drawing_instruction_text_detected: "图纸含可疑指令文字（已拦截）",
  drawing_analysis_failed: "图纸解析失败",
  direct_visual_annotation_requires_owner_review: "局部标注未识别，需要人工复核",
  drawing_analysis_pending: "图纸正在解析",
};

const FACT_GROUPS = [
  { label: "基础", keys: ["material", "overall_size", "weight", "blank"] },
  { label: "工艺分析", keys: ["process", "features"] },
  { label: "螺纹", keys: ["threads"] },
  { label: "精度", keys: ["tolerances"] },
  { label: "表面与外观", keys: ["surface_requirements"] },
  { label: "特殊要求", keys: ["special_requirements"] },
] as const;

const PART_VALUE_KIND: Record<string, string> = {
  material: "material",
  threads: "thread",
  tolerances: "dimensional_tolerance",
  special_requirements: "technical_note",
};

function uniqueLines(lines: string[]) {
  const seen = new Set<string>();
  return lines.filter((line) => {
    const key = line.normalize("NFKC").trim().toLocaleLowerCase("zh-CN").replace(/[\s，,；;。.]+/g, "");
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function safeIssue(issue: OwnerQuoteIssue): OwnerQuoteIssue {
  if (!TECHNICAL_COPY.test(`${issue.title} ${issue.detail}`)) return issue;
  return { ...issue, title: "图纸关键信息需要集中复核", detail: "原图证据和识别明细已保留在集中复核工作台。" };
}

export function quoteTodos(workspace: OwnerQuoteWorkspace): TodoItem[] {
  const items = new Map<string, TodoItem>();
  const add = (issues: OwnerQuoteIssue[], kind: TodoKind, blocksQuote = false) => {
    for (const issue of issues) {
      const existing = items.get(issue.issueKey);
      if (existing === undefined) {
        items.set(issue.issueKey, {
          issue: safeIssue(issue),
          kind,
          blocksQuote,
        });
        continue;
      }
      items.set(issue.issueKey, {
        ...existing,
        kind: kind === "customer" ? "customer" : existing.kind,
        blocksQuote: existing.blocksQuote || blocksQuote,
      });
    }
  };
  add(workspace.quoteBlockers, "blocker", true);
  add(workspace.customerQuestions, "customer");
  add(workspace.internalReviews, "internal");
  add(workspace.nextActions, "action");
  return [...items.values()].sort((left, right) => right.issue.priority - left.issue.priority);
}

export function internalWorkKeys(todo: TodoItem): string[] {
  return (todo.issue.sourceKeys ?? []).filter((key) => (
    key.startsWith("internal-engineering:")
  ));
}

function partSummaryFor(inquiry: TrialInquiry, workspace: OwnerQuoteWorkspace): PartSummary | null {
  return workspace.partSummary ?? inquiry.drawingAnalyses.find((analysis) => analysis.partSummary)?.partSummary ?? null;
}

function sectionLines(section: PartSummarySection) {
  return uniqueLines(section.lines);
}

const IMPACT_RANK: Record<string, number> = {
  critical: 4,
  blocker: 4,
  high: 3,
  medium: 2,
  warning: 2,
  low: 1,
};

function firstSummaryLine(summary: PartSummary | null, key: string) {
  const section = summary?.sections.find((item) => item.key === key);
  return section ? sectionLines(section)[0] ?? null : null;
}

function QuoteManufacturingBrief({
  workspace,
  summary,
}: {
  workspace: OwnerQuoteWorkspace;
  summary: PartSummary | null;
}) {
  const drivers = [...workspace.costDrivers]
    .sort((left, right) => (
      (IMPACT_RANK[right.impact.toLowerCase()] ?? 0)
      - (IMPACT_RANK[left.impact.toLowerCase()] ?? 0)
    ))
    .slice(0, 5);
  const risks = [...workspace.risks]
    .sort((left, right) => (
      (IMPACT_RANK[right.severity.toLowerCase()] ?? 0)
      - (IMPACT_RANK[left.severity.toLowerCase()] ?? 0)
    ))
    .slice(0, 3);
  const conclusions = uniqueLines(workspace.coreConclusions).slice(0, 3);
  const material = firstSummaryLine(summary, "material") ?? "材料待确认";
  const envelope = firstSummaryLine(summary, "overall_size") ?? "成品包络待确认";
  const weight = firstSummaryLine(summary, "weight");
  const impactLabel = (impact: string) => (
    impact.toLowerCase() === "high" || impact.toLowerCase() === "critical"
      ? "高影响"
      : impact.toLowerCase() === "medium" || impact.toLowerCase() === "warning"
        ? "中影响"
        : "低影响"
  );

  return <section className="qa-card qa-manufacturing">
    <div className="qa-sec-title">制造核价摘要 <span className="qa-note">已将图纸尺寸归并为报价依据；原始识别明细默认折叠</span></div>
    <div className="qa-route"><span>建议工艺路线</span><b>{workspace.processSummary || "等待制造分析"}</b></div>
    <div className="qa-manufacturing-grid">
      <div className="qa-analysis-panel">
        <h3>核价基准</h3>
        <dl>
          <div><dt>材料 / 毛坯</dt><dd>{material}</dd></div>
          <div><dt>成品包络</dt><dd>{envelope}</dd></div>
          {weight && <div><dt>参考重量</dt><dd>{weight}</dd></div>}
          <div><dt>数量 / 交期</dt><dd>{workspace.quantity ?? "待确认"} 件 · {workspace.requestedDelivery ?? "交期待确认"}</dd></div>
        </dl>
      </div>
      <div className="qa-analysis-panel">
        <h3>主要成本驱动</h3>
        {drivers.length === 0
          ? <p className="qa-empty-analysis">等待材料、工艺和质量数据</p>
          : <ul>{drivers.map((driver) => <li key={driver.issueKey}>
            <span className={`qa-impact-tag qa-impact-${driver.impact.toLowerCase()}`}>{impactLabel(driver.impact)}</span>
            <b>{driver.label}</b>
            <small>{driver.reason}</small>
          </li>)}</ul>}
      </div>
      <div className="qa-analysis-panel">
        <h3>制造风险</h3>
        {risks.length === 0
          ? <p className="qa-empty-analysis">当前没有单独升级的制造风险</p>
          : <ul>{risks.map((risk) => <li key={risk.issueKey}>
            <span className={`qa-impact-tag qa-impact-${risk.severity.toLowerCase()}`}>{impactLabel(risk.severity)}</span>
            <b>{risk.title}</b>
            <small>{risk.handling}</small>
          </li>)}</ul>}
      </div>
    </div>
    <div className="qa-analysis-foot">
      <div><span>交期影响</span><b>{workspace.deliveryImpact}</b></div>
      {conclusions.length > 0 && <div><span>核价判断</span><b>{conclusions.join("；")}</b></div>}
    </div>
  </section>;
}

function formatMoney(value: number | null, currency: string) {
  if (value === null) return "待核价";
  return new Intl.NumberFormat("zh-CN", { style: "currency", currency, maximumFractionDigits: 2 }).format(value);
}

const CONVERSATION_ROLE: Record<TrialMessage["sender"], string> = {
  customer: "客户",
  agent: "AI 客服",
  owner: "老板",
  system: "系统",
};

type OwnerReplyDraftMode = "recommended" | "manual";

type OwnerReplyDraft = {
  conversationId: string;
  analysisId: string;
  caseFingerprint: string;
  recommendedReply: string;
  body: string;
  mode: OwnerReplyDraftMode;
  selectedQuestionKeys: string[];
  dirty: boolean;
  sent: boolean;
};

function freshOwnerReplyDraft(
  inquiry: TrialInquiry,
  workspace: OwnerQuoteWorkspace,
): OwnerReplyDraft {
  return {
    conversationId: inquiry.conversationId,
    analysisId: workspace.analysisId,
    caseFingerprint: workspace.caseFingerprint,
    recommendedReply: workspace.recommendedReply,
    body: workspace.recommendedReply,
    mode: "recommended",
    selectedQuestionKeys: workspace.recommendedReplyQuestionKeys ?? [],
    dirty: false,
    sent: false,
  };
}

function ownerReplyDraftFor(
  draft: OwnerReplyDraft,
  inquiry: TrialInquiry,
  workspace: OwnerQuoteWorkspace,
) {
  const switchedConversation = draft.conversationId !== inquiry.conversationId;
  const analysisChanged = (
    draft.analysisId !== workspace.analysisId
    || draft.caseFingerprint !== workspace.caseFingerprint
    || draft.recommendedReply !== workspace.recommendedReply
  );
  if (switchedConversation || (analysisChanged && !draft.dirty)) {
    return freshOwnerReplyDraft(inquiry, workspace);
  }
  if (!analysisChanged) return draft;
  return {
    ...draft,
    analysisId: workspace.analysisId,
    caseFingerprint: workspace.caseFingerprint,
    recommendedReply: workspace.recommendedReply,
    mode: "manual" as const,
    selectedQuestionKeys: [],
    sent: false,
  };
}

function conversationTime(value: string) {
  const instant = new Date(value);
  if (Number.isNaN(instant.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(instant);
}

function recommendedQuestionLabels(
  customerQuestions: OwnerQuoteIssue[],
  recommendedQuestionKeys: string[],
) {
  const recommendedKeys = recommendedQuestionKeys ?? [];
  const labels = new Map<string, string>();
  for (const issue of customerQuestions) {
    const sourceKeys = issue.sourceKeys ?? [issue.sourceKey];
    const details = issue.detail.split("；").map((detail) => detail.trim());
    if (sourceKeys.length === details.length) {
      sourceKeys.forEach((key, index) => labels.set(key, details[index]));
    } else if (sourceKeys.length === 1) {
      labels.set(sourceKeys[0], issue.detail);
    }
  }
  return recommendedKeys.map((key, index) => ({
    key,
    label: labels.get(key) ?? `待确认项 ${index + 1}`,
  }));
}

function InquirySwitcher({ inquiries, inquiry, selectedConversationId, busy, selectInquiry }: {
  inquiries: InquiryChoice[];
  inquiry: TrialInquiry | null;
  selectedConversationId: string | null;
  busy: boolean;
  selectInquiry: (conversationId: string) => void;
}) {
  const choices: InquiryChoice[] = inquiries.length > 0 ? inquiries : inquiry ? [{
    conversationId: inquiry.conversationId,
    inquiryId: inquiry.id,
    customerLabel: inquiry.customerLabel,
  }] : [];
  if (choices.length === 0) return null;
  return <label className="qa-inquiry-switch"><span>切换询单</span><select aria-label="切换询单" value={selectedConversationId ?? inquiry?.conversationId ?? choices[0].conversationId} disabled={busy} onChange={(event) => selectInquiry(event.currentTarget.value)}>
    {choices.map((choice) => <option value={choice.conversationId} key={choice.conversationId}>{choice.customerLabel} · {choice.inquiryId ?? "单号待生成"}</option>)}
  </select></label>;
}

function QuoteFacts({ summary, openReview }: { summary: PartSummary; openReview: () => void }) {
  const sections = new Map(summary.sections.map((section) => [section.key, section]));
  const factCount = FACT_GROUPS.reduce((total, group) => (
    total + group.keys.reduce((groupTotal, key) => {
      const section = sections.get(key);
      return groupTotal + (section ? sectionLines(section).length : 0);
    }, 0)
  ), 0);
  return <details className="qa-card qa-facts qa-facts-collapsed">
    <summary>图纸识别明细（{factCount} 项）<span>报价依据已在制造核价摘要中归并 · 展开核对原始尺寸</span></summary>
    <div className="qa-facts-body">
      <div className="qa-sec-title">零件事实卡 <span className="qa-note">✓ 已确认 · ⚠ 待确认（点击进入集中复核）</span></div>
      {FACT_GROUPS.map((group) => {
        const groupSections = group.keys.map((key) => sections.get(key)).filter((section): section is PartSummarySection => Boolean(section));
        const values = groupSections.flatMap((section) => sectionLines(section).map((line) => ({ section, line })));
        if (values.length === 0) return null;
        return <div className="qa-fact-group" key={group.label}>
          <div className="qa-g-name">{group.label}</div>
          <div className="qa-fact-rows">{values.map(({ section, line }, index) => {
            const kind = PART_VALUE_KIND[section.key];
            const value = kind ? readableDrawingValue(kind, line) : line;
            const pending = section.suggested;
            return <button type="button" className={`qa-fact${pending ? " qa-pending qa-clickable" : ""}`} onClick={pending ? openReview : undefined} key={`${section.key}:${index}`}>
              <i className={pending ? "qa-warn" : "qa-ok"}>{pending ? "⚠" : "✓"}</i>
              {section.title} {value}
            </button>;
          })}</div>
        </div>;
      })}
    </div>
  </details>;
}

export function QuoteAssistantWorkspace({
  inquiry,
  workspace,
  busy,
  error,
  notice,
  ownerName,
  inquiries,
  selectedConversationId,
  selectInquiry,
  openReview,
  openQuote,
  logout,
  flowBar,
  sendReply,
  resolveInternalWork,
}: {
  inquiry: TrialInquiry;
  workspace: OwnerQuoteWorkspace;
  busy: boolean;
  error: string;
  notice: string;
  ownerName: string;
  inquiries: InquirySummary[];
  selectedConversationId: string | null;
  selectInquiry: (conversationId: string) => void;
  openReview: () => void;
  openQuote: () => void;
  logout: () => void;
  flowBar?: ReactNode;
  sendReply: (body: string, manufacturingQuestionKeys: string[]) => Promise<boolean>;
  resolveInternalWork: (workItemKeys: string[], note: string) => Promise<boolean>;
}) {
  const summary = partSummaryFor(inquiry, workspace);
  const material = summary?.sections.find((section) => section.key === "material")?.lines[0] ?? "待确认";
  const todos = quoteTodos(workspace);
  const [storedReplyDraft, setStoredReplyDraft] = useState<OwnerReplyDraft>(() => (
    freshOwnerReplyDraft(inquiry, workspace)
  ));
  const replyDraft = ownerReplyDraftFor(storedReplyDraft, inquiry, workspace);
  const reply = replyDraft.body;
  const replyMode = replyDraft.mode;
  const selectedQuestionKeys = replyDraft.selectedQuestionKeys;
  const todoRef = useRef<HTMLElement | null>(null);
  const conversationRef = useRef<HTMLDetailsElement | null>(null);
  const conversationScrollRef = useRef<HTMLDivElement | null>(null);
  const autoQuoteReady = workspace.canGenerateQuote && workspace.freshness === "fresh";
  const canOpenManualQuote = workspace.freshness === "fresh" && !busy;
  const quantityComplete = workspace.quantity !== null && workspace.requestedDelivery !== null;
  const openActionCount = todos.length + (quantityComplete ? 0 : 1);
  const blockedDetail = openActionCount > 0
    ? `还差 ${openActionCount} 个动作`
    : workspace.costDataCompleteness !== "complete"
      ? "真实材料、机时和外协费率尚未齐全"
      : "等待报价条件检查";
  const quoteStatus = workspace.freshness === "recomputing"
    ? { value: "正在重新核算", detail: workspace.freshnessReason ?? "等待最新数据合流" }
    : workspace.freshness === "stale"
      ? { value: "报价信息需更新", detail: workspace.freshnessReason ?? "等待重新分析" }
      : autoQuoteReady
        ? { value: "自动报价条件已齐", detail: "真实成本和报价条件已经齐全" }
        : { value: "自动报价暂不可用", detail: blockedDetail };
  const total = workspace.suggestedTotalPrice;
  const expectedMargin = workspace.expectedMarginRate === null ? "—" : `${Math.round(workspace.expectedMarginRate * 1000) / 10}%`;
  const marginDetail = workspace.targetMarginRate === null ? "有可靠成本后计算" : `目标毛利 ${Math.round(workspace.targetMarginRate * 1000) / 10}%`;
  const canSend = workspace.freshness === "fresh" && reply.trim().length > 0 && !busy;
  const recommendedQuestions = useMemo(
    () => recommendedQuestionLabels(
      workspace.customerQuestions,
      workspace.recommendedReplyQuestionKeys,
    ),
    [workspace.customerQuestions, workspace.recommendedReplyQuestionKeys],
  );
  const goToTodo = () => todoRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  const goToReply = () => {
    if (conversationRef.current) conversationRef.current.open = true;
    conversationRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  };
  const showLatestMessage = () => {
    if (!conversationRef.current?.open) return;
    globalThis.requestAnimationFrame?.(() => {
      const timeline = conversationScrollRef.current;
      if (timeline) timeline.scrollTop = timeline.scrollHeight;
    });
  };
  const confirmAndSend = () => {
    if (!canSend || !globalThis.confirm("确认发送给客户？发送后将记录操作人与时间。")) return;
    const body = reply.trim();
    void sendReply(
      body,
      replyMode === "recommended" ? selectedQuestionKeys : [],
    ).then((ok) => {
      setStoredReplyDraft((current) => {
        const active = ownerReplyDraftFor(current, inquiry, workspace);
        return ok ? {
          ...active,
          body: "",
          mode: "manual",
          selectedQuestionKeys: [],
          dirty: true,
          sent: true,
        } : { ...active, sent: false };
      });
    });
  };
  const copyReply = () => {
    void globalThis.navigator?.clipboard?.writeText(reply);
  };
  const todoAction = (todo: TodoItem) => {
    if (todo.kind === "customer") {
      goToReply();
      return;
    }
    const workItemKeys = internalWorkKeys(todo);
    if (todo.kind !== "internal" || workItemKeys.length === 0) {
      openReview();
      return;
    }
    if (!globalThis.confirm("确认内部工程已经完成复核？此操作会记录处理人和时间。")) {
      return;
    }
    void resolveInternalWork(
      workItemKeys,
      `老板确认：${todo.issue.detail}`,
    );
  };
  const resolveFoldedInternalWork = (todo: TodoItem) => {
    const workItemKeys = internalWorkKeys(todo);
    if (
      workItemKeys.length === 0
      || !globalThis.confirm(
        "确认内部工程已经完成复核？图纸识别复核仍需单独完成。",
      )
    ) {
      return;
    }
    void resolveInternalWork(
      workItemKeys,
      `老板确认：${todo.issue.detail}`,
    );
  };
  return <div className="quote-assistant-page">
    <style>{QUOTE_ASSISTANT_CSS}</style>
    <div className="qa-wrap">
      <div className="qa-brand"><div className="qa-name">报价助手 · 老板工作台</div><div className="qa-brand-actions"><InquirySwitcher inquiries={inquiries} inquiry={inquiry} selectedConversationId={selectedConversationId} busy={busy} selectInquiry={selectInquiry} /><button type="button" className="qa-badge-demo" onClick={logout}>{ownerName} · 退出</button></div></div>
      {flowBar}
      {error && <div className="qa-alert error" role="alert">{error}</div>}
      {notice && <div className="qa-alert" role="status">✓ {notice}</div>}

      <section className="qa-card qa-rfq-head">
        <div className="qa-rfq-title"><span className="qa-pn">{summary?.drawingNumber ?? "图号待确认"}</span><span>{summary?.partName ?? inquiry.customerLabel}</span></div>
        <div className="qa-rfq-meta">
          <span className="qa-chip">材料 <b>{material}</b></span>
          <span className={`qa-chip${workspace.quantity === null ? " qa-need" : ""}`}>数量 <input aria-label="数量" type="number" readOnly value={workspace.quantity ?? ""} placeholder="待填写" /></span>
          <span className={`qa-chip${workspace.requestedDelivery === null ? " qa-need" : ""}`}>交期 <input aria-label="交期" type="text" readOnly value={workspace.requestedDelivery ?? ""} placeholder="待填写" /></span>
          <span className="qa-chip">来源 <b>客户聊天 · {inquiry.drawingAnalyses.length} 张图纸</b></span>
        </div>
      </section>

      <section className={`qa-card qa-quote-bar qa-veil${workspace.freshness === "recomputing" ? " qa-recomputing" : ""}`}>
        <div className="qa-veil-msg">输入已变化，重新核算中…</div>
        <div className="qa-quote-grid">
          <div className={`qa-qcell${workspace.suggestedUnitPrice === null ? " qa-pending" : ""}`}><div className="qa-lab">建议单价</div><div className="qa-val">{formatMoney(workspace.suggestedUnitPrice, workspace.currency)}</div><div className="qa-sub">{workspace.costDataCompleteness === "complete" ? "成本数据完整" : "真实费率尚未齐全"}</div></div>
          <div className="qa-qcell"><div className="qa-lab">总价</div><div className="qa-val">{total === null ? "—" : formatMoney(total, workspace.currency)}</div><div className="qa-sub">{workspace.quantity === null ? "确认数量后计算" : `${workspace.quantity} 件 · ${workspace.requestedDelivery ?? "交期待确认"}`}</div></div>
          <div className="qa-qcell"><div className="qa-lab">预计毛利</div><div className="qa-val">{expectedMargin}</div><div className="qa-sub">{marginDetail}</div></div>
          <div className={`qa-qcell ${autoQuoteReady ? "qa-state-ok" : "qa-state-no"}`}><div className="qa-lab">自动报价状态</div><div className="qa-val">{quoteStatus.value}</div><div className="qa-sub">{quoteStatus.detail}</div></div>
        </div>
        <div className="qa-quote-actions"><button className="qa-btn qa-primary" type="button" disabled={!canOpenManualQuote} onClick={openQuote}>填写价格并发送</button><button className="qa-btn" type="button" onClick={goToTodo}>查看待办 ↓</button><span className="qa-hint">{canOpenManualQuote ? "老板录入价格后，询单 Agent 自动发给客户" : "等待最新询盘数据同步后即可手工报价"}</span></div>
      </section>

      <QuoteManufacturingBrief workspace={workspace} summary={summary} />

      <section className="qa-card qa-todo" ref={todoRef}>
        <div className="qa-sec-title">待办清单 <span className={`qa-count${todos.length === 0 && quantityComplete ? " qa-done" : ""}`}>{todos.length + (quantityComplete ? 0 : 1)}</span><span className="qa-note">按对报价的影响排序，处理完一条少一条 · <button type="button" className="qa-link" onClick={openReview}>集中复核工作台 →</button></span></div>
        <div className={`qa-todo-item${quantityComplete ? " qa-done" : ""}`}>
          <div className="qa-idx">{quantityComplete ? "✓" : "1"}</div><div className="qa-body"><div className="qa-txt">确认数量与目标交期<span className="qa-tag-price">报价乘数</span></div><div className="qa-impact">{workspace.quantity === null ? "数量待确认" : `${workspace.quantity} 件`} · {workspace.requestedDelivery ?? "目标交期待确认"}</div><span className="qa-done-mark">✓ 已填写</span></div>{!quantityComplete && <div className="qa-ops"><button className="qa-btn qa-small qa-warn" type="button" onClick={goToReply}>使用推荐回复</button></div>}
        </div>
        {todos.map((todo, index) => {
          const waitingForCustomer = (
            todo.kind === "customer"
            && todo.issue.status === "waiting_customer"
          );
          return <div className="qa-todo-item" key={todo.issue.issueKey}>
          <div className="qa-idx">{index + (quantityComplete ? 1 : 2)}</div><div className="qa-body"><div className="qa-txt">{todo.issue.title}<span className="qa-tag-price">{todo.blocksQuote ? "阻塞核价" : todo.kind === "customer" ? "客户补充" : todo.kind === "internal" ? "影响报价" : "待处理"}</span></div><div className="qa-impact">{todo.issue.detail}</div></div><div className="qa-ops"><button className={`qa-btn qa-small${todo.kind === "customer" ? " qa-warn" : ""}`} type="button" disabled={waitingForCustomer} onClick={() => todoAction(todo)}>{waitingForCustomer ? "已询问 · 等待客户" : todo.kind === "customer" ? "问客户 · 已备好话术" : todo.kind === "internal" && internalWorkKeys(todo).length > 0 ? "确认已复核" : internalWorkKeys(todo).length > 0 ? "复核图纸" : "去处理"}</button>{todo.kind === "blocker" && internalWorkKeys(todo).length > 0 && <button className="qa-btn qa-small" type="button" onClick={() => resolveFoldedInternalWork(todo)}>确认工程已复核</button>}</div>
        </div>;
        })}
      </section>

      {summary && <QuoteFacts summary={summary} openReview={openReview} />}

      <details className="qa-card qa-conversation" ref={conversationRef} onToggle={showLatestMessage}>
        <summary>
          <span className="qa-conversation-summary"><i />客户会话 <small>{inquiry.messages.length} 条消息 · 完整交流记录与人工介入</small></span>
          <span className="qa-conversation-action">展开会话</span>
        </summary>
        <div className="qa-conversation-body">
          <div className="qa-conversation-head"><div><b>完整交流记录</b><small>客户、AI 客服与老板的消息按时间保留</small></div><span>仅老板可见</span></div>
          <div className="qa-mini-chat" aria-label="客户与 AI 的完整会话记录" ref={conversationScrollRef}>
            {inquiry.messages.length === 0
              ? <p className="qa-conversation-empty">还没有会话消息</p>
              : inquiry.messages.map((message) => <article className={`qa-mini-message qa-mini-${message.sender}`} key={message.id}>
                <header><b>{CONVERSATION_ROLE[message.sender]}</b><time dateTime={message.sentAt}>{conversationTime(message.sentAt)}</time></header>
                <p>{message.body}</p>
              </article>)}
          </div>
          <div className="qa-manual-compose">
            <label htmlFor="qa-owner-reply"><span>老板人工回复</span><small>{replyMode === "recommended" ? "推荐客户回复由 AI 填入，可直接修改" : "正在另写人工消息，不会误标为 AI 已追问"}；发送前会再次确认</small></label>
            <textarea id="qa-owner-reply" aria-label="老板人工回复" value={reply} placeholder="以老板身份回复客户…" onChange={(event) => { setStoredReplyDraft({ ...replyDraft, body: event.target.value, dirty: true, sent: false }); }} />
            {replyMode === "recommended" && recommendedQuestions.length > 0 && <fieldset className="qa-question-links"><legend>发送后同步为“已询问”</legend>{recommendedQuestions.map((question) => <label key={question.key}><input type="checkbox" checked={selectedQuestionKeys.includes(question.key)} onChange={(event) => { setStoredReplyDraft({ ...replyDraft, selectedQuestionKeys: event.target.checked ? [...selectedQuestionKeys, question.key] : selectedQuestionKeys.filter((key) => key !== question.key), dirty: true, sent: false }); }} /><span>{question.label}</span></label>)}</fieldset>}
            <div className="qa-ops"><span>发送后写入完整会话和操作日志 · 自由交涉请先点“另写一条”</span><button className="qa-btn" type="button" onClick={() => { setStoredReplyDraft({ ...replyDraft, body: "", mode: "manual", selectedQuestionKeys: [], dirty: true, sent: false }); }}>另写一条</button><button className="qa-btn" type="button" onClick={() => { setStoredReplyDraft(freshOwnerReplyDraft(inquiry, workspace)); }}>恢复 AI 建议</button><button className="qa-btn" type="button" disabled={!reply.trim()} onClick={copyReply}>复制</button><button className="qa-btn qa-primary" type="button" aria-label="人工发送" disabled={!canSend} onClick={confirmAndSend}>发送</button></div>
          </div>
        </div>
      </details>

      <details className="qa-trace"><summary>技术追溯（默认不加载 · OCR 原文 / 置信度 / 证据定位 / 模型日志）</summary><div className="qa-inner"><p>当前分析版本：{workspace.analysisId}</p>{Object.entries(workspace.technicalTrace.counts).map(([key, value]) => <div className="qa-conf" key={key}><span>{key}</span><span>{value}</span></div>)}</div></details>
    </div>
    <div className={`qa-toast${error || notice || busy || replyDraft.sent ? " qa-show" : ""}`}>{error || notice || (busy ? "正在等待服务端处理…" : replyDraft.sent ? "已发送并记录操作日志" : "")}</div>
  </div>;
}

export function QuoteAssistantEmpty({ inquiry, inquiries, selectedConversationId, busy, ownerName, selectInquiry, logout }: { inquiry: TrialInquiry | null; inquiries: InquirySummary[]; selectedConversationId: string | null; busy: boolean; ownerName: string; selectInquiry: (conversationId: string) => void; logout: () => void }) {
  return <div className="quote-assistant-page"><style>{QUOTE_ASSISTANT_CSS}</style><div className="qa-wrap"><div className="qa-brand"><div className="qa-name">报价助手 · 老板工作台</div><div className="qa-brand-actions"><InquirySwitcher inquiries={inquiries} inquiry={inquiry} selectedConversationId={selectedConversationId} busy={busy} selectInquiry={selectInquiry} /><button type="button" className="qa-badge-demo" onClick={logout}>{ownerName} · 退出</button></div></div><section className="qa-card qa-rfq-head"><div className="qa-rfq-title"><span>{inquiry ? "报价摘要正在生成" : "等待客户询单"}</span></div><div className="qa-rfq-meta"><span className="qa-chip">{inquiry?.customerLabel ?? "客户消息进入处理链路后显示"}</span></div></section></div></div>;
}

type ReviewEntry =
  | { key: string; kind: "drawing"; hot: boolean; analysis: StoredDrawingAnalysis; item: StoredDrawingReviewItem; members: { analysis: StoredDrawingAnalysis; item: StoredDrawingReviewItem }[] }
  | { key: string; kind: "candidate"; hot: boolean; candidate: CandidateRequirement };

type DrawingReviewEntry = Extract<ReviewEntry, { kind: "drawing" }>;

function candidateDisplay(candidate: StoredDrawingReviewCandidate, field: string | null) {
  return field ? readableDrawingValue(field, candidate.value) : candidate.value;
}

export function compactDrawingReviewCandidates(
  candidates: StoredDrawingReviewCandidate[],
  field: string | null,
) {
  const compacted = new Map<string, StoredDrawingReviewCandidate>();
  for (const candidate of candidates) {
    const display = candidateDisplay(candidate, field);
    const key = display
      .normalize("NFKC")
      .toLocaleLowerCase("zh-CN")
      .replace(/[\s，,；;。.、/()（）]+/gu, "");
    const existing = compacted.get(key);
    if (!existing) {
      compacted.set(key, candidate);
      continue;
    }
    const evidence = [...new Map(
      [...existing.evidence, ...candidate.evidence]
        .map((item) => [item.reference, item]),
    ).values()];
    const confidenceValues = [existing.confidence, candidate.confidence]
      .filter((value): value is number => value !== null);
    compacted.set(key, {
      ...existing,
      confidence: confidenceValues.length > 0 ? Math.max(...confidenceValues) : null,
      evidence,
    });
  }
  return [...compacted.values()];
}

export function drawingReviewEvidenceText(
  candidates: StoredDrawingReviewCandidate[],
  field: string | null,
) {
  return compactDrawingReviewCandidates(candidates, field).map((candidate) => {
    const pages = [...new Set(candidate.evidence.map((item) => item.page))];
    const source = pages.length > 0
      ? `（图纸第 ${pages.join("、")} 页）`
      : "";
    return `${candidateDisplay(candidate, field)}${source}`;
  }).join("\n");
}

function acceptsAll(item: StoredDrawingReviewItem) {
  return item.candidates.length > 1 && item.resolutionMode === "accept_candidates";
}

function hasConfidentDrawingRecommendation(item: StoredDrawingReviewItem) {
  if (acceptsAll(item)) return true;
  const bestConfidence = item.candidates.reduce<number | null>((current, candidate) => {
    if (candidate.confidence === null) return current;
    return current === null ? candidate.confidence : Math.max(current, candidate.confidence);
  }, null);
  return bestConfidence !== null && bestConfidence >= 0.9;
}

function acceptedCandidates(item: StoredDrawingReviewItem): DrawingReviewAcceptedCandidate[] {
  return item.candidates.map((candidate) => ({
    candidateId: candidate.id,
    subjectRef: candidate.subjectStatus === "confirmed" ? candidate.subjectRef : null,
    subjectLabel: candidate.subjectLabel,
  }));
}

export function drawingReviewDecision(item: StoredDrawingReviewItem): DrawingReviewDecisionDraft | null {
  if (item.affectedField === "unresolved_annotation") return null;
  if (acceptsAll(item)) return { action: "accept_candidates", acceptedCandidates: acceptedCandidates(item), note: "集中复核：采纳全部候选" };
  const best = item.candidates.reduce<StoredDrawingReviewCandidate | null>((current, candidate) => !current || (candidate.confidence ?? 0) > (current.confidence ?? 0) ? candidate : current, null);
  if (!best) return null;
  return { action: "choose", candidateId: best.id, note: "集中复核：采纳识别结果" };
}

export function drawingReviewDisplayCount(
  item: Pick<StoredDrawingReviewItem, "candidates" | "occurrenceCount">,
) {
  return item.candidates.length;
}

function reviewEntryText(entry: ReviewEntry) {
  if (entry.kind === "candidate") {
    const candidate = entry.candidate;
    const fromDrawing = candidate.sourceKind === "drawing"
      || candidate.evidence.some((item) => item.drawingReference !== null);
    return {
      title: candidate.value,
      category: drawingFactLabel(candidate.field),
      impact: candidate.conflictingValues.length > 0
        ? `另有写法：${candidate.conflictingValues.join(" / ")}`
        : fromDrawing
          ? "图纸提取结果需要确认"
          : "客户聊天提取结果需要确认",
      suggestion: `采用：${candidate.value}`,
      suggestionLabel: "AI 建议",
      confirmationLabel: "采纳",
      basis: fromDrawing
        ? "图纸证据"
        : candidate.confidence === null
          ? "置信度未知"
          : `置信度 ${Math.round(candidate.confidence * 100)}%`,
    };
  }
  const { item } = entry;
  const values = item.candidates.map((candidate) => candidateDisplay(candidate, item.affectedField));
  const title = values.length === 1
    ? values[0]
    : values.length === 0
      ? (REVIEW_CODE_LABELS[item.code] ?? "图纸要求")
      : `${item.affectedField ? drawingFactLabel(item.affectedField) : "图纸要求"} · ${drawingReviewDisplayCount(item)} 项`;
  const reasons = item.reasonCodes.map((reason) => REVIEW_REASON_LABELS[reason] ?? reason);
  const best = item.candidates.reduce<StoredDrawingReviewCandidate | null>((current, candidate) => !current || (candidate.confidence ?? 0) > (current.confidence ?? 0) ? candidate : current, null);
  const recommendationReady = hasConfidentDrawingRecommendation(item);
  const suggestion = acceptsAll(item)
    ? `全部保留：${values.join("；")}`
    : best
      ? recommendationReady
        ? `采用：${candidateDisplay(best, item.affectedField)}`
        : candidateDisplay(best, item.affectedField)
      : "无法给出候选值：确认是误报就忽略，确认识别不了就人工兜底后继续核价";
  const evidence = best?.evidence[0];
  return {
    title,
    category: item.affectedField ? drawingFactLabel(item.affectedField) : "图纸要求",
    impact: reasons.join("；") || REVIEW_CODE_LABELS[item.code] || "识别结果需要核对",
    suggestion,
    suggestionLabel: recommendationReady ? "AI 建议" : best ? "待核对候选" : "处理建议",
    confirmationLabel: recommendationReady ? "采纳" : "确认此值",
    basis: `${REVIEW_CODE_LABELS[item.code] ?? "图纸识别结果"}${best?.confidence === null || best?.confidence === undefined ? "" : ` · 置信度 ${Math.round(best.confidence * 100)}%`}${evidence ? ` · 第 ${evidence.page} 页` : ""}`,
  };
}

function EvidencePreview({ analysis, evidence, loadEvidence }: { analysis: StoredDrawingAnalysis; evidence: StoredDrawingReviewEvidence | null; loadEvidence: LoadDrawingEvidence }) {
  const [source, setSource] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!evidence || !analysis.analysisRevisionId) return;
    let active = true;
    let url: string | null = null;
    void loadEvidence(analysis.messageId, analysis.analysisRevisionId, evidence.reference, evidence.normalizedBoundingBox ? "crop" : "page").then((blob) => {
      url = URL.createObjectURL(blob);
      if (active) setSource(url); else URL.revokeObjectURL(url);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; if (url) URL.revokeObjectURL(url); };
  }, [analysis.analysisRevisionId, analysis.messageId, evidence, loadEvidence]);
  if (!evidence) return <div className="qa-drawing">该复核项没有可显示的原图定位。</div>;
  if (failed) return <div className="qa-drawing">原图证据暂时无法显示，请按页码与原文核对。</div>;
  if (!source) return <div className="qa-drawing">正在加载原图证据…</div>;
  // eslint-disable-next-line @next/next/no-img-element
  return <div className="qa-drawing"><img src={source} alt={`第 ${evidence.page} 页图纸证据`} /></div>;
}

function ReviewEvidenceModal({ entry, close, loadEvidence }: { entry: ReviewEntry; close: () => void; loadEvidence: LoadDrawingEvidence }) {
  const text = reviewEntryText(entry);
  if (entry.kind === "candidate") {
    return <div className="qa-modal-mask qa-show" onClick={(event) => { if (event.target === event.currentTarget) close(); }}><div className="qa-modal"><h3>{text.title}</h3><div className="qa-m-sub">客户聊天证据</div><pre>{entry.candidate.evidence.map((evidence) => `“${evidence.quote}”\n${evidence.receivedAt}`).join("\n\n") || "没有可显示的原话证据。"}</pre><div className="qa-m-ops"><button className="qa-btn" type="button" onClick={close}>关闭</button></div></div></div>;
  }
  const candidatesWithEvidence = entry.item.candidates.filter((candidate) => candidate.evidence.length > 0);
  const evidence = candidatesWithEvidence[0]?.evidence[0] ?? null;
  const evidenceText = drawingReviewEvidenceText(
    candidatesWithEvidence,
    entry.item.affectedField,
  );
  return <div className="qa-modal-mask qa-show" onClick={(event) => { if (event.target === event.currentTarget) close(); }}><div className="qa-modal"><h3>{text.title}</h3><div className="qa-m-sub">{evidence ? `第 ${evidence.page} 页 · ${text.basis}` : text.basis}</div><pre>{evidenceText || "没有可显示的原图文字。"}</pre><EvidencePreview analysis={entry.analysis} evidence={evidence} loadEvidence={loadEvidence} /><div className="qa-m-ops"><button className="qa-btn" type="button" onClick={close}>关闭</button></div></div></div>;
}

function reviewEditInitialValue(entry: DrawingReviewEntry) {
  if (entry.item.candidates.length === 0) return "";
  const suggestion = reviewEntryText(entry).suggestion;
  return suggestion.replace(/^(?:采用|全部保留)：/, "");
}

function ReviewEditModal({
  entry,
  value,
  busy,
  setValue,
  close,
  submit,
}: {
  entry: DrawingReviewEntry;
  value: string;
  busy: boolean;
  setValue: (value: string) => void;
  close: () => void;
  submit: () => void;
}) {
  const text = reviewEntryText(entry);
  return <div
    className="qa-modal-mask qa-show"
    role="presentation"
    onClick={(event) => {
      if (!busy && event.target === event.currentTarget) close();
    }}
  >
    <form
      className="qa-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="qa-review-edit-title"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <h3 id="qa-review-edit-title">修改识别结果</h3>
      <div className="qa-m-sub">{text.category} · 修改后将作为老板确认值，原识别记录仍会保留</div>
      <label className="qa-edit-label" htmlFor="qa-review-edit-value">正确值</label>
      <textarea
        id="qa-review-edit-value"
        className="qa-edit-input"
        value={value}
        disabled={busy}
        autoFocus
        onChange={(event) => setValue(event.currentTarget.value)}
        placeholder="请输入图纸上的正确值"
      />
      <div className="qa-m-ops">
        <button className="qa-btn" type="button" disabled={busy} onClick={close}>取消</button>
        <button className="qa-btn qa-primary" type="submit" disabled={busy || !value.trim()}>确认修改</button>
      </div>
    </form>
  </div>;
}

function ReviewRow({ entry, busy, showEvidence, adopt, modify, decideSpecial }: { entry: ReviewEntry; busy: boolean; showEvidence: () => void; adopt: () => void; modify: () => void; decideSpecial: (action: "ignore" | "unable_to_determine") => void }) {
  const text = reviewEntryText(entry);
  const systemItem = entry.kind === "drawing" && entry.item.candidates.length === 0;
  const canAdopt = entry.kind === "candidate" || drawingReviewDecision(entry.item) !== null;
  return <div className="qa-row">
    <div className="qa-c1">{text.title}<span className="qa-cat">{text.category}</span></div>
    <div className="qa-c2">{text.impact}</div>
    <div className="qa-c3">{text.suggestionLabel}：{text.suggestion}<span className="qa-ai">依据：{text.basis}</span></div>
    <div className="qa-c4"><span className="qa-ops"><button type="button" className="qa-evi" onClick={showEvidence}>证据</button>{systemItem ? (<><button className="qa-btn qa-small" type="button" disabled={busy} onClick={() => decideSpecial("ignore")}>忽略误报</button><button className={`qa-btn qa-small${entry.hot ? " qa-primary" : ""}`} type="button" disabled={busy} onClick={() => decideSpecial("unable_to_determine")}>人工兜底报价</button></>) : (<><button className={`qa-btn qa-small${entry.hot ? " qa-primary" : ""}`} type="button" disabled={busy || !canAdopt} onClick={adopt}>{text.confirmationLabel}</button><button className="qa-btn qa-small" type="button" disabled={busy} onClick={modify}>修改</button></>)}</span></div>
  </div>;
}

export function QuoteTasksPage({
  inquiry,
  tasks,
  busy,
  error,
  notice,
  ownerName,
  back,
  openRuns,
  logout,
  command,
  flowBar,
}: {
  inquiry: TrialInquiry | null;
  tasks: OwnerTask[];
  busy: boolean;
  error: string;
  notice: string;
  ownerName: string;
  back: () => void;
  openRuns: () => void;
  logout: () => void;
  command: (kind: "quote" | "review" | "accept", input: { taskId?: string; amount?: string; validDays?: number; note?: string }) => void;
  flowBar?: ReactNode;
}) {
  const [amount, setAmount] = useState("");
  const [validDays, setValidDays] = useState(7);
  const [note, setNote] = useState("");
  const open = tasks.filter((task) => task.state === "open" && task.kind !== "production_review");
  const canSubmit = Boolean(inquiry) && amount.trim().length > 0 && !busy;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    command("quote", { amount: amount.trim(), validDays, note: note.trim() });
  };
  return <div className="quote-assistant-page">
    <style>{QUOTE_ASSISTANT_CSS}</style>
    <div className="qa-wrap">
      <div className="qa-brand"><div className="qa-name"><button type="button" className="qa-back" onClick={back}>← 返回工作台</button>报价助手 · 报价与待办</div><div className="qa-brand-actions"><button type="button" className="qa-badge-demo" onClick={openRuns}>运行记录</button><button type="button" className="qa-badge-demo" onClick={logout}>{ownerName} · 退出</button></div></div>
      {flowBar}
      {error && <div className="qa-alert error" role="alert">{error}</div>}
      {notice && <div className="qa-alert" role="status">✓ {notice}</div>}
      <section className="qa-card qa-group">
        <div className="qa-g-title">手工报价 <span className="qa-note">价格由老板填写，AI 不会编造；保存后进入报价审批</span></div>
        <form className="qa-quote-form" onSubmit={submit}>
          <label>含税总价（CNY）<input inputMode="decimal" value={amount} onChange={(event) => setAmount(event.currentTarget.value)} placeholder="例如 12800.00" /></label>
          <label>报价有效期（天）<input type="number" min={1} value={validDays} onChange={(event) => setValidDays(Number(event.currentTarget.value) || 7)} /></label>
          <label>说明<textarea rows={3} value={note} onChange={(event) => setNote(event.currentTarget.value)} placeholder="给客户看的报价说明，可留空" /></label>
          <button className="qa-btn qa-primary" type="submit" disabled={!canSubmit}>保存报价草案</button>
        </form>
      </section>
      <section className="qa-card qa-group">
        <div className="qa-g-title">老板待办 <span className="qa-note">审批报价、确认客户接受</span><span className="qa-spacer" /><span className="qa-note">{open.length} 项</span></div>
        {open.length === 0 ? <div className="qa-row qa-done-row">当前没有待办，报价草案保存后审批任务会出现在这里</div> : open.map((task) => <div className="qa-row" key={task.id}>
          <div className="qa-c1">{task.title}<span className="qa-cat">{task.manualWorkType}</span></div>
          <div className="qa-c2">{task.reason}</div>
          <div className="qa-c3"><span className="qa-ai">证据：{task.evidenceSummary}</span></div>
          <div className="qa-c4"><span className="qa-ops">
            {task.kind === "quote_review" && <button className="qa-btn qa-small qa-primary" type="button" disabled={busy} onClick={() => command("review", { taskId: task.id, note })}>批准报价</button>}
            {task.kind === "customer_acceptance" && <button className="qa-btn qa-small qa-primary" type="button" disabled={busy} onClick={() => command("accept", { taskId: task.id })}>确认客户接受</button>}
          </span></div>
        </div>)}
      </section>
    </div>
  </div>;
}

export function QuoteReviewWorkbench({
  inquiry,
  workspace,
  busy,
  error,
  notice,
  ownerName,
  back,
  completeReview,
  logout,
  flowBar,
  confirmCandidate,
  confirmCandidates,
  decideDrawingReview,
  decideDrawingReviews,
  loadDrawingEvidence,
}: {
  inquiry: TrialInquiry | null;
  workspace: OwnerQuoteWorkspace | null;
  busy: boolean;
  error: string;
  notice: string;
  ownerName: string;
  back: () => void;
  completeReview: () => void;
  logout: () => void;
  flowBar?: ReactNode;
  confirmCandidate: (candidate: CandidateRequirement) => void;
  confirmCandidates: (candidates: CandidateRequirement[]) => void;
  decideDrawingReview: (analysis: StoredDrawingAnalysis, item: StoredDrawingReviewItem, decision: DrawingReviewDecisionDraft) => void;
  decideDrawingReviews: (submissions: QuoteReviewSubmission[]) => Promise<void>;
  loadDrawingEvidence: LoadDrawingEvidence;
}) {
  const [evidenceEntry, setEvidenceEntry] = useState<ReviewEntry | null>(null);
  const [editEntry, setEditEntry] = useState<DrawingReviewEntry | null>(null);
  const [editValue, setEditValue] = useState("");
  const entries = useMemo(() => {
    if (!inquiry) return [];
    const drawingGroups = new Map<string, { analysis: StoredDrawingAnalysis; item: StoredDrawingReviewItem }[]>();
    for (const analysis of inquiry.drawingAnalyses) {
      for (const item of analysis.reviewItems.filter((candidate) => (
        candidate.state === "open"
        && candidate.affectedField !== "unresolved_annotation"
        && (
          candidate.affectsQuote
          || candidate.blocksQuote
          || (
            candidate.candidates.length > 0
            && candidate.affectedField !== "technical_note"
          )
        )
      ))) {
        const key = [analysis.analysisRevisionId ?? "legacy", item.affectsQuote || item.blocksQuote ? "hot" : "calm", item.affectedField ?? "drawing", item.code, item.relation ?? "", item.resolutionMode ?? ""].join(":");
        drawingGroups.set(key, [...(drawingGroups.get(key) ?? []), { analysis, item }]);
      }
    }
    const drawing: ReviewEntry[] = [...drawingGroups.entries()].map(([key, members]) => {
      const first = members[0];
      const candidates = compactDrawingReviewCandidates(
        members.flatMap((member) => member.item.candidates),
        first.item.affectedField,
      );
      const item = {
        ...first.item,
        candidates,
        occurrenceCount: members.reduce((total, member) => total + (member.item.occurrenceCount ?? 1), 0),
      };
      return { key, kind: "drawing" as const, hot: item.affectsQuote || item.blocksQuote, analysis: first.analysis, item, members };
    });
    const candidates: ReviewEntry[] = inquiry.candidates.filter((candidate) => candidate.status !== "confirmed" && Boolean(candidate.value)).map((candidate) => ({ key: `candidate:${candidate.id}`, kind: "candidate" as const, hot: true, candidate }));
    return [...drawing, ...candidates];
  }, [inquiry]);
  const hot = entries.filter((entry) => entry.hot);
  const calm = entries.filter((entry) => !entry.hot);
  const adoptableCalm = calm.filter((entry): entry is DrawingReviewEntry => (
    entry.kind === "drawing"
    && hasConfidentDrawingRecommendation(entry.item)
    && drawingReviewDecision(entry.item) !== null
  ));
  const summary = inquiry && workspace ? partSummaryFor(inquiry, workspace) : inquiry?.drawingAnalyses.find((analysis) => analysis.partSummary)?.partSummary ?? null;
  const material = summary?.sections.find((section) => section.key === "material")?.lines[0] ?? "材料待确认";
  const adopt = (entry: ReviewEntry) => {
    if (entry.kind === "candidate") return confirmCandidate(entry.candidate);
    const submissions = entry.members.flatMap(({ analysis, item }): QuoteReviewSubmission[] => {
      const decision = drawingReviewDecision(item);
      return decision ? [{ analysis, item, decision }] : [];
    });
    if (submissions.length === 1) decideDrawingReview(submissions[0].analysis, submissions[0].item, submissions[0].decision);
    else if (submissions.length > 1) void decideDrawingReviews(submissions);
  };
  const modify = (entry: ReviewEntry) => {
    if (entry.kind === "candidate") return confirmCandidate(entry.candidate);
    setEditEntry(entry);
    setEditValue(reviewEditInitialValue(entry));
  };
  const closeEdit = () => {
    if (busy) return;
    setEditEntry(null);
    setEditValue("");
  };
  const submitEdit = () => {
    const value = editValue.trim();
    if (!editEntry || !value || busy) return;
    const submissions = editEntry.members.map(({ analysis, item }) => ({ analysis, item, decision: { action: "manual_value" as const, manualValue: value, note: "集中复核：人工修改" } }));
    setEditEntry(null);
    setEditValue("");
    if (submissions.length === 1) decideDrawingReview(submissions[0].analysis, submissions[0].item, submissions[0].decision);
    else void decideDrawingReviews(submissions);
  };
  const adoptAll = () => {
    const submissions = adoptableCalm.flatMap((entry): QuoteReviewSubmission[] => {
      return entry.members.flatMap(({ analysis, item }): QuoteReviewSubmission[] => {
        if (!hasConfidentDrawingRecommendation(item)) return [];
        const decision = drawingReviewDecision(item);
        return decision ? [{ analysis, item, decision }] : [];
      });
    });
    void decideDrawingReviews(submissions);
  };
  const decideSpecial = (entry: ReviewEntry, action: "ignore" | "unable_to_determine") => {
    if (entry.kind !== "drawing") return;
    const note = action === "ignore" ? "集中复核：忽略误报" : "集中复核：人工兜底，转人工核价";
    const submissions = entry.members.map(({ analysis, item }) => ({ analysis, item, decision: { action, note } }));
    if (submissions.length === 1) decideDrawingReview(submissions[0].analysis, submissions[0].item, submissions[0].decision);
    else void decideDrawingReviews(submissions);
  };
  const adoptableCandidates = hot.filter(
    (entry): entry is Extract<ReviewEntry, { kind: "candidate" }> =>
      entry.kind === "candidate" && entry.candidate.conflictingValues.length === 0,
  );
  const adoptAllCandidates = () => {
    confirmCandidates(adoptableCandidates.map((entry) => entry.candidate));
  };
  return <div className="quote-assistant-page qa-review-page">
    <style>{QUOTE_ASSISTANT_CSS}</style>
    <div className="qa-wrap">
      <div className="qa-brand"><div className="qa-name"><button type="button" className="qa-back" onClick={back}>← 返回工作台</button>报价助手 · 集中复核</div><button type="button" className="qa-badge-demo" onClick={logout}>{ownerName} · 退出</button></div>
      {flowBar}
      {error && <div className="qa-alert error" role="alert">{error}</div>}
      {notice && <div className="qa-alert" role="status">✓ {notice}</div>}
      <section className="qa-card qa-head"><h1>关键工艺要求 · 集中复核</h1><div className="qa-sub">询单 <b>{summary?.drawingNumber ?? inquiry?.customerLabel ?? "等待询单"} {summary?.partName ?? ""}</b> · {material} · {workspace?.quantity ? `${workspace.quantity} 件` : "数量待确认"} · {workspace?.requestedDelivery ?? "交期待确认"}</div><div className="qa-principle">本页只列<b>需要确认的识别结果</b>。图纸能回答的问题不向客户反问；客户需要补充的内容在工作台客户回复面板单独处理。</div><div className="qa-progress"><span className={`qa-pchip${hot.length === 0 ? " qa-ok" : ""}`}>影响报价 <b>{hot.length}</b> 项 · 需逐项确认</span><span className={`qa-pchip${calm.length === 0 ? " qa-ok" : ""}`}>常规工艺项 <b>{calm.length}</b> 项 · 可批量采纳</span><span className="qa-pchip">客户补充 <b>{workspace?.customerQuestions.length ?? 0}</b> 项 · 工作台处理</span></div></section>

      <section className="qa-card qa-group"><div className="qa-g-title">影响报价 <span className="qa-tag qa-hot">逐项确认</span><span className="qa-note">这些项目会改变工艺路线、成本或报价条件，确认后才进入核价</span><span className="qa-spacer" />{adoptableCandidates.length > 0 && <button className="qa-btn qa-small" type="button" disabled={busy} onClick={adoptAllCandidates}>采纳全部候选（{adoptableCandidates.length} 项）</button>}</div>{hot.length === 0 ? <div className="qa-row qa-done-row">当前没有待确认的报价影响项</div> : hot.map((entry) => <ReviewRow entry={entry} busy={busy} showEvidence={() => setEvidenceEntry(entry)} adopt={() => adopt(entry)} modify={() => modify(entry)} decideSpecial={(action) => decideSpecial(entry, action)} key={entry.key} />)}</section>

      <section className="qa-card qa-group"><div className="qa-g-title">常规工艺项 <span className="qa-tag qa-calm">明确建议可批量采纳</span><span className="qa-note">高置信建议可整组放行；低置信候选仍需逐项核对</span><span className="qa-spacer" /><button className="qa-btn qa-small" type="button" disabled={busy || adoptableCalm.length === 0} onClick={adoptAll}>全部采纳（{adoptableCalm.length} 项）</button></div>{calm.length === 0 ? <div className="qa-row qa-done-row">当前没有常规确认项</div> : calm.map((entry) => <ReviewRow entry={entry} busy={busy} showEvidence={() => setEvidenceEntry(entry)} adopt={() => adopt(entry)} modify={() => modify(entry)} decideSpecial={(action) => decideSpecial(entry, action)} key={entry.key} />)}</section>

      <div className="qa-card qa-foot"><div className="qa-foot-txt">还需确认：影响报价 <b>{hot.length}</b> 项 · 常规 <b>{calm.length}</b> 项</div><div className="qa-spacer" /><button className="qa-btn" type="button" onClick={back}>返回工作台</button><button className="qa-btn qa-primary" type="button" disabled={busy || entries.length > 0} onClick={completeReview}>完成复核</button></div>
    </div>
    {evidenceEntry && <ReviewEvidenceModal entry={evidenceEntry} close={() => setEvidenceEntry(null)} loadEvidence={loadDrawingEvidence} />}
    {editEntry && <ReviewEditModal entry={editEntry} value={editValue} busy={busy} setValue={setEditValue} close={closeEdit} submit={submitEdit} />}
    <div className={`qa-toast${error || notice || busy ? " qa-show" : ""}`}>{error || notice || (busy ? "正在等待服务端处理…" : "")}</div>
  </div>;
}

const QUOTE_ASSISTANT_CSS = String.raw`
.quote-assistant-page{--bg:#f5f6f8;--card:#fff;--line:#e6e8ec;--line-soft:#eef0f3;--ink:#1f2329;--ink-2:#646a73;--ink-3:#9aa0a8;--amber:#b45309;--amber-bg:#fdf6ec;--amber-line:#f0dfc2;--green:#16803c;--green-bg:#f0f9f2;--red:#c03434;--red-bg:#fdf1f1;--blue:#1d5fd1;--radius:12px;--shadow:0 1px 2px rgba(16,24,40,.04),0 1px 3px rgba(16,24,40,.06);min-height:100vh;padding:24px 16px 64px;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif;font-size:14px;line-height:1.6}
.quote-assistant-page *{box-sizing:border-box;margin:0;padding:0}.qa-wrap{max-width:1040px;margin:0 auto;display:flex;flex-direction:column;gap:14px}.qa-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow)}
.qa-brand{display:flex;align-items:center;justify-content:space-between;padding:0 4px;gap:12px}.qa-name{font-weight:700;font-size:15px}.qa-brand-actions{display:flex;align-items:center;justify-content:flex-end;gap:8px;min-width:0}.qa-inquiry-switch{display:flex;align-items:center;gap:7px;font-size:12px;color:var(--ink-3)}.qa-inquiry-switch select{max-width:280px;height:30px;border:1px solid var(--line);border-radius:8px;background:#fff;color:var(--ink);padding:0 30px 0 10px;font:inherit;font-size:12.5px;cursor:pointer}.qa-inquiry-switch select:focus{outline:2px solid #d8dee9}.qa-inquiry-switch select:disabled{color:var(--ink-3);background:#f4f5f7;cursor:wait}.qa-badge-demo{font:inherit;font-size:12px;color:var(--amber);background:var(--amber-bg);border:1px solid var(--amber-line);border-radius:999px;padding:2px 10px;cursor:pointer;white-space:nowrap}.qa-back{margin-right:12px;border:0;color:var(--blue);background:transparent;font:inherit;font-size:13px;font-weight:600;cursor:pointer}
.qa-rfq-head{padding:16px 20px}.qa-rfq-title{font-size:17px;font-weight:700;display:flex;align-items:center;gap:10px;flex-wrap:wrap}.qa-pn{color:var(--ink-2);font-weight:600}.qa-rfq-meta{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.qa-chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:999px;padding:3px 12px;font-size:13px;color:var(--ink-2);background:#fafbfc}.qa-chip b{color:var(--ink);font-weight:600}.qa-chip.qa-need{border-color:var(--amber-line);background:var(--amber-bg);color:var(--amber)}.qa-chip input{width:72px;border:1px solid var(--amber-line);border-radius:6px;padding:1px 6px;font-size:13px;background:#fff;color:var(--ink)}.qa-chip input:focus{outline:none}.qa-chip input::placeholder{color:var(--ink-3)}
.qa-quote-bar{padding:16px 20px}.qa-quote-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.qa-qcell{border:1px solid var(--line-soft);border-radius:10px;padding:10px 14px;background:#fcfcfd}.qa-lab{font-size:12px;color:var(--ink-3);margin-bottom:2px}.qa-val{font-size:18px;font-weight:700}.qa-sub{font-size:12px;color:var(--ink-3)}.qa-qcell.qa-pending .qa-val{color:var(--amber);font-size:15px}.qa-qcell.qa-state-ok{border-color:#cbe7d3;background:var(--green-bg)}.qa-qcell.qa-state-ok .qa-val{color:var(--green);font-size:15px}.qa-qcell.qa-state-no{border-color:#f0d5d5;background:var(--red-bg)}.qa-qcell.qa-state-no .qa-val{color:var(--red);font-size:15px}.qa-quote-actions{display:flex;align-items:center;gap:10px;margin-top:14px;flex-wrap:wrap}
.qa-manufacturing{padding:6px 20px 18px}.qa-route{display:flex;gap:12px;align-items:flex-start;padding:10px 12px;border:1px solid #dbe6f8;border-radius:9px;background:#f5f9ff}.qa-route span{flex:none;color:#58729a;font-size:12px}.qa-route b{font-size:13.5px;color:#263e62}.qa-manufacturing-grid{display:grid;grid-template-columns:.85fr 1.15fr 1.15fr;gap:12px;margin-top:12px}.qa-analysis-panel{border:1px solid var(--line-soft);border-radius:10px;padding:11px 12px;background:#fcfcfd}.qa-analysis-panel h3{font-size:12px;color:var(--ink-3);margin-bottom:7px}.qa-analysis-panel dl div{display:flex;justify-content:space-between;gap:10px;padding:4px 0;border-bottom:1px dashed var(--line-soft)}.qa-analysis-panel dl div:last-child{border-bottom:0}.qa-analysis-panel dt{flex:none;color:var(--ink-3);font-size:11.5px}.qa-analysis-panel dd{text-align:right;color:var(--ink);font-size:12.5px}.qa-analysis-panel ul{list-style:none;display:flex;flex-direction:column;gap:8px}.qa-analysis-panel li{display:grid;grid-template-columns:auto 1fr;gap:2px 7px;align-items:start}.qa-analysis-panel li b{font-size:12.5px}.qa-analysis-panel li small{grid-column:2;color:var(--ink-3);font-size:11.5px;line-height:1.45}.qa-impact-tag{display:inline-block;border:1px solid var(--line);border-radius:5px;padding:0 5px;font-size:10.5px;white-space:nowrap}.qa-impact-high,.qa-impact-critical,.qa-impact-blocker{color:var(--red);border-color:#f0d5d5;background:var(--red-bg)}.qa-impact-medium,.qa-impact-warning{color:var(--amber);border-color:var(--amber-line);background:var(--amber-bg)}.qa-impact-low{color:var(--green);border-color:#cbe7d3;background:var(--green-bg)}.qa-analysis-foot{display:grid;grid-template-columns:.8fr 1.2fr;gap:12px;margin-top:12px}.qa-analysis-foot div{border-left:3px solid var(--line);padding:2px 10px}.qa-analysis-foot span{display:block;color:var(--ink-3);font-size:11.5px}.qa-analysis-foot b{display:block;font-size:12.5px;font-weight:500}.qa-empty-analysis{color:var(--ink-3);font-size:12px}
.qa-btn{border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:8px;padding:7px 16px;font-size:13.5px;cursor:pointer;transition:.15s;font-family:inherit}.qa-btn:hover{border-color:#c9cdd4;background:#fafbfc}.qa-btn.qa-primary{background:var(--ink);color:#fff;border-color:var(--ink)}.qa-btn.qa-primary:hover{background:#333a45}.qa-btn:disabled{background:#d3d6db;border-color:#d3d6db;color:#8a8f98;cursor:not-allowed}.qa-btn.qa-small{padding:4px 12px;font-size:12.5px;border-radius:7px}.qa-btn.qa-warn{border-color:var(--amber-line);color:var(--amber);background:var(--amber-bg)}.qa-hint{font-size:12.5px;color:var(--ink-3)}
.qa-todo{padding:6px 20px 14px}.qa-sec-title{font-size:14px;font-weight:700;padding:12px 0 4px;display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}.qa-count{font-size:12px;color:#fff;background:var(--red);border-radius:999px;padding:1px 9px;font-weight:600}.qa-count.qa-done{background:var(--green)}.qa-note{font-size:12px;color:var(--ink-3);font-weight:400}.qa-link{border:0;color:var(--blue);background:transparent;font:inherit;cursor:pointer}.qa-todo-item{display:flex;align-items:flex-start;gap:12px;padding:12px 4px;border-bottom:1px dashed var(--line-soft)}.qa-todo-item:last-child{border-bottom:none}.qa-idx{flex:none;width:22px;height:22px;border-radius:50%;background:var(--ink);color:#fff;font-size:12px;display:flex;align-items:center;justify-content:center;margin-top:2px}.qa-todo-item.qa-done .qa-idx{background:var(--green)}.qa-body{flex:1;min-width:0}.qa-txt{font-size:13.5px}.qa-tag-price{display:inline-block;font-size:11px;color:var(--amber);background:var(--amber-bg);border:1px solid var(--amber-line);border-radius:5px;padding:0 6px;margin-left:6px;vertical-align:1px}.qa-impact{font-size:12px;color:var(--ink-3);margin-top:2px}.qa-todo-item>.qa-ops{flex:none;display:flex;gap:8px;align-items:center}.qa-todo-item.qa-done .qa-txt{color:var(--ink-3);text-decoration:line-through}.qa-todo-item.qa-done .qa-impact,.qa-todo-item.qa-done>.qa-ops{display:none}.qa-done-mark{font-size:12.5px;color:var(--green);font-weight:600;display:none}.qa-todo-item.qa-done .qa-done-mark{display:block;text-decoration:none}
.qa-facts{padding:6px 20px 16px}.qa-facts-collapsed{padding:0}.qa-facts-collapsed>summary{cursor:pointer;padding:14px 20px;font-size:13.5px;font-weight:700;list-style:none;user-select:none}.qa-facts-collapsed>summary::before{content:"▸";margin-right:8px;color:var(--ink-3);display:inline-block;transition:.15s}.qa-facts-collapsed[open]>summary::before{transform:rotate(90deg)}.qa-facts-collapsed>summary span{margin-left:8px;color:var(--ink-3);font-size:12px;font-weight:400}.qa-facts-collapsed[open]>summary{border-bottom:1px solid var(--line-soft)}.qa-facts-body{padding:0 20px 16px}.qa-fact-group{padding:10px 0 2px}.qa-g-name{font-size:12px;color:var(--ink-3);margin-bottom:6px;letter-spacing:.5px}.qa-fact-rows{display:flex;flex-wrap:wrap;gap:8px}.qa-fact{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line-soft);border-radius:8px;padding:5px 11px;font:inherit;font-size:13px;background:#fcfcfd;color:var(--ink-2)}.qa-fact .qa-ok{color:var(--green);font-size:12px}.qa-fact.qa-pending{border-color:var(--amber-line);background:var(--amber-bg);color:var(--ink)}.qa-fact.qa-clickable{cursor:pointer}.qa-fact .qa-warn{color:var(--amber);font-size:12px}
.qa-conversation{overflow:hidden;background:#fafbfc;box-shadow:none}.qa-conversation>summary{min-height:46px;padding:11px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px;cursor:pointer;list-style:none;color:var(--ink-2);user-select:none}.qa-conversation>summary::-webkit-details-marker{display:none}.qa-conversation-summary{min-width:0;display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600}.qa-conversation-summary>i{width:7px;height:7px;flex:none;border-radius:50%;background:#6fa88b;box-shadow:0 0 0 3px #e5f2eb}.qa-conversation-summary small{min-width:0;color:var(--ink-3);font-size:11.5px;font-weight:400;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.qa-conversation-action{flex:none;color:var(--ink-3);font-size:11.5px}.qa-conversation-action::after{content:"▾";display:inline-block;margin-left:6px;transition:transform .15s}.qa-conversation[open] .qa-conversation-action::after{transform:rotate(180deg)}.qa-conversation[open] .qa-conversation-action{font-size:0}.qa-conversation[open] .qa-conversation-action::before{content:"收起";font-size:11.5px}.qa-conversation-body{border-top:1px solid var(--line-soft);background:#fff}.qa-conversation-head{padding:12px 16px 9px;display:flex;align-items:flex-start;justify-content:space-between;gap:10px}.qa-conversation-head b,.qa-conversation-head small{display:block}.qa-conversation-head b{font-size:13.5px}.qa-conversation-head small{margin-top:2px;color:var(--ink-3);font-size:11px}.qa-conversation-head>span{padding:1px 7px;border:1px solid var(--line);border-radius:999px;color:var(--ink-3);background:#fafbfc;font-size:10.5px;white-space:nowrap}.qa-mini-chat{max-height:330px;min-height:130px;padding:8px 16px 16px;display:flex;flex-direction:column;gap:9px;overflow-y:auto;scrollbar-color:#ccd1d8 transparent}.qa-mini-message{align-self:flex-start;max-width:78%;padding:8px 10px;border:1px solid var(--line);border-radius:4px 11px 11px 11px;background:#f7f8fa}.qa-mini-message header{display:flex;align-items:center;justify-content:space-between;gap:14px}.qa-mini-message header b{font-size:10.5px;color:var(--ink-2)}.qa-mini-message time{font-size:10px;color:var(--ink-3)}.qa-mini-message p{margin-top:3px;font-size:12.5px;line-height:1.65;white-space:pre-wrap;overflow-wrap:anywhere}.qa-mini-customer{align-self:flex-end;border-color:#d7e7df;border-radius:11px 4px 11px 11px;background:#edf6f1}.qa-mini-owner{align-self:flex-end;border-color:#dbe3f2;border-radius:11px 4px 11px 11px;background:#f1f5fb}.qa-mini-owner header b{color:#365f9b}.qa-mini-system{align-self:center;max-width:92%;border-style:dashed;border-radius:8px;color:var(--ink-3);background:#fff}.qa-conversation-empty{margin:auto;color:var(--ink-3);font-size:12px}.qa-manual-compose{padding:12px 16px 14px;border-top:1px solid var(--line-soft);background:#fafbfc}.qa-manual-compose>label{display:flex;align-items:baseline;gap:8px}.qa-manual-compose>label span{font-size:12.5px;font-weight:700}.qa-manual-compose>label small{color:var(--ink-3);font-size:11px}.qa-manual-compose textarea{width:100%;min-height:78px;margin-top:7px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;color:var(--ink);background:#fff;font:inherit;font-size:13px;line-height:1.6;resize:vertical}.qa-manual-compose textarea:focus{outline:2px solid #d8dee9}.qa-question-links{margin-top:8px;padding:7px 9px 8px;border:1px solid var(--line);border-radius:8px;background:#fff}.qa-question-links legend{padding:0 4px;color:var(--ink-3);font-size:10.5px}.qa-question-links label{display:flex;align-items:flex-start;gap:7px;color:var(--ink-2);font-size:11.5px;line-height:1.45}.qa-question-links label+label{margin-top:5px}.qa-question-links input{margin-top:2px;accent-color:var(--green)}.qa-question-links span{font-weight:400}.qa-manual-compose>.qa-ops{margin-top:8px;display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}.qa-manual-compose>.qa-ops>span{margin-right:auto;color:var(--ink-3);font-size:10.5px}.qa-trace{border:1px solid var(--line);border-radius:var(--radius);background:#fafbfc}.qa-trace>summary{cursor:pointer;padding:14px 20px;font-size:13.5px;color:var(--ink-2);list-style:none;user-select:none}.qa-trace>summary::before{content:"▸";margin-right:8px;color:var(--ink-3);display:inline-block;transition:.15s}.qa-trace[open]>summary::before{transform:rotate(90deg)}.qa-trace .qa-inner{padding:0 20px 18px;font-size:12.5px;color:var(--ink-2)}.qa-conf{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid var(--line-soft)}
.qa-veil{position:relative}.qa-veil.qa-recomputing .qa-quote-grid,.qa-veil.qa-recomputing .qa-quote-actions{opacity:.35;pointer-events:none;filter:grayscale(.4)}.qa-veil-msg{display:none;position:absolute;inset:0;align-items:center;justify-content:center;font-size:13.5px;color:var(--ink-2);background:rgba(255,255,255,.55);border-radius:var(--radius);z-index:2}.qa-recomputing .qa-veil-msg{display:flex}.qa-toast{position:fixed;left:50%;bottom:32px;transform:translateX(-50%) translateY(20px);background:var(--ink);color:#fff;font-size:13.5px;padding:10px 18px;border-radius:10px;opacity:0;transition:.25s;pointer-events:none;z-index:99;max-width:80vw}.qa-toast.qa-show{opacity:1;transform:translateX(-50%) translateY(0)}
.qa-review-page{padding-bottom:96px}.qa-head{padding:16px 20px}.qa-head h1{font-size:17px;margin-bottom:4px}.qa-head .qa-sub{font-size:13px;color:var(--ink-2)}.qa-head .qa-sub b{color:var(--ink)}.qa-principle{margin-top:12px;border:1px solid #dbe6f8;background:#f5f9ff;border-radius:10px;padding:10px 14px;font-size:12.5px;color:#3c5a86;line-height:1.7}.qa-progress{display:flex;gap:10px;margin-top:12px;flex-wrap:wrap}.qa-pchip{border:1px solid var(--line);border-radius:999px;padding:4px 14px;font-size:12.5px;color:var(--ink-2);background:#fafbfc}.qa-pchip b{color:var(--ink)}.qa-pchip.qa-ok{border-color:#cbe7d3;background:var(--green-bg);color:var(--green)}
.qa-group{padding:6px 20px 16px}.qa-g-title{font-size:14px;font-weight:700;padding:12px 0 4px;display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.qa-tag{font-size:11px;border-radius:5px;padding:1px 8px;font-weight:600}.qa-tag.qa-hot{color:var(--red);background:var(--red-bg);border:1px solid #f0d5d5}.qa-tag.qa-calm{color:var(--ink-2);background:#f4f5f7;border:1px solid var(--line)}.qa-spacer{flex:1}.qa-row{display:grid;grid-template-columns:minmax(180px,1.1fr) minmax(150px,.9fr) minmax(200px,1.2fr) auto;gap:12px;align-items:center;padding:12px 4px;border-bottom:1px dashed var(--line-soft)}.qa-row:last-child{border-bottom:none}.qa-c1{font-size:13.5px;font-weight:600}.qa-cat{display:block;font-size:11.5px;color:var(--ink-3);font-weight:400;margin-top:1px}.qa-c2{font-size:12.5px;color:var(--amber)}.qa-c3{font-size:13px;color:var(--ink-2)}.qa-ai{font-size:11px;color:var(--ink-3);display:block}.qa-c4{display:flex;gap:8px;align-items:center;justify-content:flex-end}.qa-c4 .qa-ops{display:flex;gap:8px}.qa-evi{border:0;color:var(--blue);background:transparent;font:inherit;font-size:12px;cursor:pointer;white-space:nowrap}.qa-done-row{display:block;color:var(--ink-3)}.qa-foot{position:sticky;bottom:16px;display:flex;align-items:center;gap:14px;padding:12px 18px;border-radius:var(--radius);box-shadow:0 4px 16px rgba(16,24,40,.12)}.qa-foot-txt{font-size:13px;color:var(--ink-2)}.qa-foot-txt b{color:var(--ink)}
.qa-modal-mask{position:fixed;inset:0;background:rgba(16,24,40,.4);display:none;align-items:center;justify-content:center;z-index:50;padding:20px}.qa-modal-mask.qa-show{display:flex}.qa-modal{background:#fff;border-radius:14px;max-width:620px;width:100%;max-height:80vh;overflow:auto;padding:20px 22px;box-shadow:0 12px 40px rgba(0,0,0,.2)}.qa-modal h3{font-size:15px;margin-bottom:4px}.qa-m-sub{font-size:12px;color:var(--ink-3);margin-bottom:12px}.qa-modal pre{background:#fafbfc;border:1px solid var(--line-soft);border-radius:8px;padding:12px 14px;font-size:12.5px;line-height:1.8;white-space:pre-wrap;color:var(--ink-2)}.qa-edit-label{display:block;font-size:12.5px;font-weight:600;color:var(--ink-2);margin-bottom:5px}.qa-edit-input{width:100%;min-height:96px;border:1px solid var(--line);border-radius:9px;padding:10px 12px;font:inherit;font-size:13.5px;line-height:1.65;color:var(--ink);background:#fcfcfd;resize:vertical}.qa-edit-input:focus{outline:2px solid #d8dee9;border-color:#c9cdd4}.qa-edit-input:disabled{background:#f4f5f7;color:var(--ink-3)}.qa-drawing{margin-top:10px;border:1px dashed var(--line);border-radius:8px;min-height:150px;display:flex;align-items:center;justify-content:center;color:var(--ink-3);font-size:12.5px;background:#fcfcfd;overflow:hidden}.qa-drawing img{display:block;max-width:100%;max-height:420px}.qa-m-ops{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
@media(max-width:860px){.qa-manufacturing-grid,.qa-analysis-foot{grid-template-columns:1fr}.qa-row{grid-template-columns:1fr;gap:6px}.qa-c4{justify-content:flex-start}}@media(max-width:760px){.qa-brand{align-items:flex-start}.qa-brand-actions{align-items:flex-end;flex-direction:column}.qa-inquiry-switch span{display:none}.qa-inquiry-switch select{max-width:210px}.qa-quote-grid{grid-template-columns:repeat(2,1fr)}.qa-todo-item{flex-direction:column}.qa-todo-item>.qa-ops{align-self:flex-start}.qa-conversation-summary small{display:none}.qa-mini-message{max-width:90%}.qa-manual-compose label{display:block}.qa-manual-compose label small{margin-top:2px;display:block}.qa-manual-compose>.qa-ops>span{width:100%}}
.qa-quote-form{display:grid;grid-template-columns:minmax(160px,.6fr) minmax(120px,.4fr) minmax(220px,1fr) auto;gap:10px;align-items:end;padding:8px 0 4px}.qa-quote-form label{display:flex;flex-direction:column;gap:4px;font-size:12.5px;font-weight:600;color:var(--ink-2)}.qa-quote-form input,.qa-quote-form textarea{border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit;font-size:13px;color:var(--ink);background:#fcfcfd}.qa-quote-form input:focus,.qa-quote-form textarea:focus{outline:2px solid #d8dee9;border-color:#c9cdd4}.qa-quote-form textarea{resize:vertical;min-height:38px}@media(max-width:860px){.qa-quote-form{grid-template-columns:1fr}}
.qa-alert{border:1px solid #cbe7d3;border-radius:10px;padding:10px 14px;font-size:12.5px;color:var(--green);background:var(--green-bg)}
.qa-alert.error{border-color:#f0d5d5;color:var(--red);background:var(--red-bg)}
`;

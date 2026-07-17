"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type {
  DemoAttachment,
  DemoClientSession,
  DemoDiagnostics,
  DemoDrawingAnalysis,
  DemoDrawingRole,
  DemoGateway,
  DemoMessage,
  DemoSummary,
  DemoVerdict,
} from "./demo-contracts";
import {
  clearPendingDemoSend,
  drawingFileSignature,
  loadPendingDemoSend,
  reconcilePendingDemoSend,
  savePendingDemoSend,
  type PendingDemoSend,
} from "./demo-pending";
import { pollDemoDrawingAnalysis, pollPendingDemoSession } from "./demo-polling";

const SAMPLE = "想询价：6061-T6 铝合金定位块，100 件，CNC 铣削，关键尺寸公差 ±0.05 mm，阳极氧化，希望 15 天内交付。";
const FIELD_LABELS: Record<string, string> = {
  part_name_or_use: "零件 / 用途",
  material: "材料",
  process: "加工工艺",
  quantity: "数量",
  tolerance: "公差 / 质量",
  surface_treatment: "表面处理",
  requested_delivery_date: "期望交期",
};
const RESULT_LABELS: Record<string, string> = {
  ask_information: "继续向客户补充信息",
  handoff: "转交工厂负责人确认",
  no_reply: "资料已整理，等待人工报价",
  close_session: "本次会话已结束",
};
const VERDICTS: Array<[DemoVerdict, string]> = [
  ["correct", "符合预期"],
  ["partial", "部分符合"],
  ["incorrect", "不符合"],
];
const DRAWING_STATUS_LABELS: Record<string, string> = {
  verified: "已核验",
  uncertain: "需要技术复核",
  conflict: "存在冲突",
  unsupported: "格式或内容暂不支持",
};
const DRAWING_SEVERITY_LABELS: Record<string, string> = {
  info: "提示",
  warning: "警告",
  blocker: "阻断项",
};
const DRAWING_FACT_LABELS: Record<string, string> = {
  drawing_number: "图号",
  revision: "版本",
  part_name: "零件名称",
  material: "材料",
  declared_unit: "单位",
  general_tolerance: "一般公差",
  dimensional_tolerance: "尺寸公差",
  geometric_tolerance: "形位公差",
  surface_roughness: "粗糙度",
  thread: "螺纹",
  surface_treatment: "表面处理",
  heat_treatment: "热处理",
};
const DRAWING_ROLE_LABELS: Record<DemoDrawingRole, string> = {
  primary_drawing: "主图",
  supplementary_drawing: "补充图",
  companion_model: "配套 3D",
};

type PendingDrawing = { file: File; role: DemoDrawingRole };

function isCompanionModel(file: File): boolean {
  return /\.(?:step|stp)$/i.test(file.name);
}

function assignDrawingRoles(files: File[]): PendingDrawing[] {
  const primaryIndex = files.findIndex((file) => !isCompanionModel(file));
  return files.map((file, index) => ({
    file,
    role: isCompanionModel(file)
      ? "companion_model"
      : index === primaryIndex
        ? "primary_drawing"
        : "supplementary_drawing",
  }));
}

const DIAGNOSTIC_STATUS_LABELS: Record<DemoDiagnostics["status"], string> = {
  completed: "正常完成",
  degraded: "降级完成",
  fallback: "安全回退",
};
const FAILURE_STAGE_LABELS: Record<string, string> = {
  input_policy: "输入安全策略",
  drawing_validation: "图纸上下文校验",
  model_call: "模型调用",
  response_validation: "响应校验",
  factory_tool: "工厂资料查询",
  factory_tool_validation: "工厂资料结果校验",
  planning: "任务规划",
  budget: "预算门禁",
  policy: "执行策略",
  agent_step: "Agent 步骤",
  verification: "步骤校验",
  agent_loop: "Agent 循环",
  send_policy: "发送策略",
};
const FALLBACK_CODE_LABELS: Record<string, string> = {
  model_unavailable: "模型暂不可用",
  model_output_truncated: "模型输出被截断",
  model_format_invalid: "模型格式无效",
  token_budget_exhausted: "Token 预算已用尽",
  model_call_budget_exhausted: "模型调用预算已用尽",
  model_token_estimator_failed: "Token 估算失败",
  duration_budget_exhausted: "运行时长预算已用尽",
  skill_step_budget_exhausted: "Skill 步骤预算已用尽",
  tool_call_budget_exhausted: "Tool 调用预算已用尽",
};
const STEP_NODE_LABELS: Record<string, string> = {
  customer_message_received: "收到客户消息",
  input_risk_evaluated: "输入风险校验",
  drawing_context_validated: "图纸上下文校验",
  model_input_minimized: "输入最小化",
  loop_budget_evaluated: "循环预算校验",
  model_requested: "模型请求",
  model_completed: "模型完成",
  model_response_validated: "响应校验",
  factory_tool_route_evaluated: "工厂资料路由",
  factory_tool_requested: "工厂资料请求",
  factory_tool_completed: "工厂资料返回",
  factory_tool_result_validated: "工厂资料校验",
  planner_decision_validated: "任务规划校验",
  step_policy_evaluated: "步骤策略校验",
  tool_policy_evaluated: "Tool 策略校验",
  skill_step_executed: "Skill 步骤执行",
  step_verified: "步骤结果校验",
  loop_completed: "Agent 循环完成",
  send_policy_evaluated: "发送策略",
  conversation_outcome_produced: "会话结果",
};
const STEP_STATUS_LABELS: Record<string, string> = {
  succeeded: "成功",
  failed: "失败",
  superseded: "已替代",
  unknown: "状态未知",
};
const STEP_ERROR_CODE_LABELS: Record<string, string> = {
  input_policy_failed: "输入策略失败",
  drawing_validation_failed: "图纸校验失败",
  model_call_failed: "模型调用失败",
  response_validation_failed: "响应校验失败",
  factory_tool_failed: "工厂 Tool 失败",
  factory_tool_validation_failed: "Tool 结果校验失败",
  planning_failed: "计划校验失败",
  budget_failed: "预算门禁失败",
  policy_failed: "策略门禁失败",
  agent_step_failed: "Agent 步骤失败",
  verification_failed: "步骤验证失败",
  agent_loop_failed: "Agent 循环失败",
  send_policy_failed: "发送策略失败",
  agent_failed: "Agent 内部失败",
};

function DiagnosticPanel({ diagnostics }: { diagnostics: DemoDiagnostics }) {
  const fallbackLabel = diagnostics.fallbackCode
    ? FALLBACK_CODE_LABELS[diagnostics.fallbackCode] ?? "未知安全回退"
    : null;
  return <details className={`dc-diagnostics ${diagnostics.status}`}>
    <summary><span>本轮诊断</span><strong>{DIAGNOSTIC_STATUS_LABELS[diagnostics.status]}</strong></summary>
    <div className="dc-diagnostic-grid">
      <span>模型调用<strong>{diagnostics.modelCallCount} 次</strong></span>
      <span>运行模式<strong>{diagnostics.modelMode === "thinking" ? "深度思考" : diagnostics.modelMode === "standard" ? "标准" : "未调用"}</strong></span>
      <span>模型用量<strong>{diagnostics.inputTokens} 入 / {diagnostics.outputTokens} 出</strong></span>
      <span>格式修复<strong>{diagnostics.formatRetryUsed ? "已触发" : "未触发"}</strong></span>
      <span>深度复核<strong>{diagnostics.thinkingReviewUsed ? "已触发" : "未触发"}</strong></span>
      <span>降级模式<strong>{diagnostics.degradedMode ? "是" : "否"}</strong></span>
    </div>
    {(diagnostics.failureStage || fallbackLabel) && <div className="dc-diagnostic-alert">
      {diagnostics.failureStage && <span>失败节点：{FAILURE_STAGE_LABELS[diagnostics.failureStage] ?? "未知节点"}</span>}
      {fallbackLabel && <strong>{fallbackLabel}</strong>}
    </div>}
    {diagnostics.steps.length > 0 && <ol className="dc-diagnostic-steps">{diagnostics.steps.map((step, index) => <li key={`${step.node}:${step.attempt ?? index}:${index}`}>
      <span>{STEP_NODE_LABELS[step.node] ?? "其他节点"}</span>
      <small>{STEP_STATUS_LABELS[step.status] ?? "状态未知"}{step.errorCode ? ` · ${STEP_ERROR_CODE_LABELS[step.errorCode] ?? "安全错误"}` : ""}{step.attempt !== null ? ` · 第 ${step.attempt} 次` : ""}{step.durationMs !== null ? ` · ${step.durationMs} ms` : ""}</small>
    </li>)}</ol>}
  </details>;
}

function SummaryCard({ summary }: { summary: DemoSummary }) {
  return <section className="dc-summary" aria-label="Agent 识别结果">
    <div>
      <span>已识别要求</span>
      <div className="dc-tags">{summary.recognized.length ? summary.recognized.map((item) => <b className={item.status === "conflict" ? "conflict" : ""} key={`${item.field}:${item.value}`}>
        {FIELD_LABELS[item.field] ?? item.field}<em>{item.value}</em>
      </b>) : <small>暂未识别出明确要求</small>}</div>
    </div>
    <div>
      <span>待客户补充</span>
      <div className="dc-tags missing">{summary.missingCustomerFields.length ? summary.missingCustomerFields.map((field) => <b key={field}>{FIELD_LABELS[field] ?? field}</b>) : <small>客户信息已基本齐全</small>}</div>
    </div>
    <div>
      <span>工厂资料缺口</span>
      <div className="dc-tags gaps">{summary.factoryDataGaps.length ? summary.factoryDataGaps.map((gap) => <b key={gap}>{gap}</b>) : <small>本轮未发现新的资料缺口</small>}</div>
    </div>
    <footer><span>当前处理</span><strong>{RESULT_LABELS[summary.result] ?? "安全回复客户"}</strong></footer>
  </section>;
}

function AttachmentList({ attachments }: { attachments: DemoAttachment[] }) {
  if (!attachments.length) return null;
  return <div className="dc-attachments">{attachments.map((attachment) => <article key={attachment.id}>
    <i>{attachment.filename.split(".").pop()?.toUpperCase().slice(0, 4) || "FILE"}</i>
    <div><strong>{attachment.filename}</strong><small>原文件已完成安全归档</small></div>
  </article>)}</div>;
}

function formatDrawingBbox(bbox: [number, number, number, number] | null): string {
  if (!bbox) return "";
  const values = bbox.map((value) => Number((value * 100).toFixed(1)));
  return ` · 区域 x ${values[0]}% · y ${values[1]}% · 宽 ${values[2]}% · 高 ${values[3]}%`;
}

function publicEvidenceLabel(reference: string): string {
  const match = /^page:(\d+)$/.exec(reference);
  return match ? `第 ${match[1]} 页` : "已记录证据";
}

function DrawingAnalysisCard({ analysis }: { analysis: DemoDrawingAnalysis }) {
  if (analysis.status === "queued" || analysis.status === "running") {
    return <section className="dc-drawing-analysis pending" aria-label="图纸分析结果">
      <header><strong>DrawingVisionAgent</strong><span>{analysis.status === "queued" ? "排队中" : "正在执行 PDF / OCR / 视觉 / STEP 核验"}</span></header>
    </section>;
  }
  if (analysis.status === "failed" || !analysis.summary) {
    return <section className="dc-drawing-analysis failed" aria-label="图纸分析结果">
      <header><strong>DrawingVisionAgent</strong><span>分析失败，可重新提交</span></header>
    </section>;
  }
  const summary = analysis.summary;
  return <section className={`dc-drawing-analysis ${summary.technicalStatus}`} aria-label="图纸分析结果">
    <header><strong>DrawingVisionAgent</strong><span>{DRAWING_STATUS_LABELS[summary.technicalStatus]}</span></header>
    <div className="dc-drawing-facts">{summary.facts.length ? summary.facts.map((fact, index) => <article key={`${fact.kind}:${fact.value}:${index}`}>
      <small>{DRAWING_FACT_LABELS[fact.kind] ?? fact.kind} · {DRAWING_STATUS_LABELS[fact.technicalStatus]} · 置信度 {(fact.confidence * 100).toFixed(0)}%</small>
      <b>{fact.value}</b>
      <em>{fact.evidenceRefs.map((evidence) => {
        const file = analysis.attachments.find((item) => item.attachmentId === evidence.attachmentId);
        return `${file?.filename ?? (file ? DRAWING_ROLE_LABELS[file.role] : "图纸")} · 第 ${evidence.page} 页${formatDrawingBbox(evidence.normalizedBbox)}`;
      }).join("；")}</em>
    </article>) : <p>未提取到可核验事实。</p>}</div>
    {summary.issues.length > 0 && <details><summary>发现 {summary.issues.length} 项缺失、冲突或不确定信息</summary><ul>{summary.issues.map((issue, index) => {
      const file = analysis.attachments.find((item) => item.attachmentId === issue.attachmentId);
      return <li key={`${issue.code}:${index}`}>
        <div><strong>{DRAWING_SEVERITY_LABELS[issue.severity]} · {DRAWING_STATUS_LABELS[issue.technicalStatus]}</strong><code>{issue.code}</code></div>
        {(issue.affectedField || file) && <span>{issue.affectedField ? `字段：${DRAWING_FACT_LABELS[issue.affectedField] ?? issue.affectedField}` : ""}{issue.affectedField && file ? " · " : ""}{file ? `文件：${file.filename}` : ""}</span>}
        {issue.candidateValues.length > 0 && <span>候选值：{issue.candidateValues.join(" / ")}</span>}
        {issue.evidenceRefs.length > 0 && <span>证据：{issue.evidenceRefs.map(publicEvidenceLabel).join(" · ")}</span>}
      </li>;
    })}</ul></details>}
  </section>;
}

function Feedback({ message, busy, submit }: { message: DemoMessage; busy: boolean; submit: (verdict: DemoVerdict, note: string) => void }) {
  const [note, setNote] = useState(message.feedback?.note ?? "");
  if (!message.runId) return null;
  return <div className="dc-feedback">
    <span>这次回答符合你的业务预期吗？</span>
    <div>{VERDICTS.map(([value, label]) => <button className={message.feedback?.verdict === value ? "active" : ""} disabled={busy} key={value} onClick={() => submit(value, note)}>{label}</button>)}</div>
    <input aria-label="补充正确做法" value={note} onChange={(event) => setNote(event.target.value)} placeholder="可选：告诉我们正确做法" />
  </div>;
}

function Message({ message, busy, evaluate }: { message: DemoMessage; busy: boolean; evaluate: (runId: string, verdict: DemoVerdict, note: string) => void }) {
  return <article className={`dc-message ${message.sender === "customer" ? "customer" : "agent"}`}>
    <header><span>{message.sender === "customer" ? "你 · 模拟客户" : "询单 Agent"}</span><time>{new Date(message.sentAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</time></header>
    <p>{message.body}</p>
    <AttachmentList attachments={message.attachments} />
    {message.drawingAnalysis && <DrawingAnalysisCard analysis={message.drawingAnalysis} />}
    {message.summary && <SummaryCard summary={message.summary} />}
    {message.sender === "agent" && message.diagnostics && <DiagnosticPanel diagnostics={message.diagnostics} />}
    {message.sender === "agent" && <Feedback message={message} busy={busy} submit={(verdict, note) => evaluate(message.runId!, verdict, note)} />}
  </article>;
}

function newClientMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `demo-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function ProcessingBanner({ snapshot }: { snapshot: DemoClientSession["snapshot"] }) {
  if (snapshot.processingStatus === "idle") return null;
  const statusText = snapshot.processingStatus === "failed"
    ? "询单 Worker 处理失败，请稍后重试"
    : snapshot.processingStatus === "completed"
      ? "询单 Worker 已完成处理"
      : "已进入独立演示处理队列，询单 Worker 正在处理";
  return <aside className={`dc-processing ${snapshot.processingStatus}`} role="status">
    <div><strong>{statusText}</strong><span>演示数据不会触发真实报价外发或生产放行</span></div>
    {snapshot.linkedInquiryId && <small>询单 {snapshot.linkedInquiryId}</small>}
  </aside>;
}

export function DemoChat({ gateway, initialSession }: { gateway: DemoGateway; initialSession?: DemoClientSession }) {
  const [session, setSession] = useState<DemoClientSession | null>(initialSession ?? null);
  const [draft, setDraft] = useState("");
  const [files, setFiles] = useState<PendingDrawing[]>([]);
  const [busy, setBusy] = useState(initialSession ? false : true);
  const [busyStage, setBusyStage] = useState("");
  const [error, setError] = useState("");
  const [hasRecoverablePending, setHasRecoverablePending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const pendingSendRef = useRef<PendingDemoSend | null>(null);
  const restoredPendingRef = useRef(false);
  const customerMessages = useMemo(() => session?.snapshot.messages.filter((message) => message.sender === "customer").length ?? 0, [session]);
  const pollingToken = session?.token;
  const processingStatus = session?.snapshot.processingStatus;
  const activeSessionId = session?.snapshot.sessionId;

  const remember = (next: DemoClientSession) => {
    setSession(next);
    if (typeof sessionStorage !== "undefined") sessionStorage.setItem("factory-rfq-demo-token", next.token);
  };
  const rememberPending = (pending: PendingDemoSend) => {
    pendingSendRef.current = pending;
    setHasRecoverablePending(true);
    if (session && typeof sessionStorage !== "undefined") {
      savePendingDemoSend(sessionStorage, session.snapshot.sessionId, pending);
    }
  };
  const forgetPending = () => {
    pendingSendRef.current = null;
    restoredPendingRef.current = false;
    setHasRecoverablePending(false);
    if (typeof sessionStorage !== "undefined") clearPendingDemoSend(sessionStorage);
  };
  useEffect(() => {
    if (session) return;
    let active = true;
    const bootstrap = async () => {
      const token = sessionStorage.getItem("factory-rfq-demo-token");
      try {
        const next = token
          ? { token, snapshot: await gateway.loadSession(token) }
          : await gateway.createSession();
        if (active) remember(next);
      } catch {
        sessionStorage.removeItem("factory-rfq-demo-token");
        try {
          const next = await gateway.createSession();
          if (active) remember(next);
        } catch (cause) {
          if (active) setError(cause instanceof Error ? cause.message : "演示会话创建失败");
        }
      } finally {
        if (active) setBusy(false);
      }
    };
    const timer = window.setTimeout(() => { void bootstrap(); }, 0);
    return () => { active = false; window.clearTimeout(timer); };
  // gateway is a stable adapter singleton in production.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!activeSessionId || pendingSendRef.current || typeof sessionStorage === "undefined") return;
    const timer = window.setTimeout(() => {
      if (pendingSendRef.current) return;
      const recovered = loadPendingDemoSend(sessionStorage, activeSessionId);
      if (!recovered) return;
      pendingSendRef.current = recovered;
      restoredPendingRef.current = true;
      setHasRecoverablePending(true);
      setDraft((current) => current || recovered.body);
    }, 0);
    return () => { window.clearTimeout(timer); };
  }, [activeSessionId]);
  useEffect(() => {
    if (!pollingToken || !processingStatus || !["pending", "running"].includes(processingStatus)) return;
    const controller = new AbortController();
    const token = pollingToken;
    void pollPendingDemoSession({
      gateway,
      token,
      signal: controller.signal,
      onSnapshot(snapshot) {
        setSession((current) => current?.token === token ? { token, snapshot } : current);
      },
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : "询单状态刷新失败");
      }
    });
    return () => { controller.abort(); };
  }, [gateway, pollingToken, processingStatus]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [session?.snapshot.messages.length, busy]);

  const reset = async () => {
    if (busy) return;
    setBusy(true); setBusyStage(""); setError("");
    const previous = session;
    sessionStorage.removeItem("factory-rfq-demo-token");
    clearPendingDemoSend(sessionStorage);
    setSession(null);
    try {
      if (previous) {
        try { await gateway.clearSession(previous.token); }
        catch { /* an expired or already-cleared session must not block recovery */ }
      }
      remember(await gateway.createSession());
      forgetPending();
      setDraft(""); setFiles([]);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "重新开始失败"); }
    finally { setBusy(false); setBusyStage(""); }
  };
  const send = async () => {
    if (!session || busy || (!draft.trim() && !files.length && !pendingSendRef.current)) return;
    setBusy(true); setError("");
    let pending = pendingSendRef.current;
    try {
      const previous = pending;
      const reusingRestoredDrawings = Boolean(
        pending && !files.length && pending.attachments.length && restoredPendingRef.current,
      );
      const body = draft.trim() || pending?.body || "请根据我上传的图纸评估这个询盘。";
      const signature = files.length
        ? await drawingFileSignature(files)
        : reusingRestoredDrawings && pending
          ? pending.fileSignature
          : "";
      const reconciled = reconcilePendingDemoSend(
        pending,
        body,
        signature,
        newClientMessageId,
      );
      pending = reconciled.pending;
      if (reconciled.drawingsChanged) {
        if (previous?.attachments.length) {
          await Promise.allSettled(previous.attachments.map((item) => gateway.deleteAttachment(session.token, item.attachmentId)));
        }
        pendingSendRef.current = pending;
        restoredPendingRef.current = false;
        setHasRecoverablePending(false);
        if (typeof sessionStorage !== "undefined") clearPendingDemoSend(sessionStorage);
      } else if (pending !== previous) {
        if (pending.attachments.length) rememberPending(pending);
        else pendingSendRef.current = pending;
      }
      if (files.length && !files.some((item) => item.role === "primary_drawing")) {
        throw new Error("请至少上传一份 PDF 或图片主图；STEP 只能作为配套 3D 模型。");
      }
      if (files.length && !pending.attachments.length) {
        const uploaded: Array<{ attachmentId: string; role: DemoDrawingRole }> = [];
        try {
          setBusyStage("正在校验并归档图纸…");
          for (const drawing of files) uploaded.push({
            attachmentId: (await gateway.uploadAttachment(session.token, drawing.file)).id,
            role: drawing.role,
          });
        } catch (cause) {
          await Promise.allSettled(uploaded.map((item) => gateway.deleteAttachment(session.token, item.attachmentId)));
          forgetPending();
          throw cause;
        }
        pending = { ...pending, attachments: uploaded };
        rememberPending(pending);
      }
      if (pending.attachments.length) {
        setBusyStage("DrawingVisionAgent 正在解析 PDF / OCR / 视觉 / STEP 证据…");
        let queued = pending.drawingAnalysisId
          ? await gateway.loadDrawingAnalysis(session.token, pending.drawingAnalysisId)
          : await gateway.startDrawingAnalysis(session.token, {
              clientAnalysisId: pending.clientAnalysisId,
              attachments: pending.attachments,
            });
        if (queued.status === "failed") {
          queued = await gateway.startDrawingAnalysis(session.token, {
            clientAnalysisId: pending.clientAnalysisId,
            attachments: pending.attachments,
          });
        }
        pending = { ...pending, drawingAnalysisId: queued.id };
        rememberPending(pending);
        const completed = await pollDemoDrawingAnalysis({
          gateway,
          token: session.token,
          analysis: queued,
          onUpdate(next) {
            setBusyStage(next.status === "running"
              ? "DrawingVisionAgent 正在交叉核验图纸证据…"
              : "图纸分析排队中…");
          },
        });
        if (completed.status !== "succeeded") throw new Error("图纸分析失败，请重新提交。");
        pending = { ...pending, drawingAnalysisId: completed.id };
        rememberPending(pending);
      }
      setBusyStage("询单 Agent 正在读取图纸精简报告…");
      const snapshot = await gateway.sendMessage(session.token, {
        body: pending.body,
        attachmentIds: pending.attachments.map((item) => item.attachmentId),
        clientMessageId: pending.clientMessageId,
        drawingAnalysisId: pending.drawingAnalysisId,
      });
      forgetPending();
      remember({ token: session.token, snapshot });
      setDraft(""); setFiles([]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "发送失败，请稍后重试");
    }
    finally { setBusy(false); setBusyStage(""); }
  };
  const evaluate = async (runId: string, verdict: DemoVerdict, note: string) => {
    if (!session || busy) return;
    setBusy(true); setError("");
    try { remember({ token: session.token, snapshot: await gateway.evaluate(session.token, { runId, verdict, note }) }); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "评价保存失败"); }
    finally { setBusy(false); }
  };

  return <main className="demo-chat">
    <style>{CSS}</style>
    <section className="dc-frame">
      <header className="dc-topbar">
        <div className="dc-brand"><i>询</i><div><strong>工厂询单助手</strong><span>Machining RFQ Agent</span></div></div>
        <div className="dc-top-actions"><span><b />演示环境</span><button disabled={busy} onClick={() => { void reset(); }}>重新开始</button></div>
      </header>
      <div className="dc-notice"><strong>你正在模拟客户询盘</strong><span>图纸会发送到已配置的外部视觉模型进行证据核验；页面临时副本 24 小时后清理，归档图纸和验证记录会保留，但不会触发真实报价外发或生产。</span></div>
      <section className="dc-stream" aria-live="polite">
        {session && <ProcessingBanner snapshot={session.snapshot} />}
        {hasRecoverablePending && <aside className="dc-recovery" role="status"><strong>已恢复上次未完成的图纸询盘</strong><span>继续处理会复用已上传附件和同一个 DrawingVisionAgent 任务，不会重复创建。</span></aside>}
        <article className="dc-message agent welcome">
          <header><span>询单 Agent</span><time>现在</time></header>
          <p>你好，请告诉我需要加工什么零件。最好包含材料、数量、公差、表面处理和期望交期；也可以上传测试图纸。</p>
        </article>
        {session?.snapshot.messages.map((message) => <Message key={message.id} message={message} busy={busy} evaluate={evaluate} />)}
        {!customerMessages && <div className="dc-samples"><span>不知道怎么开始？试试这个典型询盘</span><button onClick={() => setDraft(SAMPLE)}>6061-T6 铝合金定位块 · 100 件 · ±0.05 mm · 15 天交付</button></div>}
        {busy && <div className="dc-thinking"><i /><span>{busyStage || (files.length ? "正在准备图纸分析…" : "Agent 正在理解询盘并核对工厂资料…")}</span></div>}
        <div ref={endRef} />
      </section>
      {error && <div className="dc-error" role="alert">{error}<button onClick={() => setError("")}>×</button></div>}
      <footer className="dc-compose">
        {files.length > 0 && <div className="dc-file-queue">{files.map((drawing) => <span key={`${drawing.file.name}:${drawing.file.size}`}><b>{DRAWING_ROLE_LABELS[drawing.role]}</b>{drawing.file.name}{drawing.role === "supplementary_drawing" && <button title="设为主图" onClick={() => setFiles((current) => current.map((item) => item === drawing
          ? { ...item, role: "primary_drawing" }
          : item.role === "primary_drawing" ? { ...item, role: "supplementary_drawing" } : item))}>设为主图</button>}<button aria-label={`移除 ${drawing.file.name}`} onClick={() => setFiles((current) => {
            const remaining = current.filter((item) => item !== drawing);
            return remaining.some((item) => item.role === "primary_drawing") ? remaining : assignDrawingRoles(remaining.map((item) => item.file));
          })}>×</button></span>)}</div>}
        <div>
          <label className="dc-upload"><input aria-label="上传图纸" type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.bmp,.tif,.tiff,.step,.stp,.igs,.iges,.dxf,.dwg,.stl" onChange={(event) => {
            const selected = Array.from(event.target.files ?? []).slice(0, 3);
            if (selected.some((file) => file.size > 20 * 1024 * 1024)) { setError("单个文件不能超过 20 MB"); return; }
            restoredPendingRef.current = false;
            setFiles(assignDrawingRoles(selected)); event.target.value = "";
          }} /><span>＋</span>上传图纸</label>
          <textarea rows={2} value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); } }} placeholder="像客户一样描述询盘，例如：想做 100 个 6061 铝合金定位块…" />
          <button className="dc-send" disabled={busy || !session || (!draft.trim() && !files.length && !hasRecoverablePending)} onClick={() => { void send(); }}>{hasRecoverablePending && !files.length ? "继续处理" : "发送询盘"} <span>↗</span></button>
        </div>
        <small>仅上传脱敏或已获授权的测试图纸 · 每次最多 3 份，单份不超过 20 MB · Enter 发送，Shift + Enter 换行</small>
      </footer>
    </section>
  </main>;
}

const CSS = String.raw`
.demo-chat{--forest:#153c32;--forest2:#0d2a23;--orange:#e2753f;--paper:#f4f1ea;--surface:#fffefb;--ink:#18241f;--muted:#718079;--line:#dce3dd;min-height:100vh;padding:clamp(12px,3vw,34px);display:grid;place-items:center;background:radial-gradient(circle at 15% 10%,#2d6754 0,transparent 30%),radial-gradient(circle at 85% 85%,#304c40 0,transparent 25%),var(--forest2);color:var(--ink);font:14px Inter,"PingFang SC","Microsoft YaHei",sans-serif}.demo-chat *{box-sizing:border-box}.demo-chat button,.demo-chat textarea,.demo-chat input{font:inherit}.demo-chat button{cursor:pointer}.demo-chat button:disabled{cursor:not-allowed;opacity:.52}.dc-frame{width:min(980px,100%);height:min(900px,calc(100vh - clamp(24px,6vw,68px)));min-height:640px;display:grid;grid-template-rows:auto auto minmax(0,1fr) auto;border:1px solid #ffffff24;border-radius:22px;background:var(--paper);box-shadow:0 28px 90px #07181288;overflow:hidden}.dc-topbar{min-height:76px;padding:14px 18px;display:flex;align-items:center;justify-content:space-between;gap:18px;color:#fff;background:linear-gradient(110deg,var(--forest),#1c4c3e)}.dc-brand{display:flex;align-items:center;gap:11px}.dc-brand>i{width:40px;height:40px;display:grid;place-items:center;border-radius:12px;background:var(--orange);box-shadow:0 8px 25px #e2753f44;font-style:normal;font-weight:900}.dc-brand strong,.dc-brand span{display:block}.dc-brand strong{font-size:16px;letter-spacing:.04em}.dc-brand span{margin-top:3px;color:#adc3ba;font-size:8px;letter-spacing:.16em;text-transform:uppercase}.dc-top-actions{display:flex;align-items:center;gap:9px}.dc-top-actions>span{display:flex;align-items:center;gap:6px;color:#c7d8d1;font-size:10px}.dc-top-actions>span b{width:7px;height:7px;border-radius:50%;background:#70d69f;box-shadow:0 0 0 4px #70d69f1f}.dc-top-actions button{padding:9px 12px;border:1px solid #ffffff22;border-radius:9px;color:#fff;background:#ffffff0d;font-size:10px}.dc-notice{padding:11px 18px;display:flex;gap:12px;align-items:center;border-bottom:1px solid #ead6c7;color:#70482f;background:#fff2e9;font-size:9px;line-height:1.45}.dc-notice strong{flex:0 0 auto;color:#a34e23}.dc-stream{padding:20px clamp(14px,3vw,28px);overflow-y:auto;scrollbar-color:#aebbb4 transparent}.dc-message{width:min(78%,710px);margin:0 0 15px}.dc-message>header{margin:0 4px 6px;display:flex;gap:12px;align-items:center;color:#829088;font-size:8px}.dc-message>header time{margin-left:auto}.dc-message>p{margin:0;padding:13px 15px;border:1px solid var(--line);border-radius:5px 15px 15px;color:#293730;background:var(--surface);box-shadow:0 4px 15px #19342b0a;line-height:1.7;white-space:pre-wrap}.dc-message.customer{margin-left:auto}.dc-message.customer>header{flex-direction:row-reverse}.dc-message.customer>header time{margin:0 auto 0 0}.dc-message.customer>p{border-color:#cfe2d9;border-radius:15px 5px 15px;background:#e7f3ed}.dc-message.welcome>p{border-left:3px solid var(--orange)}.dc-summary{margin-top:8px;padding:12px;border:1px solid #d8e3dd;border-radius:12px;background:#fff;box-shadow:0 5px 18px #17352b0a}.dc-summary>div{display:grid;grid-template-columns:92px 1fr;gap:8px;padding:8px 0;border-bottom:1px solid #edf1ee}.dc-summary>div>span,.dc-summary footer>span{color:#75847c;font-size:8px;font-weight:800}.dc-tags{display:flex;gap:5px;flex-wrap:wrap}.dc-tags b{padding:4px 6px;border-radius:5px;color:#256a50;background:#e7f4ee;font-size:8px;font-weight:700}.dc-tags b em{margin-left:5px;color:#173e31;font-style:normal}.dc-tags b.conflict{color:#984338;background:#fbecea}.dc-tags.missing b{color:#86551d;background:#fff1de}.dc-tags.gaps b{color:#765794;background:#f1ecf8}.dc-tags small{color:#95a098;font-size:8px}.dc-summary footer{padding-top:10px;display:flex;align-items:center;justify-content:space-between;gap:12px}.dc-summary footer strong{color:#9c4c26;font-size:9px}.dc-feedback{margin-top:7px;padding:9px 11px;border:1px dashed #cbd7d1;border-radius:10px;background:#ffffffa6}.dc-feedback>span{display:block;margin-bottom:7px;color:#718079;font-size:8px}.dc-feedback>div{display:flex;gap:5px}.dc-feedback button{padding:5px 8px;border:1px solid var(--line);border-radius:6px;color:#5f6f67;background:#fff;font-size:8px}.dc-feedback button.active{border-color:#6ca68f;color:#22664e;background:#e8f4ef}.dc-feedback input{width:100%;margin-top:7px;padding:7px 8px;border:1px solid var(--line);border-radius:6px;background:#fff;font-size:8px}.dc-attachments{margin-top:7px;display:grid;gap:6px}.dc-attachments article{padding:8px 10px;display:flex;align-items:center;gap:9px;border:1px solid #d7e1dc;border-radius:9px;background:#fff}.dc-attachments i{width:32px;height:32px;display:grid;place-items:center;border-radius:7px;color:#526f63;background:#eaf1ed;font-size:7px;font-style:normal;font-weight:900}.dc-attachments strong,.dc-attachments small{display:block}.dc-attachments strong{font-size:8px}.dc-attachments small{margin-top:4px;color:#849189;font-size:7px}.dc-samples{max-width:590px;margin:2px auto 18px;text-align:center}.dc-samples span{display:block;margin-bottom:8px;color:#849087;font-size:8px}.dc-samples button{width:100%;padding:10px 12px;border:1px dashed #9fb5aa;border-radius:10px;color:#315f4d;background:#f7faf8;font-size:9px}.dc-thinking{width:max-content;margin:4px 0 16px;display:flex;gap:9px;align-items:center;color:#68776f;font-size:9px}.dc-thinking i{width:8px;height:8px;border-radius:50%;background:var(--orange);box-shadow:14px 0 #d99a77,28px 0 #e6c5b2;animation:dots 1.1s infinite alternate}.dc-thinking span{margin-left:29px}@keyframes dots{to{opacity:.35;transform:translateY(-2px)}}.dc-error{margin:0 18px 8px;padding:9px 11px;border:1px solid #efc9c3;border-radius:8px;color:#963f35;background:#fff0ee;font-size:9px}.dc-error button{float:right;border:0;background:transparent}.dc-compose{padding:12px 16px 13px;border-top:1px solid #d5ddd8;background:#fff}.dc-compose>div:not(.dc-file-queue){display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:9px;align-items:end}.dc-compose textarea{width:100%;min-height:46px;max-height:120px;padding:10px 12px;resize:none;border:1px solid #cbd6d0;border-radius:11px;color:var(--ink);background:#fbfcfa;line-height:1.5}.dc-upload{height:46px;padding:0 11px;display:flex;align-items:center;gap:6px;border:1px solid #cbd6d0;border-radius:11px;color:#486558;background:#f8faf8;font-size:9px;font-weight:700;cursor:pointer}.dc-upload input{position:absolute;width:1px;height:1px;opacity:0}.dc-upload span{font-size:17px;font-weight:400}.dc-send{height:46px;padding:0 15px;border:0;border-radius:11px;color:#fff;background:linear-gradient(135deg,#22644e,#153f34);box-shadow:0 8px 18px #153f3428;font-size:9px;font-weight:800}.dc-send span{margin-left:5px}.dc-compose>small{display:block;margin-top:7px;color:#8b9690;font-size:7px;text-align:center}.dc-file-queue{margin:0 0 8px;display:flex;gap:6px;flex-wrap:wrap}.dc-file-queue>span{padding:6px 7px;border-radius:6px;color:#49675a;background:#edf4f0;font-size:8px}.dc-file-queue button{margin-left:7px;border:0;color:#809087;background:transparent}.demo-chat button:focus-visible,.demo-chat textarea:focus-visible,.demo-chat input:focus-visible{outline:3px solid #e2753f3d;outline-offset:2px}@media(max-width:650px){.demo-chat{padding:0;place-items:stretch}.dc-frame{height:100vh;min-height:560px;border:0;border-radius:0}.dc-topbar{min-height:68px;padding:12px}.dc-top-actions>span{display:none}.dc-notice{align-items:flex-start;flex-direction:column;gap:3px}.dc-stream{padding:15px 11px}.dc-message{width:91%}.dc-summary>div{grid-template-columns:1fr}.dc-summary>div>span{margin-bottom:2px}.dc-compose{padding:9px}.dc-compose>div:not(.dc-file-queue){grid-template-columns:auto 1fr}.dc-upload{width:45px;padding:0;justify-content:center}.dc-upload{font-size:0}.dc-upload span{font-size:20px}.dc-send{grid-column:2;padding:0 12px;height:36px;justify-self:end}.dc-compose textarea{grid-row:1 / span 2}.dc-compose>small{line-height:1.4}.dc-feedback>div{flex-wrap:wrap}}
.dc-diagnostics{margin-top:7px;border:1px solid #d6dfda;border-radius:10px;color:#526159;background:#f8faf9}.dc-diagnostics>summary{padding:9px 11px;display:flex;align-items:center;gap:8px;cursor:pointer;list-style:none;font-size:8px;font-weight:800}.dc-diagnostics>summary::-webkit-details-marker{display:none}.dc-diagnostics>summary:before{content:"＋";color:#7b8b83}.dc-diagnostics[open]>summary:before{content:"－"}.dc-diagnostics>summary strong{margin-left:auto;color:#267154}.dc-diagnostics.degraded>summary strong{color:#9a641e}.dc-diagnostics.fallback>summary strong{color:#a34737}.dc-diagnostic-grid{padding:0 11px 9px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}.dc-diagnostic-grid span{padding:7px;border-radius:6px;color:#7a8880;background:#fff;font-size:7px}.dc-diagnostic-grid strong{display:block;margin-top:3px;color:#34443c;font-size:8px}.dc-diagnostic-alert{margin:0 11px 9px;padding:7px 8px;display:flex;justify-content:space-between;gap:8px;border-radius:6px;color:#814b32;background:#fff0e8;font-size:7px}.dc-diagnostic-alert strong{font-size:7px}.dc-diagnostic-steps{margin:0 11px 10px;padding:0;list-style:none;border-top:1px solid #e3e9e5}.dc-diagnostic-steps li{padding:6px 0;display:flex;align-items:center;gap:8px;border-bottom:1px solid #e9eeeb;font-size:7px}.dc-diagnostic-steps li small{margin-left:auto;color:#829087;font-size:7px}@media(max-width:650px){.dc-diagnostic-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.dc-diagnostic-alert,.dc-diagnostic-steps li{align-items:flex-start;flex-direction:column}.dc-diagnostic-steps li small{margin-left:0}}
.dc-processing{margin:0 0 16px;padding:11px 13px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid #c5d9cf;border-radius:11px;color:#315f4d;background:#edf6f1}.dc-processing>div{display:flex;align-items:center;gap:9px}.dc-processing strong,.dc-processing span{display:block}.dc-processing strong{font-size:9px}.dc-processing span,.dc-processing small{color:#6d7f76;font-size:7px}.dc-processing.failed{border-color:#ebc7bf;color:#933f34;background:#fff0ed}@media(max-width:650px){.dc-processing,.dc-processing>div{align-items:flex-start;flex-direction:column}}
.dc-drawing-analysis{margin-top:8px;padding:11px;border:1px solid #cddfd6;border-radius:11px;background:#f6fbf8}.dc-drawing-analysis>header{display:flex;align-items:center;justify-content:space-between;gap:10px}.dc-drawing-analysis>header strong{font-size:9px}.dc-drawing-analysis>header span{padding:4px 7px;border-radius:12px;color:#24694f;background:#dff1e8;font-size:7px;font-weight:800}.dc-drawing-analysis.uncertain,.dc-drawing-analysis.conflict{border-color:#ebd2ae;background:#fff9ef}.dc-drawing-analysis.uncertain>header span,.dc-drawing-analysis.conflict>header span{color:#8a591e;background:#f7e8cd}.dc-drawing-analysis.failed,.dc-drawing-analysis.unsupported{border-color:#e8c7c1;background:#fff3f1}.dc-drawing-analysis.failed>header span,.dc-drawing-analysis.unsupported>header span{color:#923f35;background:#f7ded9}.dc-drawing-facts{margin-top:9px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}.dc-drawing-facts article{padding:8px;border:1px solid #dce8e2;border-radius:7px;background:#fff}.dc-drawing-facts small,.dc-drawing-facts b,.dc-drawing-facts em{display:block}.dc-drawing-facts small,.dc-drawing-facts em{color:#74847c;font-size:7px}.dc-drawing-facts b{margin:4px 0;font-size:9px}.dc-drawing-facts em{font-style:normal}.dc-drawing-analysis details{margin-top:8px;font-size:7px}.dc-drawing-analysis ul{margin:6px 0 0;padding-left:18px}.dc-drawing-analysis code{font-size:7px}.dc-file-queue>span>b{margin-right:6px;color:#23684f}.dc-file-queue button[title]{margin-left:7px;color:#24694f;font-weight:800}@media(max-width:650px){.dc-drawing-facts{grid-template-columns:1fr}}
.dc-drawing-analysis ul{padding:0;display:grid;gap:6px;list-style:none}.dc-drawing-analysis li{padding:8px;display:grid;gap:4px;border:1px solid #eadbd3;border-radius:7px;background:#fff}.dc-drawing-analysis li>div{display:flex;align-items:center;justify-content:space-between;gap:8px}.dc-drawing-analysis li strong{color:#8d4938;font-size:7px}.dc-drawing-analysis li span{color:#68776f}.dc-drawing-analysis li code{font-size:7px}.dc-recovery{margin:0 0 14px;padding:10px 12px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid #dfc291;border-radius:9px;color:#80551f;background:#fff7e8}.dc-recovery strong{font-size:8px}.dc-recovery span{font-size:7px}@media(max-width:650px){.dc-recovery{align-items:flex-start;flex-direction:column}}
`;

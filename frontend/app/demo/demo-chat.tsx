"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type {
  DemoClientSession,
  DemoDrawingRole,
  DemoGateway,
  DemoMessage,
} from "./demo-contracts";
import {
  clearPendingDemoSend,
  drawingFileSignature,
  loadPendingDemoSend,
  reconcilePendingDemoSend,
  savePendingDemoSend,
  type PendingDemoSend,
} from "./demo-pending";
import { pollPendingDemoSession } from "./demo-polling";

const SAMPLE = "想询价：6061-T6 铝合金定位块，100 件，CNC 铣削，关键尺寸公差 ±0.05 mm，阳极氧化，希望 15 天内交付。";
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

function Message({ message }: { message: DemoMessage }) {
  return <article className={`dc-message ${message.sender === "customer" ? "customer" : "agent"}`}>
      <header><span>{message.sender === "customer" ? "你 · 模拟客户" : "询单 Agent"}</span><time>{new Date(message.sentAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</time></header>
      <p>{message.body}</p>
    </article>;
}

function newClientMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `demo-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function ProcessingMessage({ snapshot }: { snapshot: DemoClientSession["snapshot"] }) {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    setElapsed(0);
    const timer = window.setInterval(() => setElapsed((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [snapshot.processingStatus]);
  if (snapshot.processingStatus === "idle" || snapshot.processingStatus === "completed") return null;
  if (snapshot.processingStatus === "failed") {
    return <aside className="dc-processing failed" role="status">处理时遇到了一点问题，请稍后重试，或先用文字补充您的加工要求。</aside>;
  }
  const drawingPending = snapshot.messages.some(
    (message) =>
      message.attachments.length > 0
      && message.drawingAnalysis !== null
      && message.drawingAnalysis.status !== "succeeded"
      && message.drawingAnalysis.status !== "failed",
  );
  const statusText = drawingPending
    ? "图纸解析中：文字询盘会先行整理，识别完成后自动补充结论…"
    : "询单 Agent 正在理解询盘…";
  const hint = elapsed >= 10
    ? drawingPending
      ? "仍在处理，图纸解析通常需要 1-2 分钟，你可以先继续补充文字要求。"
      : "仍在处理，请稍候…"
    : "";
  return <aside className={`dc-processing ${snapshot.processingStatus}`} role="status">{statusText}{hint && <small>{hint}</small>}</aside>;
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
        setBusyStage("正在读取图纸中的加工要求…");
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
      }
      setBusyStage(pending.attachments.length
        ? "图纸已收到，我会继续整理询盘信息…"
        : "询单 Agent 正在理解询盘…");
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

  return <main className="demo-chat">
    <style>{CSS}</style>
    <section className="dc-frame">
      <header className="dc-topbar">
        <div className="dc-brand"><i>询</i><div><strong>工厂询单助手</strong><span>Machining RFQ Agent</span></div></div>
        <div className="dc-top-actions"><span><b />演示环境</span><button disabled={busy} onClick={() => { void reset(); }}>重新开始</button></div>
      </header>
      <div className="dc-notice"><strong>你正在模拟客户询盘</strong><span>图纸会通过自动识别服务处理；页面临时副本 24 小时后清理，归档图纸和验证记录会保留，但不会触发真实报价外发或生产。</span></div>
      <section className="dc-stream" aria-live="polite">
        {session && <ProcessingMessage snapshot={session.snapshot} />}
        {hasRecoverablePending && <aside className="dc-recovery" role="status"><strong>已恢复上次未完成的图纸询盘</strong><span>点击继续处理即可接着上次的进度，不会重复上传。</span></aside>}
        <article className="dc-message agent welcome">
          <header><span>询单 Agent</span><time>现在</time></header>
          <p>你好，请告诉我需要加工什么零件。最好包含材料、数量、公差、表面处理和期望交期；也可以上传测试图纸。</p>
        </article>
        {session?.snapshot.messages.map((message) => <Message key={message.id} message={message} />)}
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
/* ================= 设计令牌与框架 ================= */
.demo-chat{
  --forest:#153c32;--forest2:#0d2a23;--orange:#e2753f;
  --paper:#f5f2ec;--surface:#fffefb;
  --ink:#18241f;--muted:#6c7b73;--line:#dce3dd;
  min-height:100vh;padding:clamp(12px,3vw,34px);display:grid;place-items:center;
  background:radial-gradient(circle at 15% 10%,#2d6754 0,transparent 30%),radial-gradient(circle at 85% 85%,#304c40 0,transparent 25%),var(--forest2);
  color:var(--ink);font:14px/1.6 Inter,"PingFang SC","Microsoft YaHei",sans-serif;
}
.demo-chat *{box-sizing:border-box}
.demo-chat button,.demo-chat textarea,.demo-chat input{font:inherit}
.demo-chat button{cursor:pointer}
.demo-chat button:disabled{cursor:not-allowed;opacity:.55}
.demo-chat button:focus-visible,.demo-chat textarea:focus-visible,.demo-chat input:focus-visible{outline:3px solid rgba(226,117,63,.28);outline-offset:2px}
.dc-frame{width:min(1000px,100%);height:min(920px,calc(100vh - clamp(24px,6vw,68px)));min-height:640px;display:grid;grid-template-rows:auto auto minmax(0,1fr) auto;border:1px solid rgba(255,255,255,.16);border-radius:22px;background:var(--paper);box-shadow:0 28px 90px rgba(7,24,18,.55);overflow:hidden}

/* ================= 顶栏与公告 ================= */
.dc-topbar{min-height:76px;padding:14px 20px;display:flex;align-items:center;justify-content:space-between;gap:18px;color:#fff;background:linear-gradient(110deg,var(--forest),#1c4c3e)}
.dc-brand{display:flex;align-items:center;gap:12px}
.dc-brand>i{width:42px;height:42px;display:grid;place-items:center;border-radius:12px;background:var(--orange);box-shadow:0 8px 25px rgba(226,117,63,.28);font-style:normal;font-weight:900;font-size:17px}
.dc-brand strong,.dc-brand span{display:block}
.dc-brand strong{font-size:16px;letter-spacing:.04em}
.dc-brand span{margin-top:3px;color:#adc3ba;font-size:10px;letter-spacing:.18em;text-transform:uppercase}
.dc-top-actions{display:flex;align-items:center;gap:10px}
.dc-top-actions>span{display:flex;align-items:center;gap:7px;color:#c7d8d1;font-size:11.5px}
.dc-top-actions>span b{width:7px;height:7px;border-radius:50%;background:#70d69f;box-shadow:0 0 0 4px rgba(112,214,159,.12)}
.dc-top-actions button{padding:9px 13px;border:1px solid rgba(255,255,255,.14);border-radius:9px;color:#fff;background:rgba(255,255,255,.06);font-size:11.5px;font-weight:600;transition:background .15s}
.dc-top-actions button:hover{background:rgba(255,255,255,.12)}
.dc-notice{padding:12px 20px;display:flex;gap:12px;align-items:center;border-bottom:1px solid #ead6c7;color:#70482f;background:#fff2e9;font-size:11.5px;line-height:1.55}
.dc-notice strong{flex:0 0 auto;color:#a34e23}

/* ================= 消息流 ================= */
.dc-stream{padding:22px clamp(14px,3vw,30px);overflow-y:auto;scrollbar-color:#aebbb4 transparent}
.dc-message{width:min(78%,710px);margin:0 0 16px}
.dc-message>header{margin:0 4px 7px;display:flex;gap:12px;align-items:center;color:#829088;font-size:11px}
.dc-message>header time{margin-left:auto}
.dc-message>p{margin:0;padding:13px 16px;border:1px solid var(--line);border-radius:5px 16px 16px 16px;color:#293730;background:var(--surface);box-shadow:0 4px 15px rgba(25,52,43,.04);font-size:14px;line-height:1.75;white-space:pre-wrap}
.dc-message.customer{margin-left:auto}
.dc-message.customer>header{flex-direction:row-reverse}
.dc-message.customer>header time{margin:0 auto 0 0}
.dc-message.customer>p{border-color:#cfe2d9;border-radius:16px 5px 16px 16px;background:#e7f3ed}
.dc-message.welcome>p{border-left:3px solid var(--orange)}
.dc-processing{width:max-content;margin:4px 0 16px;padding:9px 12px;border:1px solid #d8e3dd;border-radius:9px;color:#68776f;background:#f6faf8;font-size:11.5px}
.dc-processing small{display:block;margin-top:4px;color:#8b9690;font-size:10.5px}
.dc-processing.failed{color:#963f35;border-color:#efc9c3;background:#fff3f1}
.dc-recovery{margin:0 0 14px;padding:11px 13px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid #dfc291;border-radius:10px;color:#80551f;background:#fff7e8}
.dc-recovery strong{font-size:11.5px}
.dc-recovery span{font-size:10.5px}
.dc-samples{max-width:600px;margin:2px auto 18px;text-align:center}
.dc-samples span{display:block;margin-bottom:9px;color:#849087;font-size:11.5px}
.dc-samples button{width:100%;padding:12px 14px;border:1.5px dashed #9fb5aa;border-radius:11px;color:#315f4d;background:#f7faf8;font-size:12.5px;transition:border-color .15s,background .15s}
.dc-samples button:hover{border-color:#6f9c8b;background:#eef6f2}
.dc-thinking{width:max-content;margin:4px 0 16px;display:flex;gap:9px;align-items:center;color:#68776f;font-size:11.5px}
.dc-thinking i{width:8px;height:8px;border-radius:50%;background:var(--orange);box-shadow:14px 0 #d99a77,28px 0 #e6c5b2;animation:dots 1.1s infinite alternate}
.dc-thinking span{margin-left:29px}
@keyframes dots{to{opacity:.35;transform:translateY(-2px)}}
.dc-error{margin:0 18px 10px;padding:10px 12px;border:1px solid #efc9c3;border-radius:9px;color:#963f35;background:#fff0ee;font-size:12px}
.dc-error button{float:right;border:0;color:inherit;background:transparent}

/* ================= 询盘摘要与反馈（预留面板） ================= */
.dc-summary{margin-top:9px;padding:13px;border:1px solid #d8e3dd;border-radius:12px;background:#fff;box-shadow:0 5px 18px rgba(23,53,43,.04)}
.dc-summary>div{display:grid;grid-template-columns:96px 1fr;gap:9px;padding:9px 0;border-bottom:1px solid #edf1ee}
.dc-summary>div>span,.dc-summary footer>span{color:#75847c;font-size:11px;font-weight:700}
.dc-tags{display:flex;gap:5px;flex-wrap:wrap}
.dc-tags b{padding:4px 7px;border-radius:6px;color:#256a50;background:#e7f4ee;font-size:11px;font-weight:700}
.dc-tags b em{margin-left:5px;color:#173e31;font-style:normal}
.dc-tags b.conflict{color:#984338;background:#fbecea}
.dc-tags.missing b{color:#86551d;background:#fff1de}
.dc-tags.gaps b{color:#765794;background:#f1ecf8}
.dc-tags small{color:#95a098;font-size:10.5px}
.dc-summary footer{padding-top:11px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.dc-summary footer strong{color:#9c4c26;font-size:11.5px}
.dc-feedback{margin-top:8px;padding:10px 12px;border:1px dashed #cbd7d1;border-radius:10px;background:rgba(255,255,255,.65)}
.dc-feedback>span{display:block;margin-bottom:8px;color:#718079;font-size:11px}
.dc-feedback>div{display:flex;gap:6px}
.dc-feedback button{padding:6px 10px;border:1px solid var(--line);border-radius:7px;color:#5f6f67;background:#fff;font-size:11px;font-weight:600}
.dc-feedback button.active{border-color:#6ca68f;color:#22664e;background:#e8f4ef}
.dc-feedback input{width:100%;margin-top:8px;padding:8px 9px;border:1px solid var(--line);border-radius:7px;background:#fff;font-size:11.5px}
.dc-attachments{margin-top:8px;display:grid;gap:7px}
.dc-attachments article{padding:9px 11px;display:flex;align-items:center;gap:10px;border:1px solid #d7e1dc;border-radius:10px;background:#fff}
.dc-attachments i{width:34px;height:34px;display:grid;place-items:center;border-radius:8px;color:#526f63;background:#eaf1ed;font-size:10px;font-style:normal;font-weight:900}
.dc-attachments strong,.dc-attachments small{display:block}
.dc-attachments strong{font-size:11.5px}
.dc-attachments small{margin-top:4px;color:#849189;font-size:10.5px}
.dc-diagnostics{margin-top:8px;border:1px solid #d6dfda;border-radius:10px;color:#526159;background:#f8faf9}
.dc-diagnostics>summary{padding:10px 12px;display:flex;align-items:center;gap:8px;cursor:pointer;list-style:none;font-size:11px;font-weight:700}
.dc-diagnostics>summary::-webkit-details-marker{display:none}
.dc-diagnostics>summary:before{content:"＋";color:#7b8b83}
.dc-diagnostics[open]>summary:before{content:"－"}
.dc-diagnostics>summary strong{margin-left:auto;color:#267154}
.dc-diagnostics.degraded>summary strong{color:#9a641e}
.dc-diagnostics.fallback>summary strong{color:#a34737}
.dc-diagnostic-grid{padding:0 12px 10px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px}
.dc-diagnostic-grid span{padding:8px;border-radius:7px;color:#7a8880;background:#fff;font-size:10.5px}
.dc-diagnostic-grid strong{display:block;margin-top:3px;color:#34443c;font-size:11px}
.dc-diagnostic-alert{margin:0 12px 10px;padding:8px 9px;display:flex;justify-content:space-between;gap:8px;border-radius:7px;color:#814b32;background:#fff0e8;font-size:10.5px}
.dc-diagnostic-alert strong{font-size:10.5px}
.dc-diagnostic-steps{margin:0 12px 11px;padding:0;list-style:none;border-top:1px solid #e3e9e5}
.dc-diagnostic-steps li{padding:7px 0;display:flex;align-items:center;gap:8px;border-bottom:1px solid #e9eeeb;font-size:10.5px}
.dc-diagnostic-steps li small{margin-left:auto;color:#829087;font-size:10.5px}

/* ================= 底部输入区 ================= */
.dc-compose{padding:13px 16px 14px;border-top:1px solid #d5ddd8;background:#fff}
.dc-compose>div:not(.dc-file-queue){display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:9px;align-items:end}
.dc-compose textarea{width:100%;min-height:48px;max-height:120px;padding:12px 13px;resize:none;border:1px solid #cbd6d0;border-radius:12px;color:var(--ink);background:#fbfcfa;font-size:13.5px;line-height:1.5;transition:border-color .15s,box-shadow .15s}
.dc-compose textarea:focus{border-color:#22644e;box-shadow:0 0 0 3px rgba(34,100,78,.12);outline:none}
.dc-upload{height:48px;padding:0 13px;display:flex;align-items:center;gap:7px;border:1px solid #cbd6d0;border-radius:12px;color:#486558;background:#f8faf8;font-size:12px;font-weight:700;cursor:pointer;transition:border-color .15s,background .15s}
.dc-upload:hover{border-color:#8fb3a4;background:#eff6f2}
.dc-upload input{position:absolute;width:1px;height:1px;opacity:0}
.dc-upload span{font-size:18px;font-weight:400}
.dc-send{height:48px;padding:0 18px;border:0;border-radius:12px;color:#fff;background:linear-gradient(135deg,#22644e,#153f34);box-shadow:0 8px 18px rgba(21,63,52,.16);font-size:12.5px;font-weight:800;letter-spacing:.02em;transition:box-shadow .15s,transform .1s}
.dc-send:hover:not(:disabled){box-shadow:0 10px 22px rgba(21,63,52,.24)}
.dc-send:active:not(:disabled){transform:translateY(1px)}
.dc-send span{margin-left:6px}
.dc-compose>small{display:block;margin-top:8px;color:#8b9690;font-size:10.5px;text-align:center}
.dc-file-queue{margin:0 0 9px;display:flex;gap:7px;flex-wrap:wrap}
.dc-file-queue>span{padding:7px 9px;border-radius:7px;color:#49675a;background:#edf4f0;font-size:11px}
.dc-file-queue>span>b{margin-right:6px;color:#23684f}
.dc-file-queue button{margin-left:8px;border:0;color:#809087;background:transparent;font-size:12px}
.dc-file-queue button:hover{color:#963f35}
.dc-file-queue button[title]{color:#24694f;font-weight:800}

/* ================= 响应式 ================= */
@media(max-width:650px){
  .demo-chat{padding:0;place-items:stretch}
  .dc-frame{height:100vh;min-height:560px;border:0;border-radius:0}
  .dc-topbar{min-height:68px;padding:12px 14px}
  .dc-top-actions>span{display:none}
  .dc-notice{align-items:flex-start;flex-direction:column;gap:4px}
  .dc-stream{padding:16px 12px}
  .dc-message{width:92%}
  .dc-summary>div{grid-template-columns:1fr}
  .dc-summary>div>span{margin-bottom:2px}
  .dc-compose{padding:10px}
  .dc-compose>div:not(.dc-file-queue){grid-template-columns:auto 1fr}
  .dc-upload{width:46px;padding:0;justify-content:center;font-size:0}
  .dc-upload span{font-size:20px}
  .dc-send{grid-column:2;padding:0 14px;height:40px;justify-self:end}
  .dc-compose textarea{grid-row:1 / span 2}
  .dc-compose>small{line-height:1.5}
  .dc-feedback>div{flex-wrap:wrap}
  .dc-diagnostic-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .dc-diagnostic-alert,.dc-diagnostic-steps li{align-items:flex-start;flex-direction:column}
  .dc-diagnostic-steps li small{margin-left:0}
  .dc-recovery{align-items:flex-start;flex-direction:column}
}
`;

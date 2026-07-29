"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import type {
  ModelOperation,
  TokenUsageSummary,
  UsageGateway,
  UsageTotals,
} from "./usage-contracts";

const SESSION_KEY = "factory-rfq-owner-usage-token";
const OPERATION_LABELS: Record<ModelOperation, string> = {
  inquiry_text: "询盘文字",
  drawing_vision: "图纸视觉",
  part_summary: "零件摘要",
  professional_reasoning: "专业推理",
};

function number(value: number): string {
  return new Intl.NumberFormat("zh-CN").format(value);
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

function accounted(value: number, unknownCalls: number): string {
  if (unknownCalls === 0) return number(value);
  if (value === 0) return `未知（${unknownCalls} 次）`;
  return `${number(value)}+（${unknownCalls} 次未知）`;
}

function Totals({ value }: { value: UsageTotals }) {
  return <section className="ud-metrics">
    <article><span>总 Token</span><strong>{accounted(value.totalTokens, value.unknownUsageCalls)}</strong><small>{value.callCount} 次调用 · {value.failedCalls} 次失败</small></article>
    <article><span>输入 Token</span><strong>{accounted(value.inputTokens, value.unknownInputCalls)}</strong><small>缓存命中 {accounted(value.cachedInputTokens, value.unknownCachedInputCalls)}</small></article>
    <article><span>输出 Token</span><strong>{accounted(value.outputTokens, value.unknownOutputCalls)}</strong><small>思考 {accounted(value.reasoningTokens, value.unknownReasoningCalls)}</small></article>
    <article><span>图像输入</span><strong>{accounted(value.imageTokens, value.unknownImageCalls)}</strong><small>已包含在输入 Token 内</small></article>
  </section>;
}

export function UsageSummaryView({ summary }: { summary: TokenUsageSummary }) {
  const maxDaily = Math.max(1, ...summary.daily.map((item) => item.totals.totalTokens));
  return <>
    <div className="ud-accounting-note"><strong>统计口径</strong><span>图像 Token 已包含在输入 Token 内，不会重复相加。供应商没有返回 usage 的调用单独标记为未知。</span></div>
    <Totals value={summary.totals} />
    <section className="ud-grid">
      <article className="ud-panel"><header><div><span>按业务模块</span><h2>Agent 用量构成</h2></div><b>{summary.totals.unknownUsageCalls} 次供应商未返回用量</b></header><div className="ud-operation-list">
        {summary.byOperation.length === 0 ? <p className="ud-empty">当前时间范围没有模型调用。</p> : summary.byOperation.map((item) => <div key={item.operation}><i>{item.operation === "drawing_vision" ? "视" : item.operation === "inquiry_text" ? "询" : "知"}</i><span><strong>{OPERATION_LABELS[item.operation]}</strong><small>{item.totals.callCount} 次 · 输入 {accounted(item.totals.inputTokens, item.totals.unknownInputCalls)} · 输出 {accounted(item.totals.outputTokens, item.totals.unknownOutputCalls)}</small></span><b>{accounted(item.totals.totalTokens, item.totals.unknownUsageCalls)}</b></div>)}
      </div></article>
      <article className="ud-panel"><header><div><span>按日期</span><h2>每日 Token</h2></div><b>近 {summary.windowDays} 天</b></header><div className="ud-bars">
        {summary.daily.length === 0 ? <p className="ud-empty">还没有每日用量。</p> : summary.daily.map((item) => <div key={item.day}><span>{item.day.slice(5)}</span><i><b style={{ width: `${Math.max(2, item.totals.totalTokens / maxDaily * 100)}%` }} /></i><strong>{accounted(item.totals.totalTokens, item.totals.unknownUsageCalls)}</strong></div>)}
      </div></article>
    </section>
    <section className="ud-panel ud-models"><header><div><span>按供应商与模型</span><h2>模型汇总</h2></div></header><div className="ud-table"><table><thead><tr><th>模型</th><th>调用</th><th>文字输入</th><th>图像输入</th><th>缓存命中</th><th>输出</th><th>总量</th></tr></thead><tbody>{summary.byModel.map((item) => <tr key={`${item.provider}:${item.modelId}`}><td><strong>{item.modelId}</strong><span>{item.provider}</span></td><td>{item.totals.callCount}</td><td>{accounted(item.totals.textInputTokens, item.totals.unknownTextInputCalls)}</td><td>{accounted(item.totals.imageTokens, item.totals.unknownImageCalls)}</td><td>{accounted(item.totals.cachedInputTokens, item.totals.unknownCachedInputCalls)}</td><td>{accounted(item.totals.outputTokens, item.totals.unknownOutputCalls)}</td><td><b>{accounted(item.totals.totalTokens, item.totals.unknownUsageCalls)}</b></td></tr>)}</tbody></table></div></section>
    <section className="ud-panel ud-recent"><header><div><span>审计明细</span><h2>最近模型调用</h2></div><b>只显示用量元数据，不保存提示词、图纸或回答正文</b></header><div className="ud-table"><table><thead><tr><th>时间 / 模块</th><th>模型</th><th>输入</th><th>图像</th><th>缓存</th><th>输出</th><th>总量</th><th>状态</th></tr></thead><tbody>{summary.recentCalls.map((call) => <tr key={call.id}><td><strong>{dateTime(call.occurredAt)}</strong><span>{OPERATION_LABELS[call.operation]} · {call.correlationRef ?? "未关联业务记录"}</span></td><td><strong>{call.modelId}</strong><span>{call.provider}</span></td><td>{call.inputTokens === null ? "未知" : number(call.inputTokens)}</td><td>{call.imageTokens === null ? "未知" : number(call.imageTokens)}</td><td>{call.cachedInputTokens === null ? "未知" : number(call.cachedInputTokens)}</td><td>{call.outputTokens === null ? "未知" : number(call.outputTokens)}</td><td><b>{call.totalTokens === null ? "未知" : number(call.totalTokens)}</b></td><td><em className={call.status}>{call.status === "succeeded" ? "成功" : "失败"}</em></td></tr>)}</tbody></table></div></section>
  </>;
}

export function UsageDashboard({ gateway }: { gateway: UsageGateway }) {
  const [token, setToken] = useState("");
  const [password, setPassword] = useState("");
  const [days, setDays] = useState(7);
  const [summary, setSummary] = useState<TokenUsageSummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = async (nextToken: string, nextDays: number) => {
    setBusy(true); setError("");
    try { setSummary(await gateway.summary(nextToken, nextDays)); }
    catch (cause) {
      setError(cause instanceof Error ? cause.message : "用量统计加载失败。");
      if (cause instanceof Error && "status" in cause && cause.status === 401) {
        sessionStorage.removeItem(SESSION_KEY); setToken("");
      }
    } finally { setBusy(false); }
  };

  useEffect(() => {
    const stored = sessionStorage.getItem(SESSION_KEY);
    if (!stored) return;
    queueMicrotask(() => {
      setToken(stored);
      void load(stored, days);
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const login = async (event: FormEvent) => {
    event.preventDefault(); setBusy(true); setError("");
    try {
      const next = await gateway.login(password);
      sessionStorage.setItem(SESSION_KEY, next); setToken(next); setPassword("");
      await load(next, days);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "老板登录失败。"); setBusy(false); }
  };

  if (!token) return <div className="usage-dashboard"><style>{USAGE_DASHBOARD_CSS}</style><main className="ud-login"><form onSubmit={login}><div className="ud-mark">量</div><span>FACTORY RFQ · OWNER</span><h1>老板登录</h1><p>Token 用量属于内部运营数据，只允许固定老板查看。</p><label>老板访问密码<input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>{error && <div className="ud-error" role="alert">{error}</div>}<button disabled={!password || busy}>{busy ? "正在登录…" : "进入用量后台"}</button><Link href="/">返回询单试运行</Link></form></main></div>;

  const changeRange = (nextDays: number) => { setDays(nextDays); void load(token, nextDays); };
  return <div className="usage-dashboard"><style>{USAGE_DASHBOARD_CSS}</style><aside><Link href="/usage" className="ud-brand"><b>量</b><span><strong>模型用量</strong><small>Token Accounting</small></span></Link><nav><Link href="/knowledge"><i>知</i><span>知识资料<small>上传与审核</small></span></Link><Link className="active" href="/usage"><i>量</i><span>Token 用量<small>模型调用统计</small></span></Link><Link href="/"><i>询</i><span>询单试运行<small>客户链路验证</small></span></Link></nav><button className="ud-logout" onClick={() => { sessionStorage.removeItem(SESSION_KEY); setToken(""); setSummary(null); }}>退出老板会话</button></aside><main className="ud-main"><header><div><span>OWNER OPERATIONS</span><h1>Token 用量统计</h1><p>汇总询盘文字模型与图纸视觉模型的供应商实测用量。</p></div><div className="ud-actions">{[1, 7, 30].map((value) => <button key={value} className={days === value ? "active" : ""} onClick={() => changeRange(value)}>{value === 1 ? "近 1 天" : `近 ${value} 天`}</button>)}<button onClick={() => void load(token, days)} disabled={busy}>{busy ? "刷新中…" : "刷新"}</button></div></header><div className="ud-content">{error && <div className="ud-error" role="alert">{error}</div>}{summary ? <UsageSummaryView summary={summary} /> : <div className="ud-loading">正在读取追加式用量记录……</div>}</div></main></div>;
}

export const USAGE_DASHBOARD_CSS = String.raw`
/* ================= 设计令牌与骨架 ================= */
.usage-dashboard{
  --green:#1d6b4f;--green-strong:#155a41;--green-soft:#e9f4ef;
  --ink:#1b2521;--muted:#5c6c65;--faint:#8a9791;
  --line:#dfe7e2;--line-strong:#c9d6d0;
  --shadow:0 1px 2px rgba(18,32,27,.05),0 8px 24px rgba(18,32,27,.06);
  min-height:100vh;color:var(--ink);background:#edf1ef;
  font:13px/1.55 Inter,"PingFang SC","Microsoft YaHei",sans-serif;
}
.usage-dashboard *{box-sizing:border-box}
.usage-dashboard button,.usage-dashboard input{font:inherit}
.usage-dashboard button{cursor:pointer}
.usage-dashboard button:disabled{cursor:not-allowed;opacity:.55}
.usage-dashboard :focus-visible{outline:2px solid rgba(29,107,79,.45);outline-offset:2px}

/* ================= 独立页侧边栏 ================= */
.usage-dashboard aside{position:fixed;inset:0 auto 0 0;width:236px;padding:22px 14px;display:flex;flex-direction:column;color:#e7f2ed;background:linear-gradient(168deg,#153f33 0%,#0e2c24 72%)}
.ud-brand{display:flex;align-items:center;gap:11px;margin:0 8px 26px;color:inherit;text-decoration:none}
.ud-brand>b,.ud-mark{display:grid;width:40px;height:40px;place-items:center;border-radius:11px;color:#fff;background:linear-gradient(135deg,#2f8d69,#1d6b4f);box-shadow:0 5px 16px rgba(0,0,0,.28);font-size:16px;font-weight:800}
.ud-brand strong,.ud-brand small{display:block}
.ud-brand strong{font-size:14px;letter-spacing:.02em}
.ud-brand small{margin-top:3px;color:#8faba1;font-size:10.5px}
.usage-dashboard nav{display:grid;gap:4px}
.usage-dashboard nav a{display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid transparent;border-radius:9px;color:#cbded6;text-decoration:none;font-size:13px;transition:background .15s,color .15s}
.usage-dashboard nav a:hover{background:rgba(255,255,255,.06);color:#fff}
.usage-dashboard nav a.active{border-color:rgba(255,255,255,.1);background:rgba(255,255,255,.1);color:#fff;box-shadow:inset 3px 0 #4cc294}
.usage-dashboard nav i{display:grid;width:28px;height:28px;place-items:center;border-radius:8px;background:rgba(255,255,255,.08);font-style:normal;font-size:11px;font-weight:800}
.usage-dashboard nav span,.usage-dashboard nav small{display:block}
.usage-dashboard nav span{font-size:12.5px;font-weight:600}
.usage-dashboard nav small{margin-top:3px;color:#8faba1;font-size:10.5px;font-weight:400}
.ud-logout{margin-top:auto;padding:11px;border:1px solid rgba(255,255,255,.12);border-radius:9px;color:#cfe0da;background:rgba(255,255,255,.05);font-size:11.5px;transition:background .15s}
.ud-logout:hover{background:rgba(255,255,255,.1)}

/* ================= 主区头部 ================= */
.ud-main{min-height:100vh;margin-left:236px}
.ud-main>header{min-height:96px;padding:20px 28px;display:flex;align-items:center;justify-content:space-between;gap:20px;border-bottom:1px solid var(--line);background:rgba(255,255,255,.86)}
.ud-main>header span,.ud-panel header span{color:var(--green);font-size:10.5px;font-weight:800;letter-spacing:.1em}
.ud-main h1{margin:5px 0 4px;font-size:22px;font-weight:700}
.ud-main>header p{margin:0;color:var(--muted);font-size:12px}
.ud-content{padding:22px 26px 48px;display:grid;gap:14px}
.ud-actions{display:flex;gap:7px}
.ud-actions button{padding:8px 13px;border:1px solid var(--line-strong);border-radius:8px;color:var(--muted);background:#fff;font-size:12px;font-weight:600;transition:color .15s,border-color .15s,background .15s}
.ud-actions button:hover{color:var(--ink)}
.ud-actions button.active{color:#fff;border-color:var(--green);background:var(--green)}

/* ================= 指标卡 ================= */
.ud-accounting-note{display:flex;gap:10px;align-items:baseline;padding:11px 14px;border:1px solid #b7d6c8;border-left-width:3px;border-radius:9px;color:#1e6a4c;background:#eef8f2;font-size:12px}
.ud-accounting-note span{color:var(--muted)}
.ud-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.ud-metrics article{padding:14px 16px;border:1px solid var(--line);border-radius:10px;background:#fff;box-shadow:var(--shadow)}
.ud-metrics span{color:var(--muted);font-size:11px;font-weight:600;letter-spacing:.04em}
.ud-metrics strong{display:block;margin-top:6px;font-size:20px;font-weight:700;font-variant-numeric:tabular-nums}
.ud-metrics small{display:block;margin-top:4px;color:var(--faint);font-size:11px}

/* ================= 面板与列表 ================= */
.ud-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
.ud-panel{min-width:0;border:1px solid var(--line);border-radius:12px;background:#fff;box-shadow:var(--shadow);overflow:hidden}
.ud-panel>header{padding:14px 18px;display:flex;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line)}
.ud-panel h2{margin:4px 0 0;font-size:15px;font-weight:700}
.ud-panel>header>b{color:var(--faint);font-size:11px;font-weight:600}
.ud-operation-list{padding:8px 12px}
.ud-operation-list>div{display:flex;align-items:center;gap:11px;padding:10px 6px;border-bottom:1px solid #eef2ef}
.ud-operation-list>div:last-child{border-bottom:0}
.ud-operation-list i{display:grid;flex:0 0 auto;width:32px;height:32px;place-items:center;border-radius:8px;color:var(--green);background:var(--green-soft);font-style:normal;font-size:12px;font-weight:800}
.ud-operation-list span{flex:1;min-width:0}
.ud-operation-list strong,.ud-operation-list small{display:block}
.ud-operation-list strong{font-size:12.5px}
.ud-operation-list small{margin-top:3px;color:var(--faint);font-size:11px}
.ud-operation-list>b{font-size:13px;font-variant-numeric:tabular-nums}
.ud-empty{margin:0;padding:22px;color:var(--faint);font-size:12px;text-align:center}
.ud-bars{padding:12px 16px;display:grid;gap:8px}
.ud-bars>div{display:grid;grid-template-columns:44px 1fr auto;gap:10px;align-items:center}
.ud-bars span{color:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.ud-bars i{height:8px;border-radius:99px;background:#e6ece9;overflow:hidden}
.ud-bars i b{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#2f8d69,#1d6b4f)}
.ud-bars strong{font-size:11.5px;font-variant-numeric:tabular-nums}

/* ================= 表格 ================= */
.ud-table{overflow-x:auto}
.ud-table table{width:100%;border-collapse:collapse;font-size:12px}
.ud-table th{padding:10px 14px;color:var(--muted);background:#f5f8f6;border-bottom:1px solid var(--line);font-size:10.5px;font-weight:700;letter-spacing:.05em;text-align:left;white-space:nowrap}
.ud-table td{padding:10px 14px;border-bottom:1px solid #eef2ef;vertical-align:top;font-variant-numeric:tabular-nums}
.ud-table tbody tr:last-child td{border-bottom:0}
.ud-table tbody tr:hover td{background:#f8fbf9}
.ud-table td strong,.ud-table td span{display:block}
.ud-table td span{margin-top:2px;color:var(--faint);font-size:10.5px}
.ud-table td b{font-variant-numeric:tabular-nums}
.ud-table em{display:inline-block;padding:2px 8px;border-radius:999px;font-size:10.5px;font-weight:700;font-style:normal}
.ud-table em.succeeded{color:#1c7a4e;background:#e9f6ef}
.ud-table em.failed{color:#ae382d;background:#fdecea}

/* ================= 状态与登录 ================= */
.ud-error{padding:11px 14px;border:1px solid #eec7c2;border-left-width:3px;border-radius:9px;color:#a93a30;background:#fdecea;font-size:12px}
.ud-loading{padding:40px;border:1px dashed var(--line-strong);border-radius:12px;color:var(--faint);background:#fff;font-size:12.5px;text-align:center}
.ud-login{min-height:100vh;display:grid;place-items:center;padding:20px;background:radial-gradient(circle at 18% 12%,#dcebe3 0,transparent 45%),radial-gradient(circle at 82% 88%,#d2e4db 0,transparent 42%),#edf2ef}
.ud-login form{width:min(400px,100%);padding:34px 30px;border:1px solid var(--line);border-radius:16px;background:#fff;box-shadow:0 24px 70px rgba(19,44,36,.14)}
.ud-login .ud-mark{width:44px;height:44px;border-radius:12px;font-size:17px}
.ud-login form>span{display:block;margin:16px 0 4px;color:var(--green);font-size:10.5px;font-weight:800;letter-spacing:.14em}
.ud-login h1{margin:5px 0 8px;font-size:21px;font-weight:700}
.ud-login p{margin:0 0 18px;color:var(--muted);font-size:12.5px;line-height:1.7}
.ud-login label{display:grid;gap:7px;color:var(--muted);font-size:12px;font-weight:600}
.ud-login input{padding:11px 12px;border:1px solid var(--line-strong);border-radius:8px;background:#fbfdfc;transition:border-color .15s,box-shadow .15s}
.ud-login input:focus{border-color:var(--green);box-shadow:0 0 0 3px rgba(29,107,79,.14);outline:none}
.ud-login button{width:100%;margin-top:14px;padding:12px;border:0;border-radius:8px;color:#fff;background:var(--green);font-size:13px;font-weight:700;box-shadow:0 4px 12px rgba(21,90,65,.2)}
.ud-login button:hover{background:var(--green-strong)}
.ud-login .ud-error{margin-top:10px}
.ud-login a{display:block;margin-top:12px;color:var(--green);font-size:11.5px;font-weight:700;text-align:center;text-decoration:none}

/* ================= 响应式 ================= */
@media(max-width:1000px){.ud-metrics{grid-template-columns:repeat(2,1fr)}.ud-grid{grid-template-columns:1fr}}
@media(max-width:760px){
  .usage-dashboard aside{display:none}
  .ud-main{margin-left:0}
  .ud-main>header{min-height:0;padding:14px 16px;align-items:flex-start;flex-direction:column}
  .ud-content{padding:12px}
}
`;

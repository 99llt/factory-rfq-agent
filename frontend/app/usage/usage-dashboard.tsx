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
.usage-dashboard{--green:#176049;--ink:#17231f;--muted:#6c7b75;--line:#dce5e1;min-height:100vh;color:var(--ink);background:#f1f5f3;font:14px Inter,"PingFang SC","Microsoft YaHei",sans-serif}.usage-dashboard *{box-sizing:border-box}.usage-dashboard button,.usage-dashboard input{font:inherit}.usage-dashboard aside{position:fixed;inset:0 auto 0 0;width:238px;padding:25px 16px;display:flex;flex-direction:column;color:#ecf6f2;background:linear-gradient(165deg,#173f34,#0d2922)}.ud-brand{display:flex;align-items:center;gap:11px;margin:0 8px 31px;color:inherit;text-decoration:none}.ud-brand>b,.ud-mark{display:grid;width:40px;height:40px;place-items:center;border-radius:11px;color:#fff;background:#2d8063;font-size:17px}.ud-brand strong,.ud-brand small{display:block}.ud-brand small{margin-top:3px;color:#8da79e;font-size:9px}.usage-dashboard nav{display:grid;gap:7px}.usage-dashboard nav a{display:flex;align-items:center;gap:10px;padding:10px;border:1px solid transparent;border-radius:9px;color:#d9e7e2;text-decoration:none}.usage-dashboard nav a:hover,.usage-dashboard nav a.active{border-color:#ffffff17;background:#ffffff11}.usage-dashboard nav i{display:grid;width:28px;height:28px;place-items:center;border-radius:7px;background:#ffffff0d;font-style:normal;font-size:10px;font-weight:800}.usage-dashboard nav span,.usage-dashboard nav small{display:block}.usage-dashboard nav span{font-size:11px;font-weight:700}.usage-dashboard nav small{margin-top:3px;color:#8fa59d;font-size:8px;font-weight:400}.ud-logout{margin-top:auto;padding:10px;border:1px solid #ffffff1c;border-radius:8px;color:#cfe0da;background:#ffffff08;font-size:9px;cursor:pointer}.ud-main{min-height:100vh;margin-left:238px}.ud-main>header{min-height:116px;padding:23px 30px;display:flex;align-items:center;justify-content:space-between;gap:20px;border-bottom:1px solid var(--line);background:#ffffffdd}.ud-main>header span,.ud-panel header span{color:#24785c;font-size:9px;font-weight:800;letter-spacing:.09em}.ud-main h1{margin:7px 0 4px;font-size:25px}.ud-main header p{margin:0;color:var(--muted);font-size:10px}.ud-actions{display:flex;gap:7px}.ud-actions button{padding:9px 11px;border:1px solid var(--line);border-radius:7px;background:#fff;font-size:9px;font-weight:800;cursor:pointer}.ud-actions button.active{color:#fff;border-color:var(--green);background:var(--green)}.ud-content{max-width:1500px;margin:auto;padding:22px 26px 45px}.ud-accounting-note{margin-bottom:12px;padding:11px 14px;display:flex;gap:12px;border:1px solid #cce3d8;border-radius:9px;color:#326752;background:#edf7f2;font-size:9px}.ud-accounting-note span{color:#587068}.ud-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:13px}.ud-metrics article{padding:17px;border:1px solid var(--line);border-radius:11px;background:#fff}.ud-metrics span,.ud-metrics small{display:block;color:var(--muted);font-size:8px}.ud-metrics strong{display:block;margin:7px 0 5px;font-size:24px}.ud-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}.ud-panel{overflow:hidden;border:1px solid var(--line);border-radius:11px;background:#fff}.ud-panel>header{min-height:66px;padding:14px 17px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line)}.ud-panel h2{margin:5px 0 0;font-size:14px}.ud-panel header>b{color:var(--muted);font-size:8px}.ud-operation-list{padding:12px}.ud-operation-list>div{display:grid;grid-template-columns:35px 1fr auto;align-items:center;gap:10px;padding:10px;border-bottom:1px solid #edf1ef}.ud-operation-list i{display:grid;width:32px;height:32px;place-items:center;border-radius:8px;color:#176049;background:#e9f3ef;font-style:normal;font-weight:900}.ud-operation-list span strong,.ud-operation-list span small{display:block}.ud-operation-list span strong{font-size:10px}.ud-operation-list span small{margin-top:4px;color:var(--muted);font-size:8px}.ud-operation-list>div>b{font-size:13px}.ud-bars{min-height:145px;padding:16px}.ud-bars>div{display:grid;grid-template-columns:42px 1fr 70px;align-items:center;gap:8px;margin:8px 0}.ud-bars span,.ud-bars strong{font-size:8px}.ud-bars strong{text-align:right}.ud-bars i{height:7px;overflow:hidden;border-radius:9px;background:#edf1ef}.ud-bars i b{display:block;height:100%;border-radius:9px;background:linear-gradient(90deg,#3b9b77,#176049)}.ud-models{margin-bottom:12px}.ud-table{overflow-x:auto}.ud-table table{width:100%;min-width:850px;border-collapse:collapse}.ud-table th{padding:9px 13px;color:#84918c;background:#f7f9f8;font-size:7px;text-align:left}.ud-table td{padding:12px 13px;border-top:1px solid #edf1ef;font-size:9px}.ud-table td strong,.ud-table td span{display:block}.ud-table td span{margin-top:4px;color:var(--muted);font-size:8px}.ud-table td>b{color:#176049}.ud-table em{display:inline-block;padding:4px 7px;border-radius:12px;font-size:8px;font-style:normal;font-weight:800}.ud-table em.succeeded{color:#216b4d;background:#edf7f2}.ud-table em.failed{color:#983f37;background:#fbefee}.ud-empty,.ud-loading{padding:35px;color:var(--muted);text-align:center;font-size:9px}.ud-error{margin-bottom:12px;padding:11px;border:1px solid #e8cac7;border-radius:8px;color:#923e37;background:#fbeeed;font-size:9px}.ud-login{min-height:100vh;display:grid;place-items:center;padding:20px;background:radial-gradient(circle at top,#e5f3ed,#eef3f1 52%,#e6edeb)}.ud-login form{width:min(430px,96vw);padding:34px;border:1px solid #d9e4df;border-radius:17px;background:#fff;box-shadow:0 25px 80px #173f3422}.ud-login form>span{display:block;margin-top:20px;color:#24785c;font-size:9px;font-weight:900;letter-spacing:.09em}.ud-login h1{margin:8px 0;font-size:25px}.ud-login p{color:var(--muted);font-size:10px;line-height:1.6}.ud-login label{display:block;margin-top:22px;font-size:9px;font-weight:800}.ud-login input{width:100%;margin-top:7px;padding:11px;border:1px solid #cbd8d2;border-radius:8px}.ud-login form>button{width:100%;margin-top:13px;padding:11px;border:0;border-radius:8px;color:#fff;background:#176049;font-weight:800;cursor:pointer}.ud-login form>a{display:block;margin-top:15px;color:#176049;text-align:center;font-size:9px;text-decoration:none}@media(max-width:900px){.usage-dashboard aside{position:static;width:auto}.ud-main{margin-left:0}.ud-grid{grid-template-columns:1fr}}@media(max-width:650px){.ud-main>header{display:block;padding:18px}.ud-actions{margin-top:13px;flex-wrap:wrap}.ud-content{padding:13px 10px 35px}.ud-metrics{grid-template-columns:1fr 1fr}.ud-accounting-note{display:block}.ud-accounting-note span{display:block;margin-top:5px}}@media(max-width:420px){.ud-metrics{grid-template-columns:1fr}}
`;

"use client";

import { useEffect, useState } from "react";
import type { TokenUsageSummary, UsageGateway } from "../usage/usage-contracts";
import {
  USAGE_DASHBOARD_CSS,
  UsageSummaryView,
} from "../usage/usage-dashboard";

export function OwnerUsagePanel({
  gateway,
  token,
}: {
  gateway: UsageGateway;
  token: string;
}) {
  const [days, setDays] = useState(7);
  const [summary, setSummary] = useState<TokenUsageSummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = async (nextDays: number) => {
    setBusy(true);
    setError("");
    try {
      setSummary(await gateway.summary(token, nextDays));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Token 用量加载失败。");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    queueMicrotask(() => void load(days));
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  const changeRange = (nextDays: number) => {
    setDays(nextDays);
    void load(nextDays);
  };

  return <div className="usage-dashboard owner-usage-panel">
    <style>{USAGE_DASHBOARD_CSS}</style>
    <style>{OWNER_USAGE_CSS}</style>
    <section className="owner-usage-heading">
      <div>
        <span>OWNER OPERATIONS</span>
        <h2>模型 Token 用量</h2>
        <p>使用当前老板会话读取询盘文字模型和图纸视觉模型的实测用量。</p>
      </div>
      <div className="ud-actions">
        {[1, 7, 30].map((value) => <button
          key={value}
          className={days === value ? "active" : ""}
          onClick={() => changeRange(value)}
        >{value === 1 ? "近 1 天" : `近 ${value} 天`}</button>)}
        <button onClick={() => void load(days)} disabled={busy}>
          {busy ? "刷新中…" : "刷新"}
        </button>
      </div>
    </section>
    {error && <div className="ud-error" role="alert">{error}</div>}
    {summary
      ? <UsageSummaryView summary={summary} />
      : <div className="ud-loading">正在读取追加式用量记录……</div>}
  </div>;
}

const OWNER_USAGE_CSS = String.raw`
.owner-usage-panel{min-height:0;display:grid;gap:14px;background:transparent}
.owner-usage-heading{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:16px 18px;border:1px solid var(--line);border-radius:12px;background:#fff;box-shadow:var(--shadow)}
.owner-usage-heading>div:first-child>span{color:var(--green);font-size:10.5px;font-weight:800;letter-spacing:.1em}
.owner-usage-heading h2{margin:5px 0 4px;font-size:19px;font-weight:700}
.owner-usage-heading p{margin:0;color:var(--muted);font-size:12px}
.owner-usage-panel>.ud-loading{border-style:solid}
@media(max-width:760px){.owner-usage-heading{align-items:flex-start;flex-direction:column}.owner-usage-heading .ud-actions{flex-wrap:wrap}}
`;

"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import { createTrialConsoleGateway } from "../owner/api-client";
import type { DrawingAnalysisRevisionSummary } from "../owner/trial-contracts";
import type { DrawingAnalysisReportResponse, DrawingIrRow } from "./contracts";
import {
  drawingIrExtractionRuns,
  drawingIrRows,
  percent,
} from "./drawing-ir-model";
import styles from "./drawing-ir.module.css";

const SESSION_KEY = "factory-rfq-drawing-ir-owner-token";

const KIND_LABELS: Record<string, string> = {
  material: "材料",
  weight: "重量",
  declared_unit: "单位",
  general_tolerance: "通用公差",
  dimensional_tolerance: "尺寸与公差",
  geometric_tolerance: "形位公差",
  unresolved_annotation: "待解析标注",
  surface_roughness: "粗糙度",
  thread: "螺纹",
  surface_treatment: "表面处理",
  heat_treatment: "热处理",
  inspection_requirement: "检验要求",
  technical_note: "技术要求",
  drawing_number: "图号",
  revision: "版本",
  part_name: "零件名称",
  cad_bounding_box: "3D 外包尺寸",
  cad_basic_feature: "3D 基础特征",
  cad_explicit_pmi: "3D PMI",
};

const REGION_LABELS: Record<string, string> = {
  drawing_view: "视图",
  dimension_cluster: "尺寸区",
  title_block: "标题栏",
  technical_requirements: "技术要求",
  general_tolerance: "通用公差区",
  omission_audit: "整页遗漏检查",
  unknown: "区域待定",
};

const EXTRACTION_STATUS_LABELS: Record<string, string> = {
  planned: "尚未执行",
  processed: "已提取",
  empty: "已检查，无结果",
  unreadable: "区域不可读",
  failed: "提取失败",
};

async function responseError(response: Response): Promise<Error> {
  let detail = `请求失败（${response.status}）`;
  try {
    const body = await response.json() as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // Keep the status-based message.
  }
  return new Error(detail);
}

function Confidence({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: "source" | "binding";
}) {
  return <span className={`${styles.confidence} ${styles[tone]}`}>
    <small>{label}</small>
    <strong>{percent(value)}</strong>
  </span>;
}

function ObservationCard({
  row,
  onEvidence,
}: {
  row: DrawingIrRow;
  onEvidence: (row: DrawingIrRow) => void;
}) {
  return <article className={styles.observation}>
    <header>
      <div>
        <span>{KIND_LABELS[row.kind] ?? row.kind}</span>
        <h3>{row.value}</h3>
      </div>
      <div className={styles.confidences}>
        <Confidence label="文字识别" value={row.sourceConfidence} tone="source" />
        <Confidence label="特征绑定" value={row.bindingConfidence} tone="binding" />
      </div>
    </header>
    <div className={styles.bindingLine}>
      <span className={`${styles.status} ${styles[row.bindingStatus]}`}>
        {row.bindingStatus === "bound"
          ? "已绑定"
          : row.bindingStatus === "ambiguous"
            ? "绑定待核"
            : "未绑定"}
      </span>
      <strong>{row.featureLabel}</strong>
      <small>{row.featureType} · {REGION_LABELS[row.regionType] ?? row.regionType} · 第 {row.page} 页</small>
    </div>
    <p className={styles.evidenceText}>图纸原文：{row.evidenceText}</p>
    <footer>
      <span>依据：{row.bindingReasons.join("、")}</span>
      <button type="button" onClick={() => onEvidence(row)}>查看图片证据</button>
    </footer>
  </article>;
}

export function DrawingIrValidation({ apiBaseUrl }: { apiBaseUrl: string }) {
  const gateway = useMemo(
    () => createTrialConsoleGateway({ baseUrl: apiBaseUrl }),
    [apiBaseUrl],
  );
  const [token, setToken] = useState("");
  const [password, setPassword] = useState("");
  const [revision, setRevision] = useState<DrawingAnalysisRevisionSummary | null>(null);
  const [report, setReport] = useState<DrawingAnalysisReportResponse | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [evidenceUrl, setEvidenceUrl] = useState("");
  const [evidenceRow, setEvidenceRow] = useState<DrawingIrRow | null>(null);

  const loadLatest = async (accessToken: string) => {
    setBusy(true);
    setError("");
    try {
      const snapshot = await gateway.loadWorkspace(accessToken);
      const activeRevision = snapshot.inquiry?.activeDrawingAnalysisRevision ?? null;
      if (!activeRevision?.sourceReportId) {
        throw new Error("最近一次询盘还没有可读取的图纸分析报告。");
      }
      const response = await fetch(
        `${apiBaseUrl}/api/v1/drawing-analysis-reports/${encodeURIComponent(activeRevision.sourceReportId)}`,
        {
          headers: {
            Accept: "application/json",
            Authorization: `Bearer ${accessToken}`,
          },
        },
      );
      if (!response.ok) throw await responseError(response);
      const nextReport = await response.json() as DrawingAnalysisReportResponse;
      setRevision(activeRevision);
      setReport(nextReport);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Drawing IR 加载失败。");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    const stored = sessionStorage.getItem(SESSION_KEY);
    if (!stored) return;
    queueMicrotask(() => {
      setToken(stored);
      void loadLatest(stored);
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => () => {
    if (evidenceUrl) URL.revokeObjectURL(evidenceUrl);
  }, [evidenceUrl]);

  const login = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const session = await gateway.authenticate({ password });
      sessionStorage.setItem(SESSION_KEY, session.accessToken);
      setToken(session.accessToken);
      setPassword("");
      await loadLatest(session.accessToken);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "登录失败。");
      setBusy(false);
    }
  };

  const showEvidence = async (row: DrawingIrRow) => {
    if (!token || !revision) return;
    setBusy(true);
    setError("");
    try {
      const blob = await gateway.fetchDrawingEvidenceImage(token, {
        messageId: revision.messageId,
        analysisRevisionId: revision.id,
        evidenceReference: row.evidenceReference,
        mode: "crop",
      });
      if (evidenceUrl) URL.revokeObjectURL(evidenceUrl);
      setEvidenceUrl(URL.createObjectURL(blob));
      setEvidenceRow(row);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "图片证据加载失败。");
    } finally {
      setBusy(false);
    }
  };

  if (!token) {
    return <main className={styles.shell}>
      <form className={styles.login} onSubmit={login}>
        <span>M0–M4 人工验收</span>
        <h1>Drawing IR 检查台</h1>
        <p>登录后自动读取最近一次询盘的新图纸分析结果。</p>
        <input
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          placeholder="老板后台密码"
          autoComplete="current-password"
        />
        <button disabled={busy || !password.trim()}>{busy ? "登录中…" : "进入验收"}</button>
        {error ? <strong className={styles.error}>{error}</strong> : null}
      </form>
    </main>;
  }

  const ir = report?.drawing_ir ?? null;
  const rows = report ? drawingIrRows(report) : [];
  const extractionRuns = report ? drawingIrExtractionRuns(report) : [];
  const visibleRows = showAll ? rows : rows.filter((row) => row.quoteRelevant);
  const boundCount = rows.filter((row) => row.bindingStatus === "bound").length;
  const extractionUncertainties = ir?.uncertainties.filter(
    (item) => item.region_ids.length > 0,
  ) ?? [];

  return <main className={styles.shell}>
    <nav className={styles.topbar}>
      <div>
        <span>工厂询单 Agent</span>
        <strong>Drawing IR 人工验收</strong>
      </div>
      <div>
        <a href="/owner">返回老板后台</a>
        <button disabled={busy} onClick={() => void loadLatest(token)}>
          {busy ? "读取中…" : "刷新最近询盘"}
        </button>
      </div>
    </nav>

    {error ? <div className={styles.errorBanner}>{error}</div> : null}

    {!ir && !busy ? <section className={styles.empty}>
      <h2>这份报告没有 Drawing IR</h2>
      <p>旧报告不会伪造新结构。请用最新代码重新上传或重新分析一张图纸，再刷新这里。</p>
      <code>FACTORY_DRAWING_IR_MODE=shadow</code>
    </section> : null}

    {ir ? <>
      <section className={styles.hero}>
        <div>
          <span>{ir.schema_version} · {ir.mode === "shadow" ? "影子运行" : ir.mode}</span>
          <h1>图纸理解不再是一个黑盒结论</h1>
          <p>每条结果同时展示“文字有没有读对”和“有没有绑到正确特征”。两者不会再混成一个置信度。</p>
        </div>
        <dl>
          <div><dt>页面</dt><dd>{ir.pages.length}</dd></div>
          <div><dt>观察</dt><dd>{rows.length}</dd></div>
          <div><dt>特征</dt><dd>{ir.features.length}</dd></div>
          <div><dt>已绑定</dt><dd>{boundCount}/{rows.length}</dd></div>
          <div><dt>不确定项</dt><dd>{ir.uncertainties.length}</dd></div>
        </dl>
      </section>

      <section className={styles.quality}>
        {ir.pages.map((page) => <article key={`${page.attachment_id}:${page.page}`}>
          <span>第 {page.page} 页</span>
          <strong>{page.quality.status === "readable" ? "可读" : page.quality.status === "degraded" ? "质量偏低" : "不可读"}</strong>
          <small>质量 {percent(page.quality.score)} · 对比度 {percent(page.quality.contrast)} · 线条密度 {percent(page.quality.edge_density)}</small>
          <em>{page.quality.width} × {page.quality.height}px</em>
        </article>)}
      </section>

      <section className={styles.extractionRuns}>
        <header>
          <div>
            <span>M4.1 区域执行状态</span>
            <h2>每个区域是否真的读过</h2>
          </div>
          <small>“无结果”与“读取失败”分开显示，不再用空列表冒充完成。</small>
        </header>
        <div>
          {extractionRuns.map((run) => <article
            key={run.id}
            data-status={run.status}
          >
            <span>第 {run.page} 页 · {REGION_LABELS[run.purpose] ?? run.purpose}</span>
            <strong>{EXTRACTION_STATUS_LABELS[run.status] ?? run.status}</strong>
            <small>
              尝试 {run.attemptCount} 次 · 提取 {run.candidateCount} 项
              {run.failureCode ? ` · ${run.failureCode}` : ""}
            </small>
          </article>)}
        </div>
        {extractionUncertainties.length > 0 ? <aside>
          <strong>本次读取仍有 {extractionUncertainties.length} 个可见不确定项</strong>
          {extractionUncertainties.map((item) => <p key={item.id}>
            {item.detail}
            {item.required_input ? ` 处理：${item.required_input}` : ""}
          </p>)}
        </aside> : null}
      </section>

      <section className={styles.listHeader}>
        <div>
          <span>最近报告 {ir.report_id}</span>
          <h2>关键标注与特征绑定</h2>
        </div>
        <label>
          <input
            type="checkbox"
            checked={showAll}
            onChange={(event) => setShowAll(event.target.checked)}
          />
          显示标题栏等全部信息
        </label>
      </section>
      <section className={styles.grid}>
        {visibleRows.map((row) => <ObservationCard
          key={row.id}
          row={row}
          onEvidence={(item) => void showEvidence(item)}
        />)}
      </section>
    </> : null}

    {evidenceUrl && evidenceRow ? <div className={styles.lightbox} role="dialog" aria-modal="true">
      <div>
        <header>
          <span>图片证据 · 第 {evidenceRow.page} 页</span>
          <button onClick={() => {
            URL.revokeObjectURL(evidenceUrl);
            setEvidenceUrl("");
            setEvidenceRow(null);
          }}>关闭</button>
        </header>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={evidenceUrl} alt={`${evidenceRow.value} 的图纸证据`} />
        <footer>
          <strong>{evidenceRow.value}</strong>
          <span>{evidenceRow.featureLabel} · 文字 {percent(evidenceRow.sourceConfidence)} · 绑定 {percent(evidenceRow.bindingConfidence)}</span>
        </footer>
      </div>
    </div> : null}
  </main>;
}

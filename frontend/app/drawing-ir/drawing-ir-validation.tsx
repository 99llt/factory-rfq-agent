"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import { createTrialConsoleGateway, FactoryApiError } from "../owner/api-client";
import type { DrawingAnalysisRevisionSummary } from "../owner/trial-contracts";
import type {
  DrawingAnalysisReportResponse,
  DrawingIrExtractionRun,
  DrawingIrM2RegionResult,
  DrawingIrRow,
  DrawingPagePlan,
} from "./contracts";
import {
  drawingIrExtractionRuns,
  drawingIrLayoutStatistics,
  drawingIrM2RegionResults,
  drawingIrM3Summary,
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
  omission_audit: "M4 整页遗漏检查",
  unknown: "区域待定",
};

const SEMANTIC_ROLE_LABELS: Record<string, string> = {
  manufacturing: "制造信息",
  document_control: "文控信息",
  unknown: "角色待定",
};

function regionClassificationTrace(
  region: DrawingPagePlan["regions"][number],
  compact = false,
): string {
  const initialType = region.initial_region_type ?? region.region_type;
  const initialRole = region.initial_semantic_role ?? region.semantic_role;
  const coarse = [
    REGION_LABELS[initialType] ?? initialType,
    SEMANTIC_ROLE_LABELS[initialRole] ?? initialRole,
  ].join(compact ? "/" : " · ");
  const reread = [
    REGION_LABELS[region.region_type] ?? region.region_type,
    SEMANTIC_ROLE_LABELS[region.semantic_role] ?? region.semantic_role,
  ].join(compact ? "/" : " · ");
  return compact
    ? `${coarse} → ${reread}`
    : `粗扫：${coarse} → 局部重读：${reread}`;
}

const EXTRACTION_STATUS_LABELS: Record<string, string> = {
  planned: "尚未执行",
  deferred: "尚未执行，已明确延后",
  processed: "已提取",
  empty: "已检查，无结果",
  unreadable: "区域不可读",
  failed: "提取失败",
};

const EXTRACTION_METHOD_LABELS: Record<string, string> = {
  unassigned: "未选择识别方式",
  pdf_text: "PDF 文字层＋字段解析",
  ocr: "OCR＋字段解析",
  vision: "多模态视觉",
  vision_tiled: "多模态视觉（密集区拆分）",
  vision_audit: "多模态遗漏定位",
};

const RETRY_STRATEGY_LABELS: Record<string, string> = {
  downscaled_after_provider_failure: "首次失败后缩小图像再读",
  rate_limit_backoff: "模型限流后按服务端要求等待重试",
  repeat_after_empty_result: "空结果后复核一次",
};

const PROVIDER_FAILURE_LABELS: Record<string, string> = {
  visual_provider_http_429: "模型服务限流或过载（旧报告未记录细分原因）",
  visual_provider_rate_limited: "模型服务触发组织限速",
  visual_provider_overloaded: "模型服务节点过载",
  visual_provider_quota_exceeded: "模型账户余额或额度不足",
};

const M1_ACCEPTANCE_LABELS: Record<string, string> = {
  unverified: "M1 未验证",
  passed: "M1 通过",
  needs_review: "M1 需核对",
  failed: "M1 失败",
};

const M1_REASON_LABELS: Record<string, string> = {
  layout_not_processed: "动态地图没有成功生成",
  layout_coverage_below_90_percent: "布局覆盖低于 90%",
  layout_pending_regions: "仍有区域类型待定",
  layout_semantic_role_conflicts: "制造信息与文控角色存在冲突",
  layout_duplicate_read_tasks: "仍有重复读取任务",
};

const M2_REGION_STATUS_LABELS: Record<
  DrawingIrM2RegionResult["status"],
  string
> = {
  extracted: "已提取",
  empty: "已检查，无事实",
  excluded: "不属于 M2 事实提取",
  failed: "提取失败",
  needs_review: "待复核",
};

function elapsedLabel(method: string, elapsedMs: number | null): string {
  if (method === "pdf_text" || method === "ocr") return "复用前置解析";
  if (elapsedMs === null) return "耗时未记录";
  if (elapsedMs < 1000) return `${elapsedMs} ms`;
  return `${(elapsedMs / 1000).toFixed(1)} 秒`;
}

async function responseError(response: Response): Promise<FactoryApiError> {
  let detail = `请求失败（${response.status}）`;
  try {
    const body = await response.json() as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // Keep the status-based message.
  }
  return new FactoryApiError(detail, response.status);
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
  onBindingEvidence,
}: {
  row: DrawingIrRow;
  onEvidence: (row: DrawingIrRow) => void;
  onBindingEvidence: (row: DrawingIrRow) => void;
}) {
  return <article className={styles.observation}>
    <header>
      <div>
        <span>{KIND_LABELS[row.kind] ?? row.kind}</span>
        <h3>{row.value}</h3>
      </div>
      <div className={styles.confidences}>
        <Confidence label="文字识别" value={row.sourceConfidence} tone="source" />
        {row.m3Evaluated && row.bindingStatus === "bound"
          ? <Confidence label="绑定置信" value={row.bindingConfidence} tone="binding" />
          : null}
      </div>
    </header>
    <div className={styles.bindingLine}>
      <span className={`${styles.status} ${styles.bound}`}>图纸事实</span>
      <strong>规范值：{row.normalizedValue}</strong>
      <small>{REGION_LABELS[row.regionType] ?? row.regionType} · 第 {row.page} 页 · {row.source}</small>
    </div>
    {row.m3Evaluated
      ? <div className={styles.bindingLine} data-binding={row.bindingStatus}>
          <span className={`${styles.status} ${styles[row.bindingStatus]}`}>
            {row.bindingStatus === "bound" ? "已绑定" : "未绑定"}
          </span>
          <strong>
            {row.bindingStatus === "bound"
              ? `已绑定到：${row.viewLabel ? `${row.viewLabel} · ` : ""}${row.featureLabel}`
              : "未绑定：当前图纸证据不足以确定唯一所属特征"}
          </strong>
          {row.bindingEvidenceReference
            ? <button type="button" onClick={() => onBindingEvidence(row)}>
                查看绑定证据
              </button>
            : null}
        </div>
      : null}
    <p className={styles.evidenceText}>图纸原文：{row.evidenceText}</p>
    <footer>
      <span>提取器：{row.extractorVersion} · 规范化：{row.normalizationVersion}</span>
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
  const [layoutUrl, setLayoutUrl] = useState("");
  const [layoutPage, setLayoutPage] = useState<DrawingPagePlan | null>(null);
  const [extractionUrl, setExtractionUrl] = useState("");
  const [extractionRun, setExtractionRun] = useState<DrawingIrExtractionRun | null>(null);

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
      if (cause instanceof FactoryApiError && cause.status === 401) {
        sessionStorage.removeItem(SESSION_KEY);
        setToken("");
        setRevision(null);
        setReport(null);
        setError("登录已失效，请重新登录。");
        return;
      }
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

  useEffect(() => () => {
    if (layoutUrl) URL.revokeObjectURL(layoutUrl);
  }, [layoutUrl]);

  useEffect(() => () => {
    if (extractionUrl) URL.revokeObjectURL(extractionUrl);
  }, [extractionUrl]);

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

  const showEvidenceReference = async (
    row: DrawingIrRow,
    evidenceReference: string,
    failureMessage: string,
  ) => {
    if (!token || !revision) return;
    setBusy(true);
    setError("");
    try {
      const blob = await gateway.fetchDrawingEvidenceImage(token, {
        messageId: revision.messageId,
        analysisRevisionId: revision.id,
        evidenceReference,
        mode: "crop",
      });
      if (evidenceUrl) URL.revokeObjectURL(evidenceUrl);
      setEvidenceUrl(URL.createObjectURL(blob));
      setEvidenceRow(row);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : failureMessage);
    } finally {
      setBusy(false);
    }
  };

  const showEvidence = (row: DrawingIrRow) => showEvidenceReference(
    row,
    row.evidenceReference,
    "图片证据加载失败。",
  );

  const showBindingEvidence = (row: DrawingIrRow) => (
    row.bindingEvidenceReference
      ? showEvidenceReference(
        row,
        row.bindingEvidenceReference,
        "绑定证据加载失败。",
      )
      : Promise.resolve()
  );

  const showLayout = async (page: DrawingPagePlan) => {
    if (!token || !revision) return;
    setBusy(true);
    setError("");
    try {
      const blob = await gateway.fetchDrawingEvidenceImage(token, {
        messageId: revision.messageId,
        analysisRevisionId: revision.id,
        evidenceReference: page.whole_page_ref,
        mode: "page",
      });
      if (layoutUrl) URL.revokeObjectURL(layoutUrl);
      setLayoutUrl(URL.createObjectURL(blob));
      setLayoutPage(page);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "图纸区域地图加载失败。");
    } finally {
      setBusy(false);
    }
  };

  const showExtractionRun = async (run: DrawingIrExtractionRun) => {
    if (!token || !revision) return;
    setBusy(true);
    setError("");
    try {
      const blob = await gateway.fetchDrawingEvidenceImage(token, {
        messageId: revision.messageId,
        analysisRevisionId: revision.id,
        evidenceReference: run.evidenceReference,
        mode: run.purpose === "omission_audit" ? "page" : "crop",
      });
      if (extractionUrl) URL.revokeObjectURL(extractionUrl);
      setExtractionUrl(URL.createObjectURL(blob));
      setExtractionRun(run);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "区域子块加载失败。");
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
  const m2RegionResults = report ? drawingIrM2RegionResults(report) : [];
  const m3Summary = report ? drawingIrM3Summary(report) : null;
  const extractionRuns = report ? drawingIrExtractionRuns(report) : [];
  const layoutStatistics = layoutPage
    ? drawingIrLayoutStatistics(layoutPage)
    : null;
  const visibleRows = showAll ? rows : rows.filter((row) => row.quoteRelevant);
  const extractedRegionCount = m2RegionResults.filter(
    (item) => (
      item.status === "extracted"
      || item.status === "empty"
      || item.status === "excluded"
    ),
  ).length;
  const unassignedObservationCount = ir?.unassigned_observation_ids?.length ?? 0;
  const reviewRegionCount = (
    m2RegionResults.length - extractedRegionCount + unassignedObservationCount
  );
  const m2HasResult = m2RegionResults.length > 0;
  const m2Passed = m2HasResult && reviewRegionCount === 0;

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
          <h1>M2 区域事实提取验收</h1>
          <p>这里只核对图纸明确写了什么：原文、规范值、文字置信度和图片证据。特征绑定、规则和制造推断不参与本阶段验收。</p>
        </div>
        <dl>
          <div><dt>页面</dt><dd>{ir.pages.length}</dd></div>
          <div><dt>事实</dt><dd>{rows.length}</dd></div>
          <div><dt>区域终态</dt><dd>{m2RegionResults.length}</dd></div>
          <div><dt>已完成</dt><dd>{extractedRegionCount}</dd></div>
          <div><dt>待处理</dt><dd>{reviewRegionCount}</dd></div>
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

      <section className={styles.layoutMaps}>
        <header>
          <div>
            <span>M1 动态图纸地图</span>
            <h2>粗扫实际把图纸分成了哪些区域</h2>
          </div>
          <small>橙色待定区域表示粗扫没有静默忽略，而是保留下来继续精读。</small>
        </header>
        <div className={styles.layoutCards}>
          {ir.pages.map((page) => {
            const statistics = drawingIrLayoutStatistics(page);
            return <article key={`layout:${page.attachment_id}:${page.page}`}>
              <div className={styles.layoutSummary}>
                <span>第 {page.page} 页</span>
                <strong>
                  {page.layout_source === "vision" ? "动态分区" : "固定分区降级"}
                </strong>
                <strong data-acceptance={statistics.acceptanceStatus}>
                  {M1_ACCEPTANCE_LABELS[statistics.acceptanceStatus]}
                </strong>
                <small>
                  M1 覆盖 {percent(statistics.acceptanceCoverage)}
                  {" · "}M1 待定 {statistics.acceptancePendingCount}
                  {" · "}角色冲突 {statistics.semanticRoleConflictCount}
                </small>
                <small>
                  读取任务 {statistics.readTaskCount}
                  {" · "}合并重复 {statistics.suppressedDuplicateCount}
                  {" · "}布局修复 {statistics.repairAttemptCount} 次
                </small>
                {statistics.acceptanceReasons.length
                  ? <em>{statistics.acceptanceReasons
                      .map((reason) => M1_REASON_LABELS[reason] ?? reason)
                      .join("；")}</em>
                  : null}
                {statistics.acceptanceFingerprint
                  ? <small>
                      稳定指纹 {statistics.acceptanceFingerprint.slice(0, 12)}
                    </small>
                  : null}
                <small>
                  粗扫覆盖 {percent(statistics.scoutCoverage)}
                  {" · "}{page.layout_source === "vision"
                    ? "最终覆盖"
                    : "降级框覆盖"} {percent(statistics.finalCoverage)}
                  {" · "}区域 {page.regions.length}
                </small>
                <small>
                  当前待定 {statistics.pendingCount}
                  {" · "}粗扫待定 {statistics.scoutPendingCount}
                  {" · "}文控 {statistics.documentControlCount}
                  {" · "}模型请求 {page.layout_attempt_count} 次
                </small>
                <em data-consistent={statistics.consistent}>
                  {!statistics.finalCoverageVerified
                    ? "M1.1 统计未验证，本页不能通过"
                    : page.layout_source !== "vision" && statistics.consistent
                    ? "固定降级框统计一致（不代表 M1 通过）"
                    : statistics.consistent
                    ? "M1.1 统计一致"
                    : "M1.1 统计不一致，本页不能通过"}
                </em>
                {page.layout_failure_code
                  ? <em>
                      降级原因：{PROVIDER_FAILURE_LABELS[page.layout_failure_code]
                        ?? page.layout_failure_code}
                    </em>
                  : null}
              </div>
              <div className={styles.regionChips}>
                {page.regions.map((region) => <span
                  key={region.id}
                  data-region={region.region_type}
                  data-role={region.semantic_role}
                >
                  {REGION_LABELS[region.region_type] ?? region.label}
                  <small>
                    {region.classification_source === "local_reread"
                      ? `${regionClassificationTrace(region)} · ${region.classification_evidence_refs.length} 项证据`
                      : `${region.label} · ${percent(region.confidence)}`}
                  </small>
                </span>)}
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={() => void showLayout(page)}
                title="在原图上逐框核对粗扫分区"
              >
                在原图上核对这些区域
              </button>
            </article>;
          })}
        </div>
      </section>

      <section className={styles.extractionRuns}>
        <header>
          <div>
            <span>M2 区域终态</span>
            <h2>每个 M1 区域是否已经完成事实提取</h2>
          </div>
          <small>
            稳定指纹 {ir.observation_fingerprint?.slice(0, 12) || "旧报告未记录"}
          </small>
        </header>
        <aside data-verdict={m2Passed ? "passed" : "blocked"}>
          <strong>
            {m2Passed
              ? "M2 已完成，等待人工验收。"
              : m2HasResult
              ? `M2 未完成：还有 ${reviewRegionCount} 项待处理。`
              : "M2 未完成：当前报告没有区域终态。"}
          </strong>
        </aside>
        <div>
          {m2RegionResults.map((result) => <article
            key={result.regionId}
            data-status={result.status}
          >
            <span>第 {result.page} 页 · {REGION_LABELS[result.regionType] ?? result.label}</span>
            <strong>{M2_REGION_STATUS_LABELS[result.status]}</strong>
            <small>
              事实 {result.observationCount} 项 · 读取子块 {result.cropCount} 个
            </small>
            {result.issueCodes.length
              ? <small>原因：{result.issueCodes.join("、")}</small>
              : <small>该区域已有明确终态</small>}
          </article>)}
        </div>
        {!m2HasResult ? <aside>
          <strong>这是旧版报告，没有持久化 M2 区域终态，请用最新代码重新分析。</strong>
        </aside> : null}
        {unassignedObservationCount > 0 ? <aside>
          <strong>
            还有 {unassignedObservationCount} 条事实没有落入任何 M1 区域，M2 不能通过。
          </strong>
        </aside> : null}
      </section>

      <section className={styles.extractionRuns}>
        <header>
          <div>
            <span>M3 标注—特征绑定</span>
            <h2>已有图纸事实分别属于哪个视图和物理特征</h2>
          </div>
          <small>
            稳定指纹 {m3Summary?.fingerprint.slice(0, 12) || "未运行"}
          </small>
        </header>
        <aside
          data-verdict={
            m3Summary?.completed
              ? "passed"
              : "blocked"
          }
        >
          <strong>
            {!m3Summary?.available
              ? "旧报告没有 M3 运行结果。"
              : m3Summary.completed
              ? "M3 已执行，等待人工验收。"
              : `M3 未完成：${m3Summary.issueCodes.join("、") || "绑定链路执行失败"}。`}
          </strong>
          {m3Summary?.available
            ? <p>
                共 {m3Summary.observationCount} 条事实：
                已绑定 {m3Summary.boundCount} 条，
                未绑定 {m3Summary.unboundCount + m3Summary.ambiguousCount} 条。
                未绑定是允许的明确结论，不会被系统猜成某个特征。
              </p>
            : null}
        </aside>
      </section>

      <section className={styles.extractionRuns}>
        <header>
          <div>
            <span>M2 区域识别路由</span>
            <h2>每个区域用了什么方法、花了多久</h2>
          </div>
          <small>文字层、OCR和视觉模型分开显示；密集区拆成的子块也会逐项保留。</small>
        </header>
        <div>
          {extractionRuns.map((run) => <article
            key={run.id}
            data-status={run.status}
          >
            <span>第 {run.page} 页 · {REGION_LABELS[run.purpose] ?? run.purpose}</span>
            <strong>{EXTRACTION_STATUS_LABELS[run.status] ?? run.status}</strong>
            <small>
              方式：{EXTRACTION_METHOD_LABELS[run.method] ?? run.method}
              {run.tileCount > 1 ? ` · 子块 ${run.tileIndex}/${run.tileCount}` : ""}
              {" · "}{elapsedLabel(run.method, run.elapsedMs)}
            </small>
            <small>
              {run.method === "pdf_text" || run.method === "ocr"
                ? `复用 ${run.candidateCount} 项前置结构化结果`
                : `尝试 ${run.attemptCount} 次 · 提取 ${run.candidateCount} 项`}
              {run.failureCode ? ` · ${run.failureCode}` : ""}
              {run.retryStrategy
                ? ` · ${RETRY_STRATEGY_LABELS[run.retryStrategy] ?? run.retryStrategy}`
                : ""}
            </small>
            <button
              type="button"
              disabled={busy}
              onClick={() => void showExtractionRun(run)}
            >
              查看这个区域
            </button>
          </article>)}
        </div>
      </section>

      <section className={styles.listHeader}>
        <div>
          <span>最近报告 {ir.report_id}</span>
          <h2>M2 图纸事实逐项核对</h2>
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
          onBindingEvidence={(item) => void showBindingEvidence(item)}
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
          <strong>{evidenceRow.normalizedValue}</strong>
          <span>原文：{evidenceRow.evidenceText} · 文字置信度 {percent(evidenceRow.sourceConfidence)}</span>
        </footer>
      </div>
    </div> : null}

    {layoutUrl && layoutPage && layoutStatistics ? <div className={styles.lightbox} role="dialog" aria-modal="true">
      <div>
        <header>
          <span>动态分区图 · 第 {layoutPage.page} 页</span>
          <button onClick={() => {
            URL.revokeObjectURL(layoutUrl);
            setLayoutUrl("");
            setLayoutPage(null);
          }}>关闭</button>
        </header>
        <div className={styles.layoutCanvas}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={layoutUrl} alt={`第 ${layoutPage.page} 页动态分区图`} />
          {layoutPage.regions.map((region) => {
            const [x, y, width, height] = region.normalized_bbox;
            return <span
              key={region.id}
              className={styles.layoutBox}
              data-region={region.region_type}
              data-role={region.semantic_role}
              style={{
                left: `${x * 100}%`,
                top: `${y * 100}%`,
                width: `${width * 100}%`,
                height: `${height * 100}%`,
              }}
            >
              {region.classification_source === "local_reread"
                ? regionClassificationTrace(region, true)
                : region.label}
            </span>;
          })}
        </div>
        <footer>
          <strong>
            {layoutPage.layout_source === "vision" ? "模型动态分区" : "固定分区降级"}
          </strong>
          <span>
            粗扫覆盖 {percent(layoutStatistics.scoutCoverage)}
            {" · "}最终覆盖 {percent(layoutStatistics.finalCoverage)}
            {" · "}当前待定 {layoutStatistics.pendingCount}
            {" · "}文控 {layoutStatistics.documentControlCount}
          </span>
        </footer>
      </div>
    </div> : null}

    {extractionUrl && extractionRun ? <div className={styles.lightbox} role="dialog" aria-modal="true">
      <div>
        <header>
          <span>
            第 {extractionRun.page} 页 · {REGION_LABELS[extractionRun.purpose] ?? extractionRun.purpose}
            {extractionRun.tileCount > 1
              ? ` · 子块 ${extractionRun.tileIndex}/${extractionRun.tileCount}`
              : ""}
          </span>
          <button onClick={() => {
            URL.revokeObjectURL(extractionUrl);
            setExtractionUrl("");
            setExtractionRun(null);
          }}>关闭</button>
        </header>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={extractionUrl} alt="区域识别所使用的原图子块" />
        <footer>
          <strong>{EXTRACTION_METHOD_LABELS[extractionRun.method] ?? extractionRun.method}</strong>
          <span>
            {EXTRACTION_STATUS_LABELS[extractionRun.status] ?? extractionRun.status}
            {" · "}{elapsedLabel(extractionRun.method, extractionRun.elapsedMs)}
          </span>
        </footer>
      </div>
    </div> : null}
  </main>;
}

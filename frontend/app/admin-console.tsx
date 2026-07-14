"use client";

import { FormEvent, useMemo, useState } from "react";
import {
  auditEvents,
  factoryDataGroups,
  initialKnowledgeDocuments,
  inquiries,
  InquiryRecord,
  KnowledgeDocument,
  manualTasks,
  navItems,
  NavKey,
  Tone,
} from "./data";

const sectionTitles: Record<NavKey, { title: string; subtitle: string }> = {
  dashboard: { title: "上午好，徐敏", subtitle: "先处理会阻塞客户回复和老板审核的事项。" },
  inquiries: { title: "询单中心", subtitle: "统一查看所有渠道询单、资料完整度、风险和处理人。" },
  tasks: { title: "人工任务", subtitle: "工艺、质量、采购和客服待办集中在这里流转与升级。" },
  "quote-review": { title: "报价一审", subtitle: "正式报价只能由固定老板批准，并冻结准确报价版本。" },
  "production-review": { title: "生产二审", subtitle: "客户接受不等于生产放行，所有前置证据必须完整。" },
  knowledge: { title: "RAG 知识库", subtitle: "资料经过扫描、解析、业务审核和版本发布后才可被 Agent 引用。" },
  "factory-data": { title: "工厂主数据", subtitle: "价格、交期和质量边界使用结构化权威数据，不由 RAG 猜测。" },
  audit: { title: "审计记录", subtitle: "成功、拒绝和版本变化均保留操作者、原因与时间。" },
};

function StatusBadge({ children, tone = "neutral" }: { children: React.ReactNode; tone?: Tone }) {
  return <span className={`status-badge status-${tone}`}>{children}</span>;
}

function SectionHeader({ active, onMenu }: { active: NavKey; onMenu: () => void }) {
  const copy = sectionTitles[active];
  return (
    <header className="page-header">
      <div className="page-heading-row">
        <button className="mobile-menu-button" type="button" onClick={onMenu} aria-label="打开导航">
          菜单
        </button>
        <div>
          <div className="eyebrow">内部客服工作台</div>
          <h1>{copy.title}</h1>
          <p>{copy.subtitle}</p>
        </div>
      </div>
      <div className="header-actions">
        <div className="trial-mode"><span className="live-dot" /> 内部试运行 · Manual-only</div>
        <button className="icon-button" type="button" aria-label="通知">3</button>
        <div className="user-chip"><span>徐</span><div><strong>徐敏</strong><small>客服主管</small></div></div>
      </div>
    </header>
  );
}

function Sidebar({ active, open, onSelect, onClose }: { active: NavKey; open: boolean; onSelect: (key: NavKey) => void; onClose: () => void }) {
  return (
    <>
      {open && <button className="sidebar-scrim" type="button" aria-label="关闭导航" onClick={onClose} />}
      <aside className={`sidebar ${open ? "sidebar-open" : ""}`}>
        <div className="brand">
          <div className="brand-mark">智</div>
          <div><strong>智询台</strong><span>Factory RFQ Desk</span></div>
        </div>
        <nav aria-label="主导航">
          <div className="nav-label">业务工作区</div>
          {navItems.slice(0, 6).map((item) => (
            <button
              type="button"
              className={active === item.key ? "nav-item nav-active" : "nav-item"}
              key={item.key}
              onClick={() => { onSelect(item.key); onClose(); }}
            >
              <span className="nav-symbol">{item.short}</span>
              <span>{item.label}</span>
              {item.count ? <em>{item.count}</em> : null}
            </button>
          ))}
          <div className="nav-label nav-label-spaced">治理与配置</div>
          {navItems.slice(6).map((item) => (
            <button
              type="button"
              className={active === item.key ? "nav-item nav-active" : "nav-item"}
              key={item.key}
              onClick={() => { onSelect(item.key); onClose(); }}
            >
              <span className="nav-symbol">{item.short}</span>
              <span>{item.label}</span>
            </button>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div className="guard-title"><span>安全模式已开启</span><strong>规则未知 → 转人工</strong></div>
          <div className="guard-meter"><i /></div>
          <small>自动正式报价与生产直放均已禁用</small>
        </div>
      </aside>
    </>
  );
}

function MetricCard({ label, value, note, tone }: { label: string; value: string; note: string; tone: Tone }) {
  return (
    <article className="metric-card">
      <div className={`metric-accent accent-${tone}`} />
      <span>{label}</span>
      <strong>{value}</strong>
      <small>{note}</small>
    </article>
  );
}

function InquiryTable({ records, onSelect, compact = false }: { records: InquiryRecord[]; onSelect: (item: InquiryRecord) => void; compact?: boolean }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            <th>询单 / 客户</th>
            <th>零件与要求</th>
            {!compact && <th>数量 / 交期</th>}
            <th>当前状态</th>
            <th>处理人</th>
            <th><span className="sr-only">操作</span></th>
          </tr>
        </thead>
        <tbody>
          {records.map((item) => (
            <tr key={item.id}>
              <td><button className="table-primary" type="button" onClick={() => onSelect(item)}>{item.id}</button><span>{item.customer}</span></td>
              <td><strong>{item.part}</strong><span>{item.material} · {item.process}</span></td>
              {!compact && <td><strong>{item.quantity} 件</strong><span>{item.delivery}</span></td>}
              <td><StatusBadge tone={item.tone}>{item.status}</StatusBadge>{item.priority !== "普通" && <small className="priority-text">{item.priority}</small>}</td>
              <td><strong>{item.assignee}</strong><span>{item.receivedAt}</span></td>
              <td><button className="row-action" type="button" onClick={() => onSelect(item)}>查看</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Dashboard({ onSelect, onNavigate }: { onSelect: (item: InquiryRecord) => void; onNavigate: (key: NavKey) => void }) {
  return (
    <>
      <div className="metrics-grid">
        <MetricCard label="今日新询单" value="12" note="较昨日 +3" tone="info" />
        <MetricCard label="等待客户补充" value="5" note="最久等待 2 小时" tone="warning" />
        <MetricCard label="人工处理中" value="3" note="1 项已超 SLA" tone="danger" />
        <MetricCard label="老板待审核" value="3" note="一审 2 · 二审 1" tone="violet" />
      </div>

      <div className="dashboard-grid">
        <section className="panel panel-wide">
          <div className="panel-heading"><div><h2>优先处理</h2><p>按客户等待、风险和 SLA 排序</p></div><button type="button" className="text-button" onClick={() => onNavigate("inquiries")}>全部询单</button></div>
          <InquiryTable records={inquiries.slice(0, 4)} onSelect={onSelect} compact />
        </section>
        <aside className="panel owner-queue">
          <div className="panel-heading"><div><h2>老板待审</h2><p>只有固定老板身份可操作</p></div></div>
          <button className="queue-card" type="button" onClick={() => onSelect(inquiries[2])}>
            <span><StatusBadge tone="violet">报价一审</StatusBadge><small>等待 1 小时 16 分</small></span>
            <strong>304 精密传动轴</strong>
            <p>无锡科创装备 · ¥18,640 · 报价 v2</p>
            <i>核对材料价、检验费和 27.4% 毛利</i>
          </button>
          <button className="queue-card" type="button" onClick={() => onSelect(inquiries[4])}>
            <span><StatusBadge tone="success">生产二审</StatusBadge><small>等待 58 分钟</small></span>
            <strong>设备校准治具</strong>
            <p>常州德森医疗 · 客户已接受报价 v3</p>
            <i>合同、定金、最终图纸等 6 项已齐</i>
          </button>
          <button className="secondary-button full-button" type="button" onClick={() => onNavigate("quote-review")}>进入审核队列</button>
        </aside>
      </div>

      <div className="dashboard-lower">
        <section className="panel">
          <div className="panel-heading"><div><h2>异常与人工接管</h2><p>按 SLA 升级，不让客户静默等待</p></div><button className="text-button" type="button" onClick={() => onNavigate("tasks")}>任务中心</button></div>
          <div className="task-list compact-task-list">
            {manualTasks.slice(0, 3).map((task) => <TaskRow key={task.id} task={task} />)}
          </div>
        </section>
        <section className="panel knowledge-health">
          <div className="panel-heading"><div><h2>知识与规则健康度</h2><p>RAG 文档和权威主数据独立治理</p></div></div>
          <button type="button" onClick={() => onNavigate("knowledge")}><span className="health-icon">知</span><div><strong>RAG 知识库</strong><small>3 份已发布 · 1 份待审核 · 1 份过期</small></div><em>查看</em></button>
          <button type="button" onClick={() => onNavigate("factory-data")}><span className="health-icon health-warn">数</span><div><strong>工厂主数据</strong><small>尚未导入真实材料、成本、产能和质量规则</small></div><em>处理</em></button>
        </section>
      </div>
    </>
  );
}

function InquiriesView({ onSelect }: { onSelect: (item: InquiryRecord) => void }) {
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("全部");
  const filtered = useMemo(() => inquiries.filter((item) => {
    const matchesQuery = `${item.id}${item.customer}${item.part}${item.material}`.toLowerCase().includes(query.toLowerCase());
    const matchesStatus = statusFilter === "全部" || item.status === statusFilter;
    return matchesQuery && matchesStatus;
  }), [query, statusFilter]);

  return (
    <section className="panel page-panel">
      <div className="toolbar">
        <label className="search-field"><span>搜索</span><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="询单号、客户、零件或材料" /></label>
        <div className="filter-tabs" aria-label="状态筛选">
          {["全部", "待补资料", "人工评估", "报价一审", "等待客户", "生产二审"].map((status) => (
            <button type="button" className={statusFilter === status ? "filter-active" : ""} key={status} onClick={() => setStatusFilter(status)}>{status}</button>
          ))}
        </div>
        <button className="primary-button" type="button">+ 新建询单</button>
      </div>
      <div className="result-summary"><strong>{filtered.length}</strong> 条询单 <span>· 当前为演示数据，列表接口接通后自动切换</span></div>
      <InquiryTable records={filtered} onSelect={onSelect} />
      {filtered.length === 0 && <div className="empty-state"><strong>没有匹配的询单</strong><span>试试更换搜索词或状态筛选。</span></div>}
    </section>
  );
}

type TaskItem = (typeof manualTasks)[number];
function TaskRow({ task }: { task: TaskItem }) {
  return (
    <article className="task-row">
      <span className={`task-level level-${task.tone}`} />
      <div><strong>{task.title}</strong><p>{task.inquiry} · {task.owner}</p></div>
      <div className="task-due"><span>{task.due}</span><StatusBadge tone={task.tone}>{task.level}</StatusBadge></div>
      <button className="row-action" type="button">处理</button>
    </article>
  );
}

function TasksView() {
  return (
    <div className="two-column-layout">
      <section className="panel page-panel">
        <div className="panel-heading"><div><h2>我的任务</h2><p>按响应时限排序，逾期自动升级</p></div><StatusBadge tone="danger">1 项逾期</StatusBadge></div>
        <div className="task-list">{manualTasks.map((task) => <TaskRow key={task.id} task={task} />)}</div>
      </section>
      <aside className="panel sla-panel">
        <div className="panel-heading"><div><h2>今日 SLA</h2><p>人工接管响应情况</p></div></div>
        <div className="sla-ring"><strong>86%</strong><span>按时响应</span></div>
        <dl><div><dt>已完成</dt><dd>18</dd></div><div><dt>处理中</dt><dd>4</dd></div><div><dt>已升级</dt><dd>1</dd></div></dl>
        <div className="notice-box"><strong>规则尚待业务确认</strong><p>不同风险类型的响应时限目前使用演示值，正式启用前需老板与各部门确认。</p></div>
      </aside>
    </div>
  );
}

function EvidenceLine({ ok, label, value }: { ok: boolean; label: string; value: string }) {
  return <div className="evidence-line"><span className={ok ? "check-ok" : "check-warn"}>{ok ? "✓" : "!"}</span><div><strong>{label}</strong><small>{value}</small></div></div>;
}

function QuoteReviewView({ onSelect }: { onSelect: (item: InquiryRecord) => void }) {
  return (
    <div className="review-layout">
      <section className="panel review-list">
        <div className="panel-heading"><div><h2>待审核报价</h2><p>共 2 份草案</p></div></div>
        <button className="review-list-item review-selected" type="button" onClick={() => onSelect(inquiries[2])}><span><StatusBadge tone="violet">等待 1h 16m</StatusBadge><small>RFQ-260712-116</small></span><strong>304 精密传动轴</strong><p>无锡科创装备 · 报价 v2</p><b>¥18,640</b></button>
        <button className="review-list-item" type="button"><span><StatusBadge tone="warning">等待 28m</StatusBadge><small>RFQ-260712-113</small></span><strong>铝合金气路板</strong><p>上海凌锐自动化 · 报价 v1</p><b>¥9,280</b></button>
      </section>
      <section className="panel review-detail">
        <div className="review-title"><div><span>报价草案 v2</span><h2>304 精密传动轴</h2><p>无锡科创装备 · 40 件 · 数控车削</p></div><strong>¥18,640<small>含税，不含运费</small></strong></div>
        <div className="price-breakdown"><div><span>材料与损耗</span><strong>¥4,920</strong></div><div><span>编程 / 装夹</span><strong>¥2,100</strong></div><div><span>加工工时</span><strong>¥6,800</strong></div><div><span>检验与报告</span><strong>¥1,600</strong></div><div><span>包装及其他</span><strong>¥1,020</strong></div><div className="margin-row"><span>目标毛利</span><strong>27.4%</strong></div></div>
        <div className="evidence-block"><h3>审核证据</h3><EvidenceLine ok label="材料价格" value="SUS304 圆棒 · supplier-2026-07-08 · 有效至 7 月 15 日" /><EvidenceLine ok label="工时估算" value="车削 8.6h · 二次装夹 1.2h · 报价员徐敏确认" /><EvidenceLine ok label="质量要求" value="轴径 ±0.01 mm · 全尺寸报告已计价" /><EvidenceLine ok={false} label="产能承诺" value="当前仍为演示快照，正式环境必须读取最新排产" /></div>
        <div className="review-note"><label htmlFor="review-note">审核意见</label><textarea id="review-note" placeholder="拒绝时必须填写原因；批准意见将进入审计记录。" /></div>
        <div className="review-actions"><button className="secondary-button danger-outline" type="button">退回修改</button><button className="primary-button" type="button" disabled>固定老板身份批准</button></div>
        <p className="action-explanation">演示账号为客服主管，无权批准。正式环境由 JWT 固定老板身份解锁。</p>
      </section>
    </div>
  );
}

function ProductionReviewView({ onSelect }: { onSelect: (item: InquiryRecord) => void }) {
  const item = inquiries[4];
  return (
    <section className="panel production-card">
      <div className="production-head"><div><StatusBadge tone="success">客户已接受报价 v3</StatusBadge><h2>{item.part}</h2><p>{item.customer} · {item.id} · {item.quantity} 件</p></div><button className="secondary-button" type="button" onClick={() => onSelect(item)}>查看完整询单</button></div>
      <div className="release-warning"><strong>第二次审核产生生产放行</strong><p>批准前请确认以下证据与客户接受的报价、最终图纸版本完全一致。</p></div>
      <div className="release-grid">
        <EvidenceLine ok label="客户接受" value="2026-07-12 16:48 · 正式报价 v3 · acceptance-msg-931" />
        <EvidenceLine ok label="采购合同 / PO" value="PO8821 · 金额与报价一致" />
        <EvidenceLine ok label="定金状态" value="30% 已到账 · 财务郭敏确认" />
        <EvidenceLine ok label="最终图纸" value="校准治具_最终版.pdf · SHA-256 已冻结" />
        <EvidenceLine ok label="材料与外协" value="6061-T6 有库存 · 硬质阳极供应商已确认" />
        <EvidenceLine ok label="生产与检验" value="机台窗口已预留 · 全尺寸报告方案已确认" />
      </div>
      <div className="production-footer"><label><input type="checkbox" /> 我已核对客户接受版本、最终图纸和所有放行前置条件</label><div><button className="secondary-button danger-outline" type="button">暂缓生产</button><button className="primary-button" type="button" disabled>固定老板身份放行</button></div></div>
    </section>
  );
}

function KnowledgeView({ documents, onUpload }: { documents: KnowledgeDocument[]; onUpload: () => void }) {
  return (
    <>
      <div className="knowledge-intro">
        <div><div className="eyebrow">受控检索增强</div><h2>上传资料不等于立即进入 RAG</h2><p>只有通过安全扫描、解析、切片和业务审核的有效版本，Agent 才能在回答中引用。</p></div>
        <button className="primary-button" type="button" onClick={onUpload}>+ 上传知识资料</button>
      </div>
      <div className="pipeline" aria-label="知识发布流程">
        {["隔离与扫描", "解析与切片", "业务负责人审核", "发布有效版本", "Agent 引用并留证"].map((step, index) => <div key={step}><span>{index + 1}</span><strong>{step}</strong>{index < 4 && <i>→</i>}</div>)}
      </div>
      <div className="boundary-grid">
        <article className="boundary-card safe-boundary"><span>可以进入知识库</span><strong>SOP、工艺能力说明、质量规范、商务政策、客服话术</strong><p>必须标注来源、负责人、适用范围、版本、生效和失效时间。</p></article>
        <article className="boundary-card stop-boundary"><span>默认禁止进入知识库</span><strong>客户图纸、询单附件、合同、联系人信息、未授权商业秘密</strong><p>这些内容只属于对应业务单据，不用于通用检索或模型训练。</p></article>
      </div>
      <section className="panel page-panel">
        <div className="panel-heading"><div><h2>知识资料</h2><p>{documents.length} 份文档 · 只展示最新和待处理版本</p></div><div className="mini-filters"><button className="filter-active" type="button">全部</button><button type="button">待审核</button><button type="button">已过期</button></div></div>
        <div className="table-wrap"><table className="data-table knowledge-table"><thead><tr><th>资料名称</th><th>分类 / 范围</th><th>版本</th><th>负责人</th><th>切片</th><th>状态</th><th>更新时间</th></tr></thead><tbody>{documents.map((doc) => <tr key={doc.id}><td><strong>{doc.title}</strong><span>{doc.id}</span></td><td><strong>{doc.category}</strong><span>{doc.scope}</span></td><td><code>{doc.version}</code></td><td>{doc.owner}</td><td>{doc.chunks || "—"}</td><td><StatusBadge tone={doc.state === "已发布" ? "success" : doc.state === "待审核" ? "warning" : "danger"}>{doc.state}</StatusBadge></td><td>{doc.updatedAt}</td></tr>)}</tbody></table></div>
      </section>
    </>
  );
}

function FactoryDataView() {
  return (
    <>
      <div className="data-banner"><div><StatusBadge tone="warning">尚未激活自动草案</StatusBadge><h2>先把经验变成有版本、有证据的结构化规则</h2><p>工厂主数据是价格、交期和风险判断的权威来源；RAG 只能解释，不能覆盖这些规则。</p></div><button className="primary-button" type="button">导入数据模板</button></div>
      <div className="factory-data-grid">{factoryDataGroups.map((group) => <article className="factory-data-card" key={group.name}><div><span className={`data-state data-state-${group.tone}`} /> <StatusBadge tone={group.tone}>{group.freshness}</StatusBadge></div><h3>{group.name}</h3><p>{group.detail}</p><dl><div><dt>有效记录</dt><dd>{group.count}</dd></div><div><dt>责任岗位</dt><dd>{group.owner}</dd></div></dl><button className="secondary-button full-button" type="button">查看字段模板</button></article>)}</div>
      <section className="panel api-boundary"><div><h2>接入边界</h2><p>前端页面已就绪，以下后端能力按安全顺序继续开放。</p></div><ol><li><span>1</span><div><strong>主数据导入与版本审批</strong><small>材料、机台、成本、产能、质量和商务规则</small></div><StatusBadge tone="warning">待建</StatusBadge></li><li><span>2</span><div><strong>真实计价与风险策略</strong><small>产生可解释的报价行和人工阻断原因</small></div><StatusBadge tone="warning">待建</StatusBadge></li><li><span>3</span><div><strong>历史询单回放</strong><small>验证价格误差、漏拦截和交期准确率</small></div><StatusBadge tone="neutral">随后</StatusBadge></li></ol></section>
    </>
  );
}

function AuditView() {
  return (
    <section className="panel page-panel">
      <div className="toolbar audit-toolbar"><label className="search-field"><span>筛选审计</span><input placeholder="操作者、询单号、动作或原因码" /></label><button className="secondary-button" type="button">导出当前结果</button></div>
      <div className="audit-list">{auditEvents.map((event, index) => <article key={`${event.time}-${event.target}`}><div className={event.result === "拒绝" ? "audit-mark audit-rejected" : "audit-mark"}>{index + 1}</div><time>{event.time}</time><div><strong>{event.action}</strong><p><code>{event.target}</code> · {event.actor}</p></div><div><span>原因码</span><code>{event.reason}</code></div><StatusBadge tone={event.result === "成功" ? "success" : "danger"}>{event.result}</StatusBadge></article>)}</div>
    </section>
  );
}

function InquiryDrawer({ item, onClose }: { item: InquiryRecord; onClose: () => void }) {
  return (
    <div className="drawer-layer" role="presentation">
      <button className="drawer-scrim" type="button" aria-label="关闭询单详情" onClick={onClose} />
      <aside className="inquiry-drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title">
        <header><div><span>{item.id}</span><h2 id="drawer-title">{item.part}</h2><p>{item.customer} · {item.contact}</p></div><button className="close-button" type="button" onClick={onClose} aria-label="关闭">×</button></header>
        <div className="drawer-status"><StatusBadge tone={item.tone}>{item.status}</StatusBadge><StatusBadge tone={item.priority === "紧急" ? "danger" : item.priority === "高" ? "warning" : "neutral"}>{item.priority}优先级</StatusBadge><span>负责人：{item.assignee}</span></div>
        <div className="drawer-callout"><strong>最后一条业务摘要</strong><p>{item.lastMessage}</p></div>
        <section className="drawer-section"><h3>确认要求</h3><dl className="requirements-grid"><div><dt>材料</dt><dd>{item.material}</dd></div><div><dt>数量</dt><dd>{item.quantity} 件</dd></div><div><dt>工艺</dt><dd>{item.process}</dd></div><div><dt>公差</dt><dd>{item.tolerance}</dd></div><div><dt>要求交期</dt><dd>{item.delivery}</dd></div><div><dt>来源</dt><dd>{item.source}</dd></div></dl></section>
        {(item.missingFields.length > 0 || item.riskReasons.length > 0) && <section className="drawer-section"><h3>需要关注</h3><div className="reason-list">{item.missingFields.map((reason) => <span className="reason-missing" key={reason}>缺失 · {reason}</span>)}{item.riskReasons.map((reason) => <span key={reason}>风险 · {reason}</span>)}</div></section>}
        <section className="drawer-section"><h3>询单附件</h3><p className="section-hint">只属于当前客户业务，不进入通用 RAG。</p><div className="attachment-list">{item.attachments.map((file) => <article key={file.name}><span>{file.type.slice(0, 3)}</span><div><strong>{file.name}</strong><small>{file.type} · {file.size}</small></div><StatusBadge tone="success">{file.state}</StatusBadge></article>)}</div></section>
        <section className="drawer-section"><h3>过程记录</h3><div className="timeline">{item.events.map((event) => <article key={`${event.time}-${event.title}`}><time>{event.time}</time><div><strong>{event.title}</strong><p>{event.detail}</p></div></article>)}</div></section>
        <footer><button className="secondary-button" type="button">转人工任务</button><button className="primary-button" type="button">继续处理</button></footer>
      </aside>
    </div>
  );
}

function UploadDialog({ onClose, onSave }: { onClose: () => void; onSave: (doc: KnowledgeDocument) => void }) {
  const [fileName, setFileName] = useState("");
  const [category, setCategory] = useState("工艺能力");
  const [owner, setOwner] = useState("");
  const [scope, setScope] = useState("客服、报价员");
  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fileName || !owner.trim()) return;
    onSave({ id: `KB-${String(Date.now()).slice(-4)}`, title: fileName, category, version: "v0.1", owner, updatedAt: "2026-07-13", state: "待审核", chunks: 0, scope });
  };
  return (
    <div className="modal-layer" role="presentation">
      <button className="modal-scrim" type="button" aria-label="关闭上传窗口" onClick={onClose} />
      <form className="upload-modal" role="dialog" aria-modal="true" aria-labelledby="upload-title" onSubmit={handleSubmit}>
        <header><div><div className="eyebrow">知识治理</div><h2 id="upload-title">上传 RAG 知识资料</h2><p>上传后先进入待审核，不会立即被 Agent 检索。</p></div><button className="close-button" type="button" onClick={onClose}>×</button></header>
        <label className="drop-zone"><input type="file" accept=".pdf,.doc,.docx,.xlsx,.csv,.md,.txt" onChange={(event) => setFileName(event.target.files?.[0]?.name ?? "")} /><span>{fileName ? "已选择" : "选择业务资料"}</span><strong>{fileName || "PDF、Word、Excel、CSV、Markdown 或纯文本"}</strong><small>客户图纸和询单附件请回到询单详情上传</small></label>
        <div className="form-grid"><label><span>资料分类</span><select value={category} onChange={(event) => setCategory(event.target.value)}><option>工艺能力</option><option>质量规范</option><option>商务政策</option><option>客服话术</option><option>包装运输</option></select></label><label><span>业务负责人</span><input required value={owner} onChange={(event) => setOwner(event.target.value)} placeholder="例如：质量部 · 孙工" /></label><label><span>可见范围</span><select value={scope} onChange={(event) => setScope(event.target.value)}><option>客服、报价员</option><option>全员</option><option>客服</option><option>老板、报价员</option></select></label><label><span>生效版本</span><input value="v0.1（待审核）" disabled /></label></div>
        <div className="upload-policy"><strong>提交即确认</strong><ul><li>资料已获授权，不包含客户隐私或未授权图纸；</li><li>负责人将核对内容、适用范围和有效期；</li><li>解析失败或来源冲突时保持不可检索。</li></ul></div>
        <footer><button className="secondary-button" type="button" onClick={onClose}>取消</button><button className="primary-button" type="submit" disabled={!fileName || !owner.trim()}>保存为待审核</button></footer>
      </form>
    </div>
  );
}

export function AdminConsole() {
  const [active, setActive] = useState<NavKey>("dashboard");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [selectedInquiry, setSelectedInquiry] = useState<InquiryRecord | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [knowledgeDocuments, setKnowledgeDocuments] = useState(initialKnowledgeDocuments);
  const [toast, setToast] = useState("");

  const saveKnowledge = (document: KnowledgeDocument) => {
    setKnowledgeDocuments((current) => [document, ...current]);
    setUploadOpen(false);
    setToast(`${document.title} 已保存为待审核记录`);
  };

  return (
    <div className="app-shell">
      <Sidebar active={active} open={sidebarOpen} onSelect={setActive} onClose={() => setSidebarOpen(false)} />
      <main className="main-content">
        <SectionHeader active={active} onMenu={() => setSidebarOpen(true)} />
        <div className="content-area">
          {active === "dashboard" && <Dashboard onSelect={setSelectedInquiry} onNavigate={setActive} />}
          {active === "inquiries" && <InquiriesView onSelect={setSelectedInquiry} />}
          {active === "tasks" && <TasksView />}
          {active === "quote-review" && <QuoteReviewView onSelect={setSelectedInquiry} />}
          {active === "production-review" && <ProductionReviewView onSelect={setSelectedInquiry} />}
          {active === "knowledge" && <KnowledgeView documents={knowledgeDocuments} onUpload={() => setUploadOpen(true)} />}
          {active === "factory-data" && <FactoryDataView />}
          {active === "audit" && <AuditView />}
        </div>
      </main>
      {selectedInquiry && <InquiryDrawer item={selectedInquiry} onClose={() => setSelectedInquiry(null)} />}
      {uploadOpen && <UploadDialog onClose={() => setUploadOpen(false)} onSave={saveKnowledge} />}
      {toast && <div className="toast" role="status"><span>✓</span>{toast}<button type="button" onClick={() => setToast("")}>关闭</button></div>}
    </div>
  );
}

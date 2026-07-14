export type NavKey =
  | "dashboard"
  | "inquiries"
  | "tasks"
  | "quote-review"
  | "production-review"
  | "knowledge"
  | "factory-data"
  | "audit";

export type Tone = "neutral" | "info" | "warning" | "danger" | "success" | "violet";

export interface InquiryRecord {
  id: string;
  customer: string;
  contact: string;
  source: string;
  part: string;
  material: string;
  quantity: number;
  process: string;
  tolerance: string;
  delivery: string;
  status: string;
  tone: Tone;
  priority: "普通" | "高" | "紧急";
  assignee: string;
  receivedAt: string;
  lastMessage: string;
  riskReasons: string[];
  missingFields: string[];
  attachments: Array<{ name: string; type: string; size: string; state: string }>;
  events: Array<{ time: string; title: string; detail: string }>;
}

export interface KnowledgeDocument {
  id: string;
  title: string;
  category: string;
  version: string;
  owner: string;
  updatedAt: string;
  state: "已发布" | "待审核" | "解析失败" | "已过期";
  chunks: number;
  scope: string;
}

export const navItems: Array<{ key: NavKey; label: string; short: string; count?: number }> = [
  { key: "dashboard", label: "工作台", short: "工" },
  { key: "inquiries", label: "询单中心", short: "询", count: 12 },
  { key: "tasks", label: "人工任务", short: "任", count: 5 },
  { key: "quote-review", label: "报价一审", short: "一", count: 2 },
  { key: "production-review", label: "生产二审", short: "二", count: 1 },
  { key: "knowledge", label: "RAG 知识库", short: "知", count: 3 },
  { key: "factory-data", label: "工厂主数据", short: "数" },
  { key: "audit", label: "审计记录", short: "审" },
];

export const inquiries: InquiryRecord[] = [
  {
    id: "RFQ-260713-042",
    customer: "合肥精锐自动化",
    contact: "王工 · 138****2106",
    source: "企业微信",
    part: "铝合金视觉支架",
    material: "6061-T6",
    quantity: 120,
    process: "3 轴铣削",
    tolerance: "待确认",
    delivery: "2026-07-25",
    status: "待补资料",
    tone: "warning",
    priority: "高",
    assignee: "林晓",
    receivedAt: "今天 10:42",
    lastMessage: "客户只提供了 STEP，希望 12 天内交付，尚未说明关键尺寸公差。",
    riskReasons: ["公差未确认", "仅有 3D 模型", "交期需核实产能"],
    missingFields: ["关键尺寸公差", "表面处理", "2D 检验标注"],
    attachments: [
      { name: "视觉支架_V3.step", type: "STEP", size: "4.8 MB", state: "已扫描" },
    ],
    events: [
      { time: "10:42", title: "收到客户询单", detail: "企业微信消息已幂等入库" },
      { time: "10:43", title: "附件归档完成", detail: "SHA-256 校验通过，绑定当前客户" },
      { time: "10:44", title: "进入待补资料", detail: "发现 3 项必要信息缺失" },
    ],
  },
  {
    id: "RFQ-260713-039",
    customer: "苏州远恒精密",
    contact: "赵女士 · 186****9021",
    source: "邮件",
    part: "POM 定位块",
    material: "POM-C 黑色",
    quantity: 80,
    process: "3 轴铣削",
    tolerance: "平面度 0.02 mm",
    delivery: "2026-07-22",
    status: "人工评估",
    tone: "danger",
    priority: "紧急",
    assignee: "周工",
    receivedAt: "今天 09:18",
    lastMessage: "薄壁区域和平面度要求超出已验证自动报价边界，等待工艺确认装夹方案。",
    riskReasons: ["平面度 0.02 mm", "薄壁变形风险", "交付期紧"],
    missingFields: [],
    attachments: [
      { name: "定位块.pdf", type: "PDF", size: "1.2 MB", state: "已扫描" },
      { name: "定位块.x_t", type: "Parasolid", size: "3.1 MB", state: "已扫描" },
    ],
    events: [
      { time: "09:18", title: "收到邮件询单", detail: "2 个附件已归档" },
      { time: "09:22", title: "要求确认完成", detail: "图模版本一致" },
      { time: "09:22", title: "转人工评估", detail: "命中薄壁和高平面度阻断规则" },
    ],
  },
  {
    id: "RFQ-260712-116",
    customer: "无锡科创装备",
    contact: "陈工 · 159****7732",
    source: "客服录入",
    part: "304 精密传动轴",
    material: "SUS304",
    quantity: 40,
    process: "数控车削",
    tolerance: "轴径 ±0.01 mm",
    delivery: "2026-07-30",
    status: "报价一审",
    tone: "violet",
    priority: "高",
    assignee: "徐敏",
    receivedAt: "昨天 16:35",
    lastMessage: "人工报价草案 ¥18,640，等待老板核对材料价、工时与毛利。",
    riskReasons: ["精密轴径", "全尺寸报告"],
    missingFields: [],
    attachments: [
      { name: "传动轴_R2.pdf", type: "PDF", size: "890 KB", state: "已扫描" },
      { name: "全尺寸报告模板.xlsx", type: "Excel", size: "76 KB", state: "已扫描" },
    ],
    events: [
      { time: "昨天 16:35", title: "客服录入询单", detail: "客户资料已核验" },
      { time: "昨天 17:12", title: "人工计价完成", detail: "规则版本 pricing-2026.07-a" },
      { time: "今天 08:56", title: "提交报价一审", detail: "报价版本 v2" },
    ],
  },
  {
    id: "RFQ-260712-109",
    customer: "南京启航机器人",
    contact: "李工 · 177****1149",
    source: "企业微信",
    part: "末端法兰盘",
    material: "7075-T651",
    quantity: 24,
    process: "3 轴铣削 + 阳极氧化",
    tolerance: "±0.05 mm",
    delivery: "2026-08-02",
    status: "等待客户",
    tone: "info",
    priority: "普通",
    assignee: "林晓",
    receivedAt: "昨天 13:20",
    lastMessage: "正式报价 v1 已送达，等待客户确认；有效期至 7 月 20 日。",
    riskReasons: [],
    missingFields: [],
    attachments: [
      { name: "法兰盘.zip", type: "ZIP", size: "6.4 MB", state: "已扫描" },
    ],
    events: [
      { time: "昨天 13:20", title: "收到企业微信询单", detail: "渠道消息 msg-21889" },
      { time: "昨天 15:40", title: "老板一审通过", detail: "冻结正式报价 v1" },
      { time: "昨天 15:42", title: "报价送达", detail: "专用渠道回执 wecom-8812" },
    ],
  },
  {
    id: "RFQ-260711-087",
    customer: "常州德森医疗",
    contact: "顾女士 · 133****4530",
    source: "邮件",
    part: "设备校准治具",
    material: "6061-T6",
    quantity: 12,
    process: "铣削 + 硬质阳极",
    tolerance: "±0.03 mm",
    delivery: "2026-08-06",
    status: "生产二审",
    tone: "success",
    priority: "高",
    assignee: "徐敏",
    receivedAt: "7 月 11 日",
    lastMessage: "客户已接受正式报价 v3，合同、定金和最终图纸均已核验，等待老板二审。",
    riskReasons: ["医疗行业用途", "关键尺寸报告"],
    missingFields: [],
    attachments: [
      { name: "校准治具_最终版.pdf", type: "PDF", size: "2.4 MB", state: "已扫描" },
      { name: "采购合同_PO8821.pdf", type: "PDF", size: "420 KB", state: "已扫描" },
    ],
    events: [
      { time: "7 月 12 日", title: "客户接受报价", detail: "接受正式报价 v3" },
      { time: "今天 09:05", title: "生产资料核验完成", detail: "6 项放行前置条件全部满足" },
      { time: "今天 09:06", title: "提交生产二审", detail: "仅固定老板可操作" },
    ],
  },
  {
    id: "RFQ-260710-064",
    customer: "昆山迈拓科技",
    contact: "何工 · 189****6255",
    source: "客服录入",
    part: "不锈钢传感器座",
    material: "SUS316L",
    quantity: 200,
    process: "车铣复合",
    tolerance: "±0.02 mm",
    delivery: "2026-08-10",
    status: "生产已放行",
    tone: "success",
    priority: "普通",
    assignee: "周工",
    receivedAt: "7 月 10 日",
    lastMessage: "老板二审已批准，生产交接单 PR-260713-009 已生成。",
    riskReasons: ["外协钝化"],
    missingFields: [],
    attachments: [
      { name: "传感器座_final.step", type: "STEP", size: "3.9 MB", state: "已扫描" },
    ],
    events: [
      { time: "昨天 14:18", title: "客户接受报价", detail: "接受正式报价 v2" },
      { time: "今天 08:42", title: "老板二审通过", detail: "生产放行 PR-260713-009" },
      { time: "今天 08:45", title: "等待生产确认接收", detail: "交接消息已进入 outbox" },
    ],
  },
];

export const manualTasks = [
  { id: "TASK-284", title: "确认 POM 薄壁装夹方案", inquiry: "RFQ-260713-039", owner: "周工", due: "今天 11:30", level: "逾期 18 分钟", tone: "danger" as Tone },
  { id: "TASK-281", title: "核实 6061 材料到货时间", inquiry: "RFQ-260713-042", owner: "采购 · 唐敏", due: "今天 13:00", level: "剩余 1 小时", tone: "warning" as Tone },
  { id: "TASK-279", title: "复核全尺寸报告工时", inquiry: "RFQ-260712-116", owner: "质量 · 孙工", due: "今天 14:30", level: "剩余 2.5 小时", tone: "neutral" as Tone },
  { id: "TASK-272", title: "处理客户对包装方式的补充", inquiry: "RFQ-260712-109", owner: "林晓", due: "今天 16:00", level: "等待客户", tone: "info" as Tone },
];

export const initialKnowledgeDocuments: KnowledgeDocument[] = [
  { id: "KB-018", title: "CNC 铣削通用能力说明", category: "工艺能力", version: "v2.3", owner: "工艺部 · 周工", updatedAt: "2026-07-08", state: "已发布", chunks: 42, scope: "客服、报价员" },
  { id: "KB-017", title: "检验报告与证书服务说明", category: "质量规范", version: "v1.6", owner: "质量部 · 孙工", updatedAt: "2026-07-05", state: "已发布", chunks: 28, scope: "全员" },
  { id: "KB-016", title: "国内客户付款与开票政策", category: "商务政策", version: "v4.1", owner: "财务 · 郭敏", updatedAt: "2026-07-01", state: "已发布", chunks: 19, scope: "客服、销售" },
  { id: "KB-015", title: "客服常见问题与禁止承诺", category: "客服话术", version: "v1.8", owner: "客服主管 · 徐敏", updatedAt: "2026-06-28", state: "待审核", chunks: 35, scope: "客服" },
  { id: "KB-012", title: "2025 版包装规范", category: "包装运输", version: "v1.0", owner: "仓储 · 吴强", updatedAt: "2025-12-12", state: "已过期", chunks: 16, scope: "全员" },
];

export const auditEvents = [
  { time: "10:44:18", actor: "system:risk-router", action: "询单转为待补资料", target: "RFQ-260713-042", reason: "missing_requirements", result: "成功" },
  { time: "10:43:56", actor: "customer:cus-1182", action: "附件归档", target: "视觉支架_V3.step", reason: "sha256_verified", result: "成功" },
  { time: "10:18:03", actor: "owner:boss-001", action: "批准报价一审", target: "RFQ-260712-113 / quote-v2", reason: "margin_verified", result: "成功" },
  { time: "10:05:41", actor: "staff:lin-xiao", action: "尝试标记报价已送达", target: "RFQ-260712-109", reason: "actor_forbidden", result: "拒绝" },
  { time: "09:22:36", actor: "system:risk-router", action: "转人工评估", target: "RFQ-260713-039", reason: "thin_wall + flatness", result: "成功" },
  { time: "09:06:12", actor: "staff:xu-min", action: "提交生产二审", target: "RFQ-260711-087 / quote-v3", reason: "prerequisites_complete", result: "成功" },
];

export const factoryDataGroups = [
  { name: "材料目录", count: 0, owner: "采购 / 报价", freshness: "未导入", detail: "牌号、状态、毛坯、库存、价格来源和有效期", tone: "warning" as Tone },
  { name: "机台与工艺", count: 0, owner: "工艺 / 生产", freshness: "未导入", detail: "行程、轴数、材料、尺寸、精度和已验证证据", tone: "warning" as Tone },
  { name: "成本规则", count: 0, owner: "老板 / 财务", freshness: "未批准", detail: "材料、编程、装夹、机时、外协、质检和毛利", tone: "danger" as Tone },
  { name: "产能快照", count: 0, owner: "生产计划", freshness: "未接数据源", detail: "库存、设备日历、排产、维护和外协周期", tone: "danger" as Tone },
  { name: "质量边界", count: 0, owner: "质量 / 工艺", freshness: "未批准", detail: "公差、粗糙度、量测能力、证书和硬阻断条件", tone: "warning" as Tone },
  { name: "商务规则", count: 0, owner: "老板 / 财务", freshness: "未批准", detail: "税运、付款、最低收费、折扣和报价有效期", tone: "warning" as Tone },
];

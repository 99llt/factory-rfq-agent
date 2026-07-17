# 基础架构

## 形态

当前采用模块化单体。`InquiryModule` 是权威领域写入口；生产调用由 `DurableInquiryModule` 在同一事务中组合业务状态、持久化幂等、审计和 outbox。HTTP、网页后台、渠道、RAG 和模型都不能直接修改 `Inquiry`。

```mermaid
flowchart LR
    OWNER["老板后台 /owner"] --> HTTP["FastAPI Adapter"]
    KWEB["RAG 资料界面 /knowledge"] --> HTTP
    DEMO["独立客户测试 /demo"] --> DAPI["Demo API"]
    DAPI --> WORK["询单 Worker / 图纸 Worker"]
    WORK --> TWS["追加式 TrialWorkspace"]
    HTTP --> TWS
    CH["微信/企微 Adapter（待接）"] --> HTTP
    HTTP --> AUTH["JWT 鉴权与接口权限"]
    AUTH --> DUR["DurableInquiryModule"]
    DUR --> MOD["InquiryModule"]
    DUR --> UOW["SQLAlchemy Unit of Work"]
    MOD --> UOW
    UOW --> PG["PostgreSQL"]
    UOW --> IO["command inbox / audit / outbox"]
    IO --> DISPATCH["Outbox Dispatcher"]
    DISPATCH --> CH
    HTTP --> ARCHIVE["FileArchive"]
    ARCHIVE --> S3["MinIO / S3 quarantine"]
    ARCHIVE --> AV["ClamAV"]
    ARCHIVE --> REG["不可变附件回执登记"]
    REG --> PG
    HTTP --> KMOD["KnowledgeDocumentModule（老板审核发布）"]
    KMOD --> KWORK["PostgreSQL 异步任务"]
    KWORK --> KAI["DeepSeek 分类 / 本地 BGE 向量"]
    KMOD --> KPG["pgvector / 五类结构化台账"]
    RAG["仅检索已发布资料的 RAG"] -.带来源回答.-> HTTP
```

## 模块职责

- `domain/model.py`：只包含领域事实和值对象，不依赖 Web 或数据库。
- `domain/commands.py`：调用方能够表达的有类型业务意图。
- `application/inquiry_module.py`：状态转换、角色权限、版本关联和审计不变量。
- `application/durable_inquiry_module.py`：把领域命令、持久化 inbox、结果快照和 outbox 放在一个事务中。
- `application/outbox_dispatcher.py`：按 at-least-once 语义投递消息；消费者必须按 `message_id` 幂等。
- `application/ports.py`：询单核心持久化 Seam 的最小 Interface；独立知识模块的窄端口位于 `knowledge/ports.py`。
- `persistence/`：SQLAlchemy Repository、事务边界、追加式审计、过程快照历史和迁移模型。
- `security/`：JWT 验签并将可信 claims 翻译为领域 `Actor`；老板角色和报价送达渠道分别绑定不同的固定 subject。
- `files/`：任意格式原件的隔离归档、哈希验证、病毒扫描、大小限制和不可变附件回执。每个回执绑定目标客户；询单接口只接收附件 ID，再由服务端按客户归属解析权威元数据。
- `adapters/memory.py`：单元测试和快速冒烟使用的 Repository Adapter。
- `api/app.py`：把 HTTP 输入翻译为领域命令，不持有业务规则。
- `knowledge/`：资料解析、异步处理、老板审核发布、RAG 检索和五类主数据读接口；不依赖询单权限模型。
- `frontend/`：明确提供三个入口：`/demo` 是独立客户模拟渠道，`/owner` 是固定老板的询单确认、待办、双审核、运行诊断与 Token 后台，`/knowledge` 是独立 RAG 资料管理；`/usage` 只兼容进入老板后台的 Token 栏目。界面通过 API 读取真实试运行数据，不使用静态业务 fixture。

本地试运行中，Demo 与老板后台共享追加式 `TrialWorkspace`：客户消息经 Worker 处理后，老板可在同一会话中查看询单候选、AgentRun、节点、Evidence、Token、人工评价和 dry-run 重放。该工作区用于接通与验证 Agent 链路；报价一审、客户接受和生产二审仍由服务端命令与固定老板权限控制，不能由模型或浏览器直接越过。

## 当前聚合模型

```mermaid
classDiagram
    class Inquiry {
      id
      status
      version
      customer_ref
    }
    class ArchivedAttachmentRef
    class RequirementSet
    class RiskAssessment
    class QuoteDraft
    class FormalQuote
    class ReviewRecord
    class CustomerAcceptance
    class ProductionRelease
    class ProductionReleaseRevocation
    class AuditEvent

    Inquiry "1" o-- "0..*" ArchivedAttachmentRef
    Inquiry "1" o-- "0..1" RequirementSet
    Inquiry "1" o-- "0..1" RiskAssessment
    Inquiry "1" o-- "0..*" QuoteDraft
    Inquiry "1" o-- "0..1" FormalQuote
    Inquiry "1" o-- "0..*" ReviewRecord
    Inquiry "1" o-- "0..1" CustomerAcceptance
    Inquiry "1" o-- "0..1" ProductionRelease
    Inquiry "1" o-- "0..*" ProductionReleaseRevocation
    Inquiry "1" o-- "1..*" AuditEvent
```

报价草案按版本追加保存；`FormalQuote` 冻结老板第一次审核批准的准确草案快照。生产放行撤销以新事实追加，不能删除原放行。当前仍用一个合并的 `RequirementSet` 跑通主流程，多零件、数量梯度和完整几何/质量字段需要在拿到工厂真实样本后扩展。

## 当前持久化表

- `inquiries`
- `audit_events`
- `command_inbox`（幂等）
- `outbox_events`（可靠渠道发送）
- `archived_attachments`（已接受/拒绝的最终归档回执；数据库禁止更新和删除）
- `process_instances`（过程实体当前快照）
- `process_events`（过程实体追加式版本历史）
- `knowledge_documents` / `knowledge_document_versions`（原件元数据与不可变版本）
- `knowledge_processing_jobs`（PostgreSQL 可并发领取的异步任务）
- `knowledge_chunks`（带来源、审核状态和 pgvector 向量的 RAG 片段）
- `structured_fact_candidates`（AI 原始草稿与老板审核结果）
- `materials` / `material_prices`（材料与价格版本台账）
- `machine_capabilities` / `process_capabilities`（设备与工艺能力版本台账）
- `quality_boundaries`（质量边界版本台账）

`Inquiry` 当前以带版本的完整 JSON 快照持久化，审计历史独立追加保存。要求修订、文件处理、人工待办、计价运行、报价发送、客户决定和生产交接使用通用过程实例与事件表。后续在真实查询与报表需求明确后，再把 `InquiryItem`、报价行等读热点投影为独立关系表，避免过早固化错误字段。

## 安全失败原则

- 没有可信 JWT 配置时拒绝身份认证；
- 没有完成数据库迁移时 readiness 失败；
- 文件扫描不可用时原件停留在隔离区，不进入 accepted；
- 工厂能力、成本或质量规则未知时只转人工；
- 产能快照过期时不自动承诺交期；
- 没有客户接受和老板第二次审核时不形成生产放行。

## Agent 分层与依赖方向

Agent 位于权威询单核心之上，只能产生辅助决定，不得直接修改 `Inquiry`。代码按五个独立 seam 组织：

```text
factory_rfq/agent/
  contracts.py              # 中立 typed Interface
  main.py                   # ConversationApplication 门面，仅依赖 contracts
  orchestration/            # 有界 Loop、Policy Gate、Verifier
  skills/                   # 纯业务判断，仅依赖 contracts
  tools/                    # 外部能力 Adapter
factory_rfq/bootstrap.py    # 唯一组合根
```

允许的依赖方向是 `bootstrap -> main/orchestration/skills/tools -> contracts`。`main` 只持有注入的编排 Interface；`orchestration`、`skills` 只依赖 contracts，`skills` 与 `tools` 互不可见。tools 通过注入的读接口访问核心，不得反向依赖 bootstrap、API 或持久化实现；`domain`、`application`、`persistence`、`files`、`security` 和 `adapters` 不能反向依赖 Agent。上述规则由覆盖标准库、第三方包和项目内模块的 AST 架构测试持续检查。

Agent 的公开 Interface 只有 `handle(trigger) -> outcome`。触发类型与 skill 在顶层 `bootstrap.py` 通过 typed route 显式绑定，启动时检查是否完整，运行时不扫描或猜测 skill。当前实现使用询单 ID 和版本读取最小上下文：工具返回其他询单的上下文时 fail-closed；版本漂移直接返回 `SUPERSEDED`；缺失字段形成 `REQUEST_INFORMATION`；其他路径在 manual-only 阶段转人工。具体 skill 与 tool 只在组合根装配，因此替换解析模型、RAG 或渠道 Adapter 不需要修改 skill 或 main。

文字询盘 Agent 的实际调用顺序是：`ConversationAgent` 调用模型并逐次记录 Token/重试 → `ConversationIntakeSkill` 同时解释候选事实和类型化 `PlannerDecision` → Policy Gate 校验计划与预算 → 按计划执行工艺、质量、交期、报价准备和回复 Skill → 每个 Skill 及其只读 Tool 先授权、后执行、再由 Verifier 校验 → 最终发送政策决定自动补问、形成带证据的老板审核草案或转老板。一次询盘最多可为三个不同 Skill 生成各自的类型化只读请求，每个请求都独立经过 Policy 与 Tool Verifier。模型只能选择封闭 Skill 名称，不能生成 Tool 名、函数参数或权威命令；Loop 只持有 `FactoryInquiryTool` 这个只读 Interface，因此没有确认要求、创建报价、审核或生产放行权限。

默认单次运行最多 5 个 Skill、3 个 Tool、2 次模型调用、10,000 Token 和 45 秒；DeepSeek 单次输出另有 1,200 Token 硬上限。每次模型调用前都会保守预留输入 Token，并按剩余额度动态降低输出上限；thinking/格式重试会再次检查。Tool 与 Skill 返回后也会重新检查时限。预算耗尽、计划缺少高风险必需 Skill、Tool 越权、上下文版本不符、Evidence 缺失或回复包含未经批准的价格/交期/质量承诺时统一 fail-closed 转老板；Tool Evidence 只有验证通过后才能进入当前运行日志。每次运行追加 `planner_decision_validated`、`loop_budget_evaluated`、`step_policy_evaluated`、`tool_policy_evaluated`、`skill_step_executed`、`step_verified` 和 `loop_completed` 节点；这些是结构化观察，不包含客户原文、密钥或隐藏思维过程。

详细规则与持续评测说明见 [受控 Agent Loop 规格](specs/controlled-agent-loop.md)。

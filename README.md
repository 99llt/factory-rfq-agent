# 工厂询单 Agent

面向单家机加工工厂的询单、报价与双审核系统。采用模块化单体：询单核心持有权威业务状态，网页后台、渠道、RAG、模型、数据库和文件存储通过 Adapter 接入。

当前本地试运行明确分为三个入口：访客在 `/demo`（根路径 `/` 同页）提交文字询盘和图纸；老板在 `/owner` 确认询单、处理待办、审核报价与生产放行，并查看运行记录、评价重放和 Token 用量；资料在 `/knowledge` 上传、审核、发布并验证 RAG。三者接入同一套模块化单体和追加式试运行数据，不是三套互不相通的演示页面。`/usage` 仅是老板后台 Token 栏目的兼容入口，不算第四个平台。

## 当前完成范围

- PostgreSQL/SQLAlchemy 持久化、Alembic 迁移、事务 Unit of Work 和乐观版本控制；
- 持久化命令幂等 inbox、不可覆盖审计历史和事务 outbox；
- JWT Bearer 鉴权、固定老板身份约束和接口级角色权限；
- MinIO/S3 隔离归档、流式 SHA-256、ClamAV 扫描和可配置上传大小上限；上传结果登记为不可修改的服务端回执，询单接口只接受附件 ID，不能由调用方伪造哈希或存储地址；
- 信息完整性、风险分流、报价草案、老板一审、客户接受、老板二审和生产放行；
- 已放行后的带证据撤销，不删除原放行事实；
- 报价送达只能由配置的专用渠道 Adapter subject 携带外部回执确认；人工角色和其他 `SYSTEM` subject 都不能直接标记“已发送”；
- 要求修订、文件处理、人工待办、计价运行、报价发送、客户决定和生产交接等过程实体及追加式历史；
- 版本化材料、机台、成本、产能和质量能力模型；未知或过期数据默认转人工；
- 覆盖完整询单命令链的 FastAPI 接口；内存 Adapter 仅用于快速测试。
- 独立客户 Demo 通过 Demo API、询盘 Worker 和图纸 Worker 接真实 Agent 链路，不使用前端演示数据；文字链路已通过只读 Tool 接入已发布材料、材料价、机台、工艺、质量和 RAG，成本、产能、交期 Provider 缺失时会明确转人工，绝不补造数据。
- 类型化 Planner、工艺/质量/交期/报价准备/回复五类 Skill、统一 Tool Policy Gate、逐步 Verifier，以及带 Skill/Tool/模型 Token 硬预算的受控 Agent Loop；一次询盘可让至多三个不同 Skill 分别读取工厂证据，未经验证的 Evidence 不进入日志，每一步都可回放，不在黑盒中运行。

风险分流策略通过 `FACTORY_RISK_POLICY` 配置：`manual-only`（默认）在录入并由工厂批准真实能力、成本、产能和质量规则前只做资料收集与人工辅助，不向客户自动给出正式价格或交期；`conservative` 启用内置保守规则，材料、数量齐全且未触发高精度/急交期/非标准工艺的询单判为低风险，其余仍转人工。业务资料收集见 [业务资料收集清单](docs/business-data-collection-checklist.md)。

试运行链路还有两个面向演示的行为开关：`FACTORY_TRIAL_AUTO_CONFIRM_REQUIREMENTS=true` 时，信息齐全且无冲突的常规询单在 Agent 运行结束后自动确认候选要求；直接 Kimi 链路为了保证客户回复与老板后台同步，会强制启用同一自动确认行为，即使该开关为 `false`。冲突、未知值和报价审核仍必须人工；图纸复核项按“零件+字段”归组，同一零件的螺纹、尺寸公差、形位公差或表面处理合并为一个复核项一次确认，真冲突与阻断项保持逐条处理。

## 目录

```text
backend/
  src/factory_rfq/
    domain/       # 领域模型和有类型命令
    application/  # InquiryModule、持久化命令包装与 outbox 调度
    agent/        # contracts、main 门面、受控 orchestration、纯 skills 与 tools
    persistence/  # SQLAlchemy Repository、UoW、inbox/outbox、过程历史
    security/     # JWT 身份认证
    files/        # S3/MinIO、哈希、隔离区和 ClamAV
    adapters/     # 内存测试 Adapter
    api/          # FastAPI 薄适配层
  tests/          # 通过 InquiryModule Interface 验证业务行为
docs/
  adr/            # 重要架构决策
  research/       # 行业与开源项目调研
frontend/         # React/TypeScript 客户 Demo、老板后台与 RAG 资料界面
CONTEXT.md        # 项目统一领域语言
```

## 知识资料管理

知识资料管理是独立的管理子系统，不是询盘测试台。首版接口不登录，只适合管理员电脑或受信内网，不能直接暴露到公网。上传时先选工艺技术、质量规范、设备材料、报价商务、包装物流或其他大类；后台 Worker 再做格式清洗、DeepSeek 细分类、本地 BGE 向量化和结构化候选提取。所有 AI 结果必须审核后才能发布。

PostgreSQL 会通过迁移启用 `pgvector`，知识向量固定使用 `BAAI/bge-small-zh-v1.5` 的 512 维输出。材料、材料价格、设备能力、工艺能力、质量边界写入独立台账；适合语义检索的段落进入 RAG。后台问答只读取已发布版本，没有足够证据时拒答并返回来源。

主要接口位于 `/api/v1/knowledge`：

- `GET /documents`：读取数据库中的知识资料列表；
- `POST /documents`：上传新资料；
- `POST /documents/{id}/versions`：上传新版本；
- `GET /documents/{id}/review`：查看 AI 草稿和冲突；
- `POST /documents/{id}/publish`：逐条确认/修改/忽略 RAG 片段和结构化候选，并确认资料属于工厂通用知识后发布；
- `POST /documents/{id}/retry`、`/deactivate`：重试失败任务或停用资料；
- `POST /answers/preview`：测试带来源的 RAG 回答。

管理前端支持上传资料、自动刷新处理状态、逐段审核 RAG、处理结构化台账冲突、发布/停用、上传新版本，以及带引用的问答验证。知识资料页面首版无需登录，仅限管理员电脑或可信内网；它不属于独立客户 Demo 的公开入口。

安装知识处理依赖并启动任务 Worker：

```powershell
python -m pip install -e "backend[dev,knowledge]"
$env:FACTORY_DEEPSEEK_API_KEY = "<从密钥系统注入>"
factory-rfq-knowledge-worker
```

可用的五类台账导入示例在 [docs/templates/knowledge](docs/templates/knowledge)，完整设计见 [知识资料系统规格](docs/specs/knowledge-document-system.md)，行业格式依据见 [机加工资料格式调研](docs/research/machining-document-formats.md)。

`data/seed-knowledge/` 提供一套可直接演示的机加工厂主数据（材料、材料价、设备、工艺能力、质量边界五类台账加一份只进 RAG 的报价商务规则），通过 `python scripts/seed-master-data.py` 走正式“提交→处理→审核→发布”管道注入：结构化行发布进五类台账，文本切块进 RAG，与界面手动上传审核的数据完全同构。重复运行按文件哈希和业务键跳过，不会生成重复记录。

## 本地运行

### 三个试运行入口

演示页只有客户聊天界面，访客可以自由输入文字询盘或上传测试图纸，并真实调用当前询单 Agent。收到带图纸的询盘后会同时启动两条链路：文字链路立即理解客户已经提供的内容；图纸链路默认由 Kimi 对每个完整图纸页做一次事实提取，不在该调用中做工艺、成本或报价分析。高置信且带图片坐标的可读事实直接进入询盘上下文；局部无法可靠识别的制造标注单独进入老板待办并保留坐标，不会丢弃同一张图上已经读出的事实；受控文件章等管理信息不作为制造事实。图纸完成后会自动追加一次后续 AgentRun，由询单模型结合客户信息和图纸事实判断是否仍需追问。资料完整后再使用独立提示词调用一次 Kimi 做工艺分析；闲聊不会重复调用，客户修改数量、交期等需求时会重新判断并更新分析。客户无需停留在页面等待图纸解析。每个浏览器使用独立匿名会话；尚未提交分析的页面临时上传副本最多保留 24 小时，也可以立即清空。图纸一旦提交给 DrawingVisionAgent，就会先写入 accepted 归档；为支持证据复核、失败诊断和重放，即使分析失败、尚未发送询盘或点击“重新开始”，该归档及验证记录也会继续保留。只允许上传脱敏或已获授权并明确同意上述留存规则的测试资料。演示链路不会发送正式报价或触发生产放行。

外部视觉成本采用硬限制：默认 M1/M2 链路每个已接受图纸任务最多处理 12 页、执行 20 次模型完成尝试和 8 次受控复核。M2 只补读失败或不完整的局部区域，不执行整页遗漏重扫；局部失败时保留其他区域的已识别事实，并在 Drawing IR 中记录失败坐标和不确定性。若 Worker 在调用后崩溃或租约失效，自动领取不会再次调用供应商，任务会失败并要求显式重试；重试会重新预留预算。默认每日池为 1000 次，可在 `.env.demo` 中下调；超过任一上限时停止继续调用，不会在后台无界追加费用。

首次运行先复制演示配置。模板已预填 Kimi K2.6、Moonshot 地址和对应 API profile；默认图纸链路由 M1 建立页面区域图，再由 M2 读取各制造区域并直接形成最终 Drawing IR，不执行 M3。`FACTORY_DEEPSEEK_MODEL` 仅用于询单客服理解客户信息、判断缺失与冲突和生成自然追问。需在本机分别填写 `FACTORY_DRAWING_VISION_API_KEY` 和 `FACTORY_DEEPSEEK_API_KEY`，不会静默退回其他模型：

```powershell
Copy-Item .env.demo.example .env.demo
# 编辑 .env.demo，只在本机填入 Kimi（读图/工艺分析）和 DeepSeek（询单客服）API Key
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-demo.ps1
```

该命令统一启动五个进程：`trial_worker`、`drawing_worker`、`demo_api`、`owner_api` 和 `frontend`。其中 `owner_api` 是同一套单体后端的老板接口，不是新增微服务，并且默认只监听本机 `127.0.0.1`。首次使用前需在 `.env.demo` 配置 `FACTORY_OWNER_PASSWORD` 和 `FACTORY_OWNER_SESSION_KEY`。

- 独立客户测试 Demo：`http://127.0.0.1:3010/demo`（根路径 `/` 是同一页面）；
- 老板后台：`http://127.0.0.1:3010/owner`；
- RAG 资料界面：`http://127.0.0.1:3010/knowledge`；
- 旧地址 `http://127.0.0.1:3010/usage` 仍可进入同一老板后台的 Token 页面，只用于兼容收藏夹。

客户从 Demo 提交的消息和已核验图纸结果由 Worker 写入同一个试运行工作区；老板登录 `/owner` 后可以看到对应询单、AgentRun、节点、Evidence、Token 记录和待确认项。停止：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\stop-demo.ps1
```

同一局域网演示时，访问 `http://<本机IP>:3010/demo`；启动脚本会把本次选择的 `-DemoApiPort` 注入网页，默认是 `8010`，自定义端口也不会回落到旧地址。使用 HTTPS 隧道或公网域名时，通过 `-PublicApiUrl https://<演示API地址>` 启动；托管环境设置运行时变量 `FACTORY_DEMO_BROWSER_API_URL`，页面会把当前 Agent 地址注入客户端，不会固化旧通道。

公开分享时，网页和 `factory_rfq.demo.app:app` 都必须使用公网 HTTPS 地址，并将构建时的 `NEXT_PUBLIC_FACTORY_DEMO_API_URL` 指向演示 API。不要把本机 `127.0.0.1` 地址用于公网网页。上传在落盘与解析前会经过 Defender（Windows）或 ClamAV（其他系统）扫描；扫描不可用时拒绝上传。未提交分析的页面临时文件最长保留 24 小时，服务重启会提前清空失效会话文件；从提交 DrawingVisionAgent 分析开始形成的 accepted 归档、验证记录，以及后续询单和节点日志不在此自动清理范围内。当前没有面向公众的数据删除工作流，因此仅适合受控演示，不能作为无需告知留存规则的公开客服服务。

测试：

```powershell
$env:PYTHONPATH = "$PWD\backend\src"
python -m unittest discover -s backend\tests -p "test_*.py" -v
```

只运行版本化模拟询盘持续评测集：

```powershell
Set-Location backend
python -m unittest tests.test_agent_evaluation -v
```

运行公开、哈希固定的图纸识别回归集：

```powershell
.\scripts\evaluate-drawings.ps1
.\scripts\evaluate-drawings.ps1 -WithWindowsOcr
```

公开图纸只用于隔离评测；许可证审计、可用训练数据和工厂内部标注方案见 [机加工图纸数据调研](docs/research/machining-drawing-training-data.md)。

评测用例位于 `backend/evals/cases/v1/`，当前离线覆盖缺资料、高精度、急交期、议价、辱骂、Prompt Injection、前后矛盾和成本服务不可用；失败报告会指出具体动作、Skill、Tool、原因码或预算断言。

独立 Demo API 文档启动后位于 `http://127.0.0.1:8010/docs`。

生产环境还必须配置 JWT、对象存储和扫描服务：

```text
FACTORY_ENVIRONMENT=production
FACTORY_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>/<database>
FACTORY_OWNER_ACTOR_ID=<老板在身份系统中的固定 subject>
FACTORY_QUOTE_DELIVERY_ACTOR_ID=<专用报价投递 Adapter 的固定 subject，不能与老板相同>
FACTORY_JWT_KEY=<验签公钥>
FACTORY_JWT_ALGORITHMS=RS256
FACTORY_JWT_ISSUER=<issuer>
FACTORY_JWT_AUDIENCE=factory-rfq
FACTORY_S3_BUCKET=<bucket>
FACTORY_S3_ENDPOINT_URL=<MinIO 或 S3 endpoint，可选>
FACTORY_S3_ACCESS_KEY_ID=<从密钥系统注入>
FACTORY_S3_SECRET_ACCESS_KEY=<从密钥系统注入>
FACTORY_CLAMAV_HOST=<clamd host>
FACTORY_CLAMAV_PORT=3310
FACTORY_MAX_UPLOAD_SIZE_BYTES=104857600
FACTORY_DEEPSEEK_API_KEY=<从密钥系统注入，不要提交到仓库>
FACTORY_DEEPSEEK_BASE_URL=https://api.deepseek.com
FACTORY_DRAWING_VISION_API_KEY=<从密钥系统注入，不要提交到仓库>
FACTORY_DRAWING_VISION_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
FACTORY_DRAWING_VISION_MODEL=<盲测晋级后的固定模型快照>
FACTORY_DRAWING_VISION_API_PROFILE=generic
FACTORY_DRAWING_VISION_MODEL_REVISION=<厂商固定构建或修订号>
FACTORY_DRAWING_VISION_CANDIDATE_LABEL=<A或B>
FACTORY_DRAWING_VISION_PROMOTION_RESULT_PATH=<盲测晋级结果JSON路径>
FACTORY_DRAWING_VISION_PROMOTION_RESULT_SHA256=<晋级结果文件SHA-256>
FACTORY_DRAWING_VISION_MAPPING_PATH=<盲态标签到模型身份的映射证明JSON路径>
FACTORY_DRAWING_VISION_MAPPING_SHA256=<映射证明文件SHA-256>
FACTORY_EMBEDDING_DEVICE=<可选，例如 cpu 或 cuda>
```

数据库迁移完成后，图纸分析使用独立 Worker：

```powershell
factory-rfq-drawing-worker
```

开发和测试环境未配置 `FACTORY_QUOTE_DELIVERY_ACTOR_ID` 时使用明确默认值 `quote-delivery-adapter`；生产环境缺少该变量会拒绝启动。不要把真实密钥提交到仓库。当前尚未接入工厂真实主数据、客服后台列表/任务接口和微信 Adapter；这些是下一阶段工作。

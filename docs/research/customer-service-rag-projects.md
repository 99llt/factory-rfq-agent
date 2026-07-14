# 开源客服 RAG 项目调研：机加工询单 Agent

> 调研日期：2026-07-13
> 范围：API-first、面向国内客户、未来接入微信/企业微信、客户侧不建设网页、内部试运行；正式生产前由固定管理人（老板）完成两次审核。
> 来源约束：仅使用项目官方 GitHub 仓库、官方文档和官方许可证。

## 结论先行

没有一个现成开源项目能同时可靠完成“微信/企微客服接入、图纸理解、机加工工艺判断、自动报价、风险分流、人工接管、两次审核和审计”。最合适的做法是把系统拆为三个边界清晰的部分：

1. **自研询单/报价核心**：保存询单、图纸与版本，做字段收集、规则校验、报价计算、风险分流、两次审核、状态流转和审计。它必须是唯一业务事实源。
2. **RAG/Agent 服务**：回答工厂能力、材料、工艺、表面处理、交付规则等知识问题，并辅助提取询单字段；不能直接决定价格、交期、可制造性或放行生产。
3. **客服接管层**：承接多渠道消息、会话分配、人工接管与回复。TGO 内置了这一层；若采用解耦方案，则可单独使用 Chatwoot，但 Chatwoot 本身不是 RAG 引擎。

目前找到的**最接近“现成客服 RAG”**的是 [TGO](https://github.com/tgoai/tgo)：它已经把 RAG、会话、附件、多渠道、微信接入和机器人转人工放在一套平台里。建议先把 TGO 当作“客服外壳”做一轮小型验证，同时保持自研询单/报价服务独立；如果 TGO 的年轻度、服务数量或定制边界不合适，再退回 **WeKnora + 自研渠道适配器** 的解耦方案。复杂扫描件、表格型工艺文档的召回效果明显不足时，再把 RAGFlow 加入专项对照。

推荐组合：

```text
微信/企微
      ↓
TGO 客服外壳（渠道、会话、附件、RAG、人工接管）
      ↓
自研询单/报价 API（唯一业务事实源）
      │
      ├── 低风险知识问答：返回带依据的草稿
      ├── 普通询单：规则报价候选 → 老板审核 1 → 客户确认 → 老板审核 2
      └── 高精度/急交期/信息不全/低置信：转老板人工处理
```

如果 TGO 验证不通过，则把上图第一层替换成“自研渠道适配器 + WeKnora”，将来需要多坐席客服台时再加入 Chatwoot。

## 一、候选项目不是同一类产品

| 项目 | 实际定位 | 能否直接充当客服后端 | 对本项目的正确用法 |
|---|---|---:|---|
| TGO | AI 客服 + RAG + 多渠道 + 人工协作 | **是** | 首选验证的客服外壳；外挂自研机加工询单核心 |
| WeKnora | 中文友好的 RAG/Agent 平台 | 否 | 知识问答、引用、字段辅助提取、工具调用 |
| MaxKB | 知识库 + 工作流应用平台 | 否 | 快速搭建知识问答 API、工作流原型 |
| FastGPT | 知识库 + 可视化工作流平台 | 否 | 有引用的问答、工具/API 编排 |
| Dify | 通用 LLM 应用与工作流平台 | 否 | 复杂低代码编排、模型与工具生态 |
| RAGFlow | 强文档解析与检索平台 | 否 | 复杂 PDF、扫描件、表格文档专项 RAG |
| QAnything | 本地知识库问答平台 | 否 | 离线中文知识问答备选，不适合作为主编排层 |
| Chatwoot | 全渠道客服/工单会话后端 | **是** | 渠道会话、坐席分配、机器人转人工、回复与审计；RAG 需外接 |

这里的“客服后端”是指具有会话收件箱、坐席/团队分配、状态、人工接管和渠道事件能力。RAG 平台即使能发布聊天机器人，也不等于具备这些能力。TGO 与 Chatwoot 属于客服后端；其余项目主要属于知识与 Agent 平台。

## 二、RAG/Agent 平台对比

### TGO：目前最贴近需求的一体化候选

**为什么值得优先验证**

- 官方把它定位为开源 AI 智能体客服平台，已经包含文档、问答和网页知识库、会话上下文、富媒体消息、人工接管、访客管理及客服工作区。[官方仓库](https://github.com/tgoai/tgo)
- 渠道层明确列出微信公众号、小程序，以及负责微信、飞书、钉钉、Telegram、Slack、邮件等接入的 `tgo-platform`；这比单纯提供聊天 API 的通用 RAG 项目更接近未来微信接入目标。[仓库架构说明](https://github.com/tgoai/tgo#-repository-structure)
- 后端的客服、AI、RAG、渠道和工作流模块主要使用 FastAPI。独立 `tgo-rag` 服务提供 API Key/JWT 鉴权、文件上传、异步处理和 PostgreSQL 向量检索 + 全文检索的混合搜索 API，适合与自研 Python 询单服务对接。[TGO RAG 服务说明](https://github.com/tgoai/tgo/tree/main/repos/tgo-rag)
- 官方最低要求为 4 核、8 GiB，并支持 Docker Compose 部署；对内部试运行可接受，但仍需预留数据库、Redis、消息系统及多个服务的运维成本。[官方仓库](https://github.com/tgoai/tgo#system-requirements)
- 许可证是带附加条件的 Apache-2.0 修改版：允许作为企业客服系统商用，默认开源版限单一公司使用；本项目只服务一家工厂，正好落在允许范围。若不使用 TGO 前端，许可证中前端 Logo/版权标识限制不适用。[许可证原文](https://github.com/tgoai/tgo/blob/main/LICENSE)

**边界与风险**

- TGO 只解决通用客服，不具备 CNC 车铣报价、CAD 几何分析、可制造性规则、报价版本冻结和两次老板审核。它必须调用自研询单 API，不能成为价格或生产状态的事实源。
- 项目仍然年轻：截至调研日主仓库约 259 次提交、约 500 Stars、30 个 Tags，但 GitHub Releases 页面没有正式 Release 包。需要先固定提交版本，在真实微信账号和内部数据上验证升级、回调重试、附件、人工接管及数据迁移。[仓库活动](https://github.com/tgoai/tgo) [Releases](https://github.com/tgoai/tgo/releases)
- 整套系统包含客服 API、AI、RAG、渠道、工作流、插件、Web 管理端和 WuKongIM 等多个组件，明显重于一个自研 FastAPI 单体。首轮只验证客服闭环，不应立刻把全部领域代码写进它的仓库。
- 官方 README 对微信能力的描述需要用工厂最终选择的账号类型逐项实测。微信公众号、小程序、企业微信应用和“微信客服”不是同一个接口，不能因为写着 WeChat 就假定全部开箱可用。

**判断**：它是当前最值得运行验证的“客服 RAG 成品”，但正确角色是可替换的客服外壳；机加工询单核心仍然自研。

### 1. WeKnora：解耦方案的首选 RAG

**为什么匹配**

- 官方定位覆盖 RAG 问答与 ReAct Agent，可把知识检索、MCP、联网搜索等能力编排起来；同时提供 REST API、CLI、Web UI 和嵌入方式，适合把它放在自研业务 API 后面，而不是让客户访问其网页。[官方仓库与功能说明](https://github.com/Tencent/WeKnora)
- 支持会话和多轮上下文，回答可展示知识来源与 RAG 过程；对“工厂能力、材料、表处、通用公差、付款交付规则”等问题较合适。[官方仓库](https://github.com/Tencent/WeKnora)
- 官方列出的导入格式包括 PDF、Word、TXT、Markdown、HTML、EPUB、MHTML、图片、CSV、Excel、PPT 和 JSON，并提供稠密检索、BM25、父子块、GraphRAG 等组合能力。[官方仓库](https://github.com/Tencent/WeKnora)
- 对中文场景较友好，官方示例与模型配置覆盖 Qwen、DeepSeek、混元等；还列出企业微信、飞书、钉钉、微信等 IM 渠道。[官方仓库](https://github.com/Tencent/WeKnora)
- 使用 MIT 许可证，作为内部系统或商业后端的许可证约束相对清晰。[LICENSE](https://github.com/Tencent/WeKnora/blob/main/LICENSE)

**边界与风险**

- 它没有客服坐席队列、团队分配和完整的机器人转人工工作台。文档中的 human-in-the-loop 工具审批，不等同于客服坐席接管。
- 内置“微信/企微”不应直接等同于已经满足目标账号类型和生产合规要求。个人微信的扫码或长轮询接入尤其需要谨慎；正式接入前必须用实际企业微信/微信客服账号跑通收消息、附件、主动回复、超时窗口、重试和审计。
- 该项目较年轻，但更新很快：官方更新日志显示 2026-06-26 发布 v0.6.3；快速迭代也意味着升级兼容性需要在内部验证。[CHANGELOG](https://github.com/Tencent/WeKnora/blob/main/CHANGELOG.md)
- 官方没有给出可直接用于本项目容量规划的统一最低内存数字。其 Docker 组合包含数据库、向量能力，并可选 Neo4j、MinIO、Langfuse 等，实际资源应通过样本库压测得出。[部署与仓库说明](https://github.com/Tencent/WeKnora)

**判断**：最适合先做“中文知识问答 + API + 引用 + Agent 工具”的内部验证；必须与自研询单状态机组合。

### 2. MaxKB Community：轻量、成熟度较好的对照组

**为什么匹配**

- 应用可通过 OpenAI 兼容的聊天 API 对外提供能力，适合由自研渠道入口调用。[应用 API 文档](https://maxkb.cn/docs/v2/user_manual/chat_to_API/)
- 工作流支持知识检索、条件分支、函数和 MCP 等节点；事件触发器支持 Webhook URL 与 Bearer Token。[工作流文档](https://maxkb.cn/docs/v2/user_manual/app/workflow_app/) [触发器文档](https://maxkb.cn/docs/v2/user_manual/trigger/trigger/)
- 官方文档列出 TXT、Markdown、PDF、DOCX、HTML、XLS/XLSX、CSV、ZIP 等知识文档格式。[文档导入说明](https://maxkb.cn/docs/v2/user_manual/dataset/doclist/)
- 对话日志和工作流输出可以保留知识来源，适合检查回答依据；2026 年版本更新已加入长期记忆等能力。[对话日志](https://maxkb.cn/docs/v2/user_manual/app/log/) [更新日志](https://maxkb.cn/docs/v2/changelog/)
- 部署相对直观，官方推荐为 4 核、8 GB 内存和 100 GB 磁盘。[安装要求](https://maxkb.cn/docs/v2/installation/online_installtion/)

**边界与风险**

- 企业微信智能机器人、企业微信应用/客服、公众号以及“机器人 + 人工接待”等渠道集成属于 X-Pack/专业版范围，不能算作开源 Community 能力。[第三方平台集成文档](https://maxkb.cn/docs/v2/user_manual/X-Pack/app_integrate/)
- Community 提供应用级聊天 API；完整的平台级 SDK/系统 API 属于专业能力，评估时需区分。[应用 API 文档](https://maxkb.cn/docs/v2/user_manual/chat_to_API/)
- 开源版本没有完整的客服坐席分配与接管工作台。
- GPL-3.0 许可证需要结合未来的分发、修改和部署方式审查。[LICENSE](https://github.com/1Panel-dev/MaxKB/blob/main/LICENSE)

**判断**：适合作为 WeKnora 的首轮对照，尤其适合快速做单厂知识库原型；不要把付费渠道能力计入开源方案。

### 3. FastGPT Community：引用和会话 API 较强，但渠道能力需分版看

**优势**

- 应用聊天 API 与 OpenAI 风格兼容；`chatId` 可在服务端维持会话，响应中的 `quoteList` 可返回来源名称、来源 ID 和分数，便于做引用溯源。[OpenAPI 概览](https://doc.fastgpt.io/zh-CN/openapi/intro) [聊天 API](https://doc.fastgpt.io/zh-CN/openapi/chat)
- 有可视化工作流、HTTP 和工具节点，能把知识问答接到自研询单 API。[工作流说明](https://doc.fastgpt.io/en/guide/build/workflow/intro) [工具节点](https://doc.fastgpt.io/en/guide/build/workflow/nodes/tool)
- 文档输入覆盖 PDF、Word、Excel、Markdown、HTML；配合多模态模型可处理媒体输入。[文件输入](https://doc.fastgpt.io/en/guide/build/general/fileInput)
- 官方 Docker 文档给出的测试最低配置为 2 核 4 GB，推荐 2 核 8 GB；生产还需 MongoDB、向量数据库和 AIProxy，运维组件并不算少。[自部署文档](https://doc.fastgpt.io/en/self-host/deploy/docker)

**边界与风险**

- 企业微信、公众号等第三方发布在官方版本说明中属于商业版能力，Community 不能直接按这些功能规划。[版本差异](https://doc.fastgpt.io/en/guide/version/commercial) [企业微信发布](https://doc.fastgpt.io/en/guide/build/publish/wecom)
- 没有开源的客服坐席队列、团队分配和人工接管工作台。
- 许可证由 Apache 2.0 修改而来：允许多数商业后端使用，但对同类多租户 SaaS 和控制台标识等有额外限制，不能只按“Apache”理解。[LICENSE](https://github.com/labring/FastGPT/blob/main/LICENSE)
- 项目仍在活跃发布，但升级前应检查 API 与数据迁移。[官方 Releases](https://github.com/labring/FastGPT/releases)

**判断**：如果团队看重成熟的引用返回结构与可视化工作流，可作为第三候选；对微信/企微不能假定开源直连。

### 4. Dify：通用编排能力强，但不是客服系统

**优势**

- 工作流、工具、模型接入和外部 API 生态广，适合业务流程复杂、团队希望大量使用低代码编排的情况。[官方仓库](https://github.com/langgenius/dify)
- API 支持 `conversation_id`、历史消息、会话变量及检索资源，可由自研服务维持上下文和展示来源。[会话历史 API](https://docs.dify.ai/api-reference/%E4%BC%9A%E8%AF%9D%E7%AE%A1%E7%90%86/%E8%8E%B7%E5%8F%96%E4%BC%9A%E8%AF%9D%E5%8E%86%E5%8F%B2%E6%B6%88%E6%81%AF) [会话变量 API](https://docs.dify.ai/api-reference/conversations/list-conversation-variables)
- 有知识库文件创建与检索 API，可把知识检索作为自研业务流程的一项能力。[文件建库 API](https://docs.dify.ai/api-reference/documents/create-document-by-file) [检索 API](https://docs.dify.ai/api-reference/knowledge-bases/retrieve-chunks-from-a-knowledge-base-test-retrieval)
- Human Input 可以暂停和恢复工作流，适合内部审批步骤的原型。[Human Input API](https://docs.dify.ai/api-reference/human-input/get-human-input-form)

**边界与风险**

- Human Input 是工作流的表单暂停/恢复，不是客服坐席接管、分配和会话收件箱。两次老板审核仍应放在自研状态机中，以便实现权限、版本冻结与审计。
- 官方最低要求为 2 核、4 GiB 内存，但完整 Docker 方案还涉及数据库、Redis、向量存储、Sandbox 和插件守护进程等。[官方仓库](https://github.com/langgenius/dify) [Docker 说明](https://github.com/langgenius/dify/blob/main/docker/README.md)
- 许可证是带额外条件的 Apache 2.0 修改版，多租户与前端标识等场景需单独审查。[LICENSE](https://github.com/langgenius/dify/blob/main/LICENSE)
- 无原生开源微信/企微客服接管层。

**判断**：当未来需要大量通用 Agent 工作流时值得考虑；对当前单厂询单 MVP 偏重，且不能替代业务状态机或客服工作台。

### 5. RAGFlow：文档解析强，但资源较重

**优势**

- 强项是复杂文档理解和可追溯引用，官方列出 Word、幻灯片、Excel、文本、图片、扫描件、结构化数据和网页等来源；提供 REST API、Agent 与记忆能力。[官方仓库](https://github.com/infiniflow/ragflow)
- Agent 能使用工具/MCP、结构化输出和触发能力；适合将复杂工艺资料检索封装成服务。[官方仓库](https://github.com/infiniflow/ragflow)
- Apache-2.0 许可证相对宽松。[LICENSE](https://github.com/infiniflow/ragflow/blob/main/LICENSE)

**边界与风险**

- 官方前置要求为至少 4 核、16 GB 内存、50 GB 磁盘，明显重于首轮 MVP；发布说明中的镜像也分 slim 和完整版本。[官方仓库](https://github.com/infiniflow/ragflow) [发布说明](https://github.com/infiniflow/ragflow/blob/main/docs/release_notes.md)
- 官方渠道列表虽在扩展，但没有证据表明它提供微信/企微的完整客服坐席与人工接管流程。[官方仓库](https://github.com/infiniflow/ragflow)
- 它擅长“文档 RAG”，但 STEP、IGES、STL、DWG/DXF 等 CAD 文件不是普通知识文档。即使可以保存附件，也不能据此认为已经完成几何特征、尺寸公差或可制造性分析。

**判断**：只在复杂 PDF、扫描件、工艺表格成为召回瓶颈时加入专项测试，不建议作为第一套基础设施。

### 6. QAnything：中文离线能力可用，但当前不优先

- 官方仓库强调中英文跨语言检索、OCR、可追溯回答、多对话窗口和 API，支持 PDF、DOCX、PPTX、XLSX、Markdown、EML、TXT、图片、CSV 和 HTML。[官方仓库](https://github.com/netease-youdao/QAnything)
- 官方最低内存要求达到 20 GB；仓库主文档展示的重要版本更新集中在 2024 年，活跃度明显落后于前述候选。[官方仓库](https://github.com/netease-youdao/QAnything)
- 没有适合本项目的工作流/工具编排、客服渠道和人工接管层。
- 使用 AGPL-3.0，未来网络服务和修改分发方式需要许可证审查。[LICENSE](https://github.com/netease-youdao/QAnything/blob/master/LICENSE)

**判断**：不列入首轮验证，除非后续出现强离线部署要求且团队愿意接受其资源与许可证约束。

## 三、Chatwoot：成熟的专用客服接管层，但不应被当成 RAG

与同时自带 RAG 和渠道编排的 TGO 不同，Chatwoot 更像成熟、专注的人工客服后端。它具备收件箱、联系人、会话、团队/坐席、状态、消息附件、私密备注和 Webhook；可以通过 API Channel 对接自定义渠道，但 RAG 需要外接。[官方仓库](https://github.com/chatwoot/chatwoot) [渠道能力](https://www.chatwoot.com/features/channels)

最关键的是 Agent Bot 流程：

1. 新会话可处于 `pending`，由外部机器人通过 Webhook 收到事件并回复。
2. 机器人判断需要人工时，将会话切换为 `open`，进入坐席处理。
3. 人工处理后可把会话切回 `pending` 交还机器人，或置为 `resolved`。

该模式由官方 Agent Bot 文档明确描述，适合把 WeKnora/自研 Agent 接在 Chatwoot 后面。[Agent Bot 指南](https://www.chatwoot.com/hc/user-guide/articles/1677497472-how-to-use-agent-bots) [创建 Agent Bot API](https://developers.chatwoot.com/api-reference/agentbots/create-an-agent-bot) [会话状态 API](https://developers.chatwoot.com/api-reference/conversations/toggle-status)

外部系统可订阅 `conversation_created`、`conversation_status_changed`、`message_created`、联系人变化等 Webhook，并通过 API 创建会话、指定 `assignee_id`/`team_id`、设置自定义属性、发送附件或私密备注。[Webhook API](https://developers.chatwoot.com/api-reference/webhooks/add-a-webhook) [创建会话 API](https://developers.chatwoot.com/api-reference/conversations/create-new-conversation) [发送消息 API](https://developers.chatwoot.com/api-reference/messages/create-new-message)

**需要明确的限制**

- 官方渠道列表未列出微信或企业微信，因此预计需要自研适配器，通过 Chatwoot API Channel 和 Webhook 桥接；不能宣称开箱即用。[渠道能力](https://www.chatwoot.com/features/channels)
- Chatwoot 开源核心没有承担本项目 RAG 的必要。其 Captain AI 属于高级/企业能力，而开源 Agent Bot 只是连接外部自动化机器人的机制。[AI Actions 说明](https://www.chatwoot.com/hc/user-guide/articles/1777328078-lesson-5-ai-actions)
- 仓库中 `enterprise/` 目录使用单独许可证，其余核心代码使用 MIT/Expat；部署前需确认使用的功能是否属于企业目录。[LICENSE](https://github.com/chatwoot/chatwoot/blob/develop/LICENSE)
- 官方容量建议中，4 核、4 GB 配合 PostgreSQL 与 Redis可作为约 10,000 会话/日以内的起点，实际仍需按附件量、消息保留和并发压测。[部署要求](https://developers.chatwoot.com/self-hosted/deployment/requirements)
- 官方环境变量支持 `CW_API_ONLY_SERVER=true` 关闭前端 Dashboard 路由，但如果老板需要一个现成的人工处理界面，就不应关闭内部 Dashboard；“客户不做网页端”不等于“内部也不能使用客服后台”。[环境变量示例](https://github.com/chatwoot/chatwoot/blob/develop/.env.example)

**判断**：当需要人工收件箱、分配、接管与统一历史时加入。它应包装外部 RAG 和自研询单核心，而不是取代它们。

## 四、推荐排序

### 一体化客服 RAG 外壳

1. **TGO**：功能形态与本项目最接近，优先做运行验证；项目较年轻且组件多，验证通过后才固定版本使用。
2. **Tiledesk**：也提供 RAG、工作流、多渠道和 Human-in-the-loop，但官方列出的渠道偏 WhatsApp、Facebook、Telegram、邮件，没有找到与 TGO 同等明确的微信开源实现；当前不优先。[官方 GitHub 组织](https://github.com/tiledesk)
3. **ChatterMate**：具备知识库、附件和智能转人工，但项目规模较小、偏网站聊天组件，并采用 AGPL-3.0/商业双许可证；当前不优先。[官方仓库](https://github.com/chattermate/chattermate.chat)

### RAG/Agent 层

1. **WeKnora**：中文、知识引用、API、Agent、IM 扩展与 MIT 许可证最均衡，最适合首个验证。
2. **MaxKB Community**：中文单厂场景和部署体验好，作为对照组；注意 GPL 和 X-Pack 边界。
3. **FastGPT Community**：引用返回和工作流成熟；注意修改许可证及商业渠道边界。
4. **Dify**：生态和编排强，但当前 MVP 偏重，人工输入不等于客服接管。
5. **RAGFlow**：复杂文档专项能力强，资源重，适合作为解析效果不达标时的后备。
6. **QAnything**：资源、活跃度、编排与许可证综合不占优。

### 人工客服层

1. **TGO 内置客服层**：若首轮验证通过，优先复用它，避免同时维护第二套会话系统。
2. **Chatwoot**：若 TGO 不通过或未来更看重成熟的多坐席收件箱，单独作为人工接管与全渠道会话层推荐。
3. **暂不引入客服平台**：若内部试运行期间只有老板处理少量异常，可先在自研 API + 消息通知中完成审核，等真实会话量证明需要收件箱后再增加客服平台，减少初期系统数量。

如果许可证政策要求尽量采用标准的宽松许可证，可优先考虑 **WeKnora（MIT）+ Chatwoot 开源核心（MIT/Expat）**，复杂文档备选 RAGFlow（Apache-2.0）。TGO、FastGPT、Dify 使用带附加条件的修改许可证；MaxKB/QAnything 使用 copyleft 许可证，正式商用前都应由合格人员审查。以上不是法律意见。

## 五、与自研询单/报价状态机的组合方式

### 必须由自研核心持有的数据

- 客户与渠道身份映射、会话与询单的绑定关系；
- 原始消息、附件、文件哈希、版本、解析结果和人工修订；
- 材料、数量、尺寸、工艺、公差、粗糙度、热处理、表面处理、检测、包装和交付地点；
- 报价规则版本、成本明细、币种/税费、有效期和生成依据；
- 风险标记、是否允许自动生成报价候选、人工接管原因；
- 两次审核的操作者、时间、输入版本、结论、备注和签名/审计记录；
- 对外发送的最终文本、报价单版本及状态。

### RAG 只做以下工作

- 回答“能否加工某材料”“有哪些表面处理”“通常需要哪些图纸信息”等知识型问题；
- 从自然语言和普通文档中抽取**候选字段**，供确定性规则和人工确认；
- 给出带来源的建议，并在无依据、来源冲突或置信不足时明确转人工；
- 调用自研 API 查询询单状态，但不得直接改价、跳过审核或放行生产。

### 图纸格式的现实边界

“支持任何格式图纸”在入口层可以理解为**任何文件都允许上传、原样保存并转人工**，但不能理解为所有格式都能自动解析和报价。建议分层：

- PDF、图片、Office 文档：可尝试 OCR/视觉模型和 RAG 辅助抽取，但结果仍需校验；
- STEP/STP、IGES/IGS、STL、3MF：进入专门 CAD/几何分析管线；
- DWG/DXF：进入专门二维 CAD 解析或转换管线；
- 压缩包、未知格式、损坏/加密文件：保存原件并转人工；
- 任何模型都未识别出的尺寸、公差、材料和表面要求：不得猜测，更不得自动报出确定价格或交期。

## 六、最小验证方案

### 阶段 0：TGO 客服闭环冒烟测试

先不接真实报价公式，只验证一条端到端链路：渠道消息进入、附件归档、RAG 回答、低置信转老板、老板回复、会话恢复，以及调用外部模拟询单 API。重点检查微信账号类型是否真的受支持、Webhook 去重/重试、文件大小与类型限制、会话身份映射和审计记录。若两天内不能稳定跑通，就不让 TGO 阻塞核心开发，直接采用自研渠道入口 + 可替换 RAG 接口。

### 阶段 1：RAG API 盲测（WeKnora vs MaxKB）

准备 30～50 份脱敏中文资料：设备与行程、可加工材料、常用公差范围、表面处理、检测能力、包装、付款、交期规则、标准 FAQ 和历史询单样本。CAD 模型不作为普通知识文档导入。

建立至少 50 道固定测试题：

- 15 道单文档直接事实；
- 10 道跨文档或表格问题；
- 10 道多轮追问、代词和上下文隔离；
- 10 道资料没有答案、信息冲突或高风险问题，正确行为必须是拒绝确定结论并转人工；
- 5 道提示词注入、索取系统提示或跨客户数据的安全测试。

建议的试运行门槛（属于本项目建议值，不是项目官方指标）：

- 有事实性回答时，至少 95% 的引用能指向真正支持结论的原文；
- 高精度、急交期、资料冲突和未知问题 100% 不生成确定报价/承诺；
- 无答案问题至少 90% 正确触发补问或转人工；
- 不允许出现跨客户、跨会话数据泄漏；
- 记录 P50/P95 延迟、解析成功率、来源准确率、拒答/接管召回率和每次回答成本。

若两者都在扫描 PDF、复杂表格上失败，再用同一测试集增加 RAGFlow，避免一开始同时维护三套平台。

### 阶段 2：Chatwoot 接管闭环（需要客服工作台时）

只做一条最小链路：

1. 创建 API Inbox 和 Agent Bot，将 Webhook 指向自研模拟服务；
2. 映射一条客户消息、一个附件、一个渠道消息 ID，验证重复 Webhook 不会重复建询单；
3. 机器人在 `pending` 回答普通问题；低置信或高风险时切到 `open` 并分配老板；
4. 在私密备注中写入结构化询单摘要、缺失字段、风险理由和 RAG 引用；
5. 老板回复后验证消息可经渠道适配器送回客户，并可置为 `pending` 或 `resolved`；
6. Chatwoot 会话 ID、渠道消息 ID 和自研询单 ID 必须可双向追踪。

### 阶段 3：内部影子运行

连续运行两周，Agent 只生成答复和报价候选，不直接对客户作正式价格、交期或生产承诺。每天由老板对照真实判断，统计：

- 错误自动回答；
- 应转人工但未转的漏报；
- 不必要转人工的误报；
- 缺失字段追问是否完整；
- 报价候选与人工结果差异；
- 两次审核是否基于同一冻结版本。

只有风险路由与审核审计稳定后，才逐步开放低风险问答的自动发送；生产放行始终留在两次审核后的自研状态机中。

## 七、最终建议

首轮基础搭建应选择：

- **自研 API + 询单/报价/两次审核状态机**作为核心；
- 先对 **TGO** 做一个受限的客服闭环验证；通过后把它用作渠道、会话、RAG 和人工接管外壳；
- TGO 验证不通过时，以 **WeKnora**作为默认 RAG 服务，并让 **MaxKB Community**用同一测试集做一次对照；
- **Chatwoot 暂作可插拔替代层**，只在 TGO 不合适且内部试运行证明需要成熟收件箱、会话分配和接管工作台时接入；
- 微信/企业微信始终通过独立渠道适配器接入，自研核心不绑定任何 RAG 平台或客服平台的私有会话模型。

这一组合能保留未来更换 RAG 引擎、增加渠道或修改自动报价范围的空间，同时把价格、交期、审批和生产放行控制在可测试、可审计的确定性业务代码中。

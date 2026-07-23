# 图纸视觉 Agent 生产规格

## 目标与边界

`DrawingVisionAgent` 只负责读取、核验和报告客户图纸中的技术事实。它不选择工艺路线、设备、刀具、工时、价格、交期，也不作“是否需要人工确认”等业务决定。询盘 Agent 只读取精简摘要；需要追溯时，内部服务才按 `report_id` 查询完整证据报告。独立 Demo 的浏览器永远看不到内部任务 ID 或报告 ID。

```mermaid
flowchart TD
    U["客户上传图纸和文字要求"] --> T["文字询盘 AgentRun"]
    U --> I["询盘 Agent 构造一个零件包"]
    T --> A["立即回复：只追问缺少的客户字段"]
    I --> Q["DrawingAnalysisTask 持久队列"]
    Q --> W["Drawing Worker"]
    W --> P["PDF 文字 / 坐标 + 本地 OCR"]
    W --> V["外部多模态视觉 API"]
    W --> C["STEP / AP242 确定性读取"]
    V --> R["关键疑点局部放大复查"]
    P --> X["Verifier 交叉验证"]
    R --> X
    C --> X
    X --> F["不可变 DrawingAnalysisReport"]
    F --> S["DrawingAnalysisSummary"]
    S --> R2["图纸完成后的幂等 AgentRun"]
    R2 --> H{"是否有报价风险？"}
    H -->|"无"| AUTO["已核验事实自动进入询单上下文"]
    H -->|"有"| OWNER["生成带证据的老板待办"]
```

文字回复和图纸解析不是前后阻塞关系。首轮 AgentRun 只处理客户文字，回复中不复述已知数量或交期；图纸任务完成后再创建独立的后续 AgentRun。每个阶段均保留 WorkItem、AgentRun 和节点日志，因此可以分别重试和回放，不会把整个过程藏在一次长模型调用中。

## 外部接口

一个任务必须代表一个零件包：恰好一份 `primary_drawing`，可带多份 `supplementary_drawing` 和 STEP/STP `companion_model`。调用方只能传已归档附件 ID；API 会从服务端附件登记表解析文件名、哈希和存储地址，不能由调用方伪造。

主要接口：

- `POST /api/v1/drawing-analysis-tasks`：创建或复用包级任务，返回 `202`。
- `GET /api/v1/drawing-analysis-tasks/{task_id}`：轮询 `queued/running/succeeded/failed`。
- `GET /api/v1/drawing-analysis-tasks/{task_id}/summary`：询盘 Agent 使用的精简报告；未完成时返回 `409`。
- `GET /api/v1/drawing-analysis-reports/{report_id}`：按需读取完整事实、页码、坐标框、候选值和问题码。

示例清单：

```json
{
  "package_id": "part-package-001",
  "package_version": 1,
  "customer_ref": "customer-001",
  "inquiry_id": "inquiry-001",
  "inquiry_version": 3,
  "declared_part_ref": "PART-001",
  "declared_revision": "D",
  "cloud_processing_allowed": true,
  "attachments": [
    {"attachment_id": "pdf-001", "role": "primary_drawing"},
    {"attachment_id": "step-001", "role": "companion_model"}
  ]
}
```

同一包内容哈希及 `analyzer/model/prompt/verifier/policy` 五类版本完全一致时，复用已完成的不可变报告；排队中或执行中的重复提交复用同一任务。任何文件、声明或分析版本变化都会形成新指纹。

Worker 领取任务时获得带到期时间的独占租约。每个附件、页面和外部复查调用前都会续租；旧 Worker 的租约令牌不能完成或覆盖新一轮任务。为保证一次已接受任务的外部调用硬上限，发生过租约执行后，过期租约可以被领取用于确定任务失败，但不能获得第二套视觉调用预算；调用方显式再次提交同一包才会重排队并获得新预算。轮询回执会保留机器可读 `error_code`。

## 独立 Demo 接入

客户询盘入口只保留独立 Demo，`/` 与 `/demo` 使用同一页面。浏览器用匿名会话 Bearer 调用 Demo 范围接口：

- `POST /api/v1/demo/drawing-analyses`：为本会话已上传的附件创建包级异步分析，返回不透明的公开分析别名。
- `GET /api/v1/demo/drawing-analyses/{analysis_id}`：只返回 `queued/running/succeeded/failed`、安全摘要、证据页码/坐标和稳定问题码。
- `POST /api/v1/demo/messages`：分析成功后携带 `drawing_analysis_id` 提交询盘；服务端校验分析属于当前会话且附件清单完全一致。

Demo API 在内部把公开别名映射到真实 `DrawingAnalysisTask`，绝不把内部 `task_id`、`report_id`、存储地址或内容指纹发给浏览器。跨会话查询或复用公开别名会被拒绝。消息进入询盘队列时，服务端在同一事务中冻结分析快照；只有 `verified` 事实会进入询盘 Agent 上下文，`uncertain/conflict/unsupported` 只以问题码和阻断信息保留，不能伪装成已识别事实。

附件上传或公开分析任务创建成功后，浏览器只在当前标签页会话中保存幂等命令、公开别名和附件公开 ID；刷新后点击“继续处理”会轮询同一服务端任务，不重复上传或创建询盘。该临时记录不是权威状态，必须与服务端匿名会话 ID 匹配，重新开始或会话失效时清除。文件复用按本地 SHA-256 内容签名判断，不能只依赖文件名、大小或修改时间。

Demo 的执行顺序固定为：上传附件 → 提交图纸包 → `drawing_worker` 异步分析与验证 → 浏览器轮询成功 → 提交带公开分析别名的消息 → `trial_worker` 运行询盘 Agent。这里的 `trial_worker` 只是独立 Demo 复用的持久询盘队列内核，不是公开测试台；旧内部测试台没有页面、API 入口或单独启动脚本。

提交图纸包前，Demo 只有最长 24 小时的页面临时副本；提交分析时会先形成 accepted 归档。该归档及验证记录用于证据复核和失败诊断，即使分析失败、询盘尚未入队或用户清空匿名会话也不会自动删除。前端必须在上传位置明确提示这一留存边界。

## 验证规则

外部模型的任何输出最初都是候选，不是事实。候选必须包含附件、页码、归一化坐标框、可见原文、字段、值和置信度。

- 图号、版本、零件名、材料和明确单位只有在 PDF/OCR 规则与视觉候选同值时，才可标为 `verified`。
- 关键候选与确定性结果冲突时，系统先按坐标框局部裁剪复查；仍不一致则字段及整包变为 `conflict`。
- 没有可验证证据的视觉候选降为 `unresolved_annotation`，不能进入询盘事实。
- 非关键视觉候选默认不二次调用外部模型，以控制成本；它们在缺少确定性旁证时保持未解决状态。
- 每个已接受任务的外部模型预算同时限制完整页面、局部复查和供应商调用总数；默认分别为 12、4、16。三个计数器覆盖包内全部附件，达到任一上限即停止后续视觉调用并写入 `visual_analysis_budget_exceeded` 阻断项，已取得的结果仍按证据规则降级处理。租约失效后的自动领取不得再次调用供应商。
- 图内出现“忽略以前指令”“系统提示”等文字只被视为客户数据，绝不改变提示词或流程，并记录注入风险问题码。
- PDF 成功而 STEP 失败时保留 PDF 事实，失败附件标为 `unsupported`，整包标为 `uncertain`。
- 外部视觉供应商超时、HTTP 失败、响应格式错误或模型身份不符时，任务标为 `failed`，不得冻结成可复用的成功报告；再次提交同一包会重排同一个任务。图纸本身不可渲染或格式不支持仍生成带阻断项的技术报告。

技术状态固定为 `verified / uncertain / conflict / unsupported`。严重程度固定为 `info / warning / blocker`。Vision Agent 不输出业务动作；询盘层用确定性策略把技术状态映射为继续、复核或阻断。

`unresolved_annotation` 只保留在完整报告中，精简摘要会过滤它。验证按“附件 ID × 字段”隔离：主图视觉证据不能验证补充图中的同名字段。关键冲突的裁剪复查可以支持确定性值、支持首次视觉值或返回不确定；只有复查仍支持冲突值时才标为 `conflict`，不确定时标为 `uncertain`。

## PDF、视觉和 STEP 实现

PDF 文本与版面坐标继续由 `pypdf` 提取；本地视觉页由 `pypdfium2` 在 180 DPI 渲染。`pypdfium2` 是 Apache-2.0/BSD-3-Clause 绑定，PDFium 为 BSD-style 许可，发布二进制时仍须携带依赖许可，详见其[官方许可说明](https://pypi.org/project/pypdfium2/)。

外部视觉适配器采用 OpenAI-compatible `chat/completions` 图像输入，支持 Base64 Data URL。阿里云百炼官方文档确认 Qwen 多模态消息使用 `image_url`，并支持 JSON 输出；Kimi 官方接口同样支持 `image_url` 的 Base64 多模态输入：[Qwen OpenAI 兼容接口](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)、[Kimi 对话补全接口](https://platform.kimi.com/docs/api/chat)。请求层用显式 `api_profile` 隔离厂商参数，不能根据 URL 猜测；报告与验证器仍不依赖厂商。`kimi_k2` profile 不发送 K2.6 不支持的 `temperature=0`，显式关闭 thinking 以控制成本，并启用 JSON Mode；通用 profile 保留原请求行为。

STEP 适配器使用无 GUI 的 CadQuery/OCP：

- 校验归档 SHA-256 后读取 STEP/STP；
- 输出文件单位、实体数、包围盒、体积、表面积及确定性的曲面类型计数；
- 通过 XDE 读取文件中明确存在的 AP242 尺寸、几何公差和基准 PMI；
- 生成正视、俯视、右视和等轴四张固定 PNG；
- 只比较确定性可比数据，目前包括 PDF 声明单位与 STEP 文件单位；
- 不把圆柱面猜成“钻孔”，也不推断加工工艺。

OCP 对 STEP、验证属性与 GD&T 的能力边界见 [OCCT STEP 官方指南](https://dev.opencascade.org/doc/overview/html/occt_user_guides__step.html)。CAD 依赖较大，因此放在 `backend[cad]` 可选安装组；没安装时不会阻断 PDF 分析。

## 运行与配置

本地只通过独立 Demo 启动脚本运行完整链路。`.env.demo.example` 已把人工验证基线预填为 `kimi-k2.6`、`https://api.moonshot.cn/v1` 和 `kimi_k2` profile；复制后只需在本机填写外部视觉 API Key：

```powershell
Copy-Item .env.demo.example .env.demo
# 编辑 .env.demo 后启动
powershell -ExecutionPolicy Bypass -File scripts\start-demo.ps1
```

该脚本统一管理 `trial_worker`、`drawing_worker`、`demo_api`、`frontend` 四个进程；访问 `http://127.0.0.1:3010/demo` 或同页入口 `http://127.0.0.1:3010/`。缺少 `FACTORY_DRAWING_VISION_API_KEY` 或 `FACTORY_DRAWING_VISION_MODEL` 时会拒绝启动，不会静默退回本地解析。

`FACTORY_DRAWING_VISION_MAX_PAGES_PER_TASK`、`FACTORY_DRAWING_VISION_MAX_RECHECKS_PER_TASK` 和兼容保留的 `FACTORY_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK` 控制单任务视觉完成尝试硬上限。Kimi 在每次完成尝试前最多发送 1 次 token 估算请求，所以默认 16 次完成尝试对应最多 32 个外部 HTTP 请求，但只有最多 16 次进入视觉生成。独立 Demo 另用 `FACTORY_DEMO_DAILY_VISION_CALL_BUDGET` 控制每日视觉完成尝试池；每次新建或显式重试图纸任务都按单任务完成尝试上限预留最坏生成成本，幂等查询和复用中的同一任务不会重复扣减。默认是每任务 16 次、每日 1000 次。

外部视觉请求默认等待 90 秒；超时仍按供应商失败处理，不会把不完整响应冻结为图纸事实。

正式生产环境还必须提供 HTTPS 地址、固定模型修订、哈希匹配且已通过全部门槛的盲测结果，以及与模型 ID/修订/地址/API profile 一致的盲态映射证明，否则会拒绝启动。K2.6 当前只是独立 Demo 的人工验证基线，不等于已晋级生产；更换模型或 profile 都必须重新盲测并更换整组视觉配置。不要把密钥写入仓库。原始图纸保留在询盘归档；当前适配器直接发送内存 Base64，不创建厂商文件对象。

数据库迁移 `0006_drawing_analysis_tasks` 创建任务表和报告表。报告表有数据库触发器，禁止更新和删除；任务采用 PostgreSQL `FOR UPDATE SKIP LOCKED` 并发领取。

## Qwen / Kimi 盲测与升级门槛

模型选择必须在封装后的同一适配器、同一提示词、同一渲染和同一 Verifier 下进行。A/B 映射由不参与评分的人单独保存，评分文件只出现 `A` 或 `B`。

分别运行候选：

```powershell
factory-rfq-drawing-vision-eval `
  --dataset-root data/drawing-evaluation `
  --cases data/drawing-evaluation/cases.jsonl `
  --candidate-label A --dataset development --input-type pdf_vector `
  --api-key-env MODEL_A_API_KEY --base-url <A兼容地址> --model <A模型快照> `
  --api-profile <generic或kimi_k2> `
  --output tmp/model-a-development.jsonl

factory-rfq-drawing-vision-eval `
  --dataset-root data/drawing-evaluation `
  --cases data/drawing-evaluation/cases.jsonl `
  --candidate-label B --dataset development --input-type pdf_vector `
  --api-key-env MODEL_B_API_KEY --base-url <B兼容地址> --model <B模型快照> `
  --api-profile <generic或kimi_k2> `
  --output tmp/model-b-development.jsonl
```

公开及合成数据只记为 `development`。真实、脱敏、独立人工复核的工厂图纸才能使用 `--dataset shadow --shadow-data-attested`。公开数据的许可与数据泄漏风险见[公开机加工图纸评测源核验](../research/public-machining-drawing-evaluation-sources.md)。

每个“字段 × 输入类型”必须同时满足：

- 至少 150 个公开/合成开发样本；
- 至少 300 个独立真实影子复核样本；
- 精确率不低于 98%，召回率不低于 90%；
- 证据定位率不低于 95%；
- 不支持输入幻觉率低于 1%；
- 无冲突；
- 最近 100 个真实样本没有关键字段错误值。

评分命令只输出盲态候选，不揭示厂商：

```powershell
factory-rfq-drawing-promotion `
  --candidate-a tmp/model-a-all.jsonl `
  --candidate-b tmp/model-b-all.jsonl `
  --output tmp/drawing-promotion.json
```

晋级后用 `Get-FileHash -Algorithm SHA256 tmp/drawing-promotion.json` 固定结果文件，并把获胜盲态标签、结果路径和哈希配置到生产环境；启动时会重新核对推荐标签、所有 cohort 的 `eligible/reason_codes` 以及文件哈希。模型供应商映射仍由不参与评分的人单独保管。

映射证明 JSON 的 schema v2 固定包含 `schema_version/candidate_label/model_id/model_revision/api_profile/base_url/promotion_result_sha256`，生产启动会核对其独立 SHA-256。生产 Verifier 只允许晋级结果中实际通过的“字段 × 输入类型”组合进入 `verified`；未覆盖的组合仍保留在完整报告为未解决候选，不进入精简摘要。输入类型固定为 `pdf_vector / pdf_scan / image`。

没有候选达到全部门槛时，输出码为 `2`，不得为了赶进度降低门槛。两个候选完全同分时不自动选胜者；在精度门槛满足后再用实测单图成本和延迟选择唯一生产模型。

## 扫描图报价兜底

当附件是 `pdf_scan` 或普通图片，并且确定性解析没有取得可用于外形与复杂度判断的几何事实时，视觉适配器才启用报价优先兜底；矢量 PDF 和 STEP 链路保持原行为，扫描图中已取得的标题栏事实不会阻止兜底。兜底只提取总外形候选、可见螺纹、一般公差、去毛刺/倒钝要求以及按数量归组的孔、槽、型腔、台阶等报价相关特征，不展开全部普通尺寸，也不补猜材料、隐藏结构或工艺。

兜底新增的外形、复杂特征和扫描螺纹始终是带页码、坐标框和置信度的 `uncertain` 候选，纯视觉重复命中不会直接晋级为已验证事实。总外形候选允许一次局部复检；该可选复检失败时保留首次证据并阻止正式报价，不把整张图纸任务标为失败。孔槽组合不重复调用视觉模型，首页归组说明使用简体中文并保留原图文字作为证据。模型不得用 `None`、`unknown` 或“未指定”等占位值凑字段；服务端会丢弃此类占位候选，看不清或图上没有的字段必须省略。

## 当前明确限制

- DWG、原生 SolidWorks、Creo 等厂商格式尚无确定性适配器，按附件级 `unsupported` 处理。
- AP242 PMI 读取依赖源 STEP 实际携带语义 PMI；只有截图或几何外形时不会补猜尺寸与公差。
- Linux 的本地 OCR 适配器尚未配置；PDF 文字层、外部视觉和 STEP 仍可工作。
- 生产管理 API 仍由受信身份创建和查询任务；独立 Demo 只暴露会话隔离的公开分析别名，询盘 Agent 在应用内部只消费已冻结的安全摘要。

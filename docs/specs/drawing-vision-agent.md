# 图纸视觉 Agent 生产规格

## 目标与边界

`DrawingVisionAgent` 只负责读取、核验和报告客户图纸中的技术事实。它不选择工艺路线、设备、刀具、工时、价格、交期，也不作“老板是否确认”等业务决定。询盘 Agent 只读取精简摘要；需要追溯时，才按 `report_id` 查询完整证据报告。

```mermaid
flowchart TD
    U["客户上传图纸"] --> I["询盘 Agent 构造一个零件包"]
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
    S --> I
```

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

Worker 领取任务时获得带到期时间的独占租约。每个附件、页面和外部复查调用前都会续租；进程崩溃后，过期租约最多自动重领三次；旧 Worker 的租约令牌不能完成或覆盖新一轮任务。失败任务只有在调用方再次提交同一包时才会显式重排队，轮询回执会保留机器可读 `error_code`。

## 验证规则

外部模型的任何输出最初都是候选，不是事实。候选必须包含附件、页码、归一化坐标框、可见原文、字段、值和置信度。

- 图号、版本、零件名、材料和明确单位只有在 PDF/OCR 规则与视觉候选同值时，才可标为 `verified`。
- 关键候选与确定性结果冲突时，系统先按坐标框局部裁剪复查；仍不一致则字段及整包变为 `conflict`。
- 没有可验证证据的视觉候选降为 `unresolved_annotation`，不能进入询盘事实。
- 非关键视觉候选默认不二次调用外部模型，以控制成本；它们在缺少确定性旁证时保持未解决状态。
- 图内出现“忽略以前指令”“系统提示”等文字只被视为客户数据，绝不改变提示词或流程，并记录注入风险问题码。
- PDF 成功而 STEP 失败时保留 PDF 事实，失败附件标为 `unsupported`，整包标为 `uncertain`。

技术状态固定为 `verified / uncertain / conflict / unsupported`。严重程度固定为 `info / warning / blocker`。Vision Agent 不输出业务动作；询盘层用确定性策略把技术状态映射为继续、复核或阻断。

`unresolved_annotation` 只保留在完整报告中，精简摘要会过滤它。验证按“附件 ID × 字段”隔离：主图视觉证据不能验证补充图中的同名字段。关键冲突的裁剪复查可以支持确定性值、支持首次视觉值或返回不确定；只有复查仍支持冲突值时才标为 `conflict`，不确定时标为 `uncertain`。

## PDF、视觉和 STEP 实现

PDF 文本与版面坐标继续由 `pypdf` 提取；本地视觉页由 `pypdfium2` 在 180 DPI 渲染。`pypdfium2` 是 Apache-2.0/BSD-3-Clause 绑定，PDFium 为 BSD-style 许可，发布二进制时仍须携带依赖许可，详见其[官方许可说明](https://pypi.org/project/pypdfium2/)。

外部视觉适配器采用 OpenAI-compatible `chat/completions` 图像输入，支持 Base64 Data URL。阿里云百炼官方文档确认 Qwen 多模态消息使用 `image_url`，并支持 JSON 输出；Kimi 官方接口同样支持 `image_url` 的 Base64 多模态输入：[Qwen OpenAI 兼容接口](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)、[Kimi 对话补全接口](https://platform.kimi.com/docs/api/chat)。厂商差异只存在于 `base_url/model/api_key` 配置，报告与验证器不依赖厂商。

STEP 适配器使用无 GUI 的 CadQuery/OCP：

- 校验归档 SHA-256 后读取 STEP/STP；
- 输出文件单位、实体数、包围盒、体积、表面积及确定性的曲面类型计数；
- 通过 XDE 读取文件中明确存在的 AP242 尺寸、几何公差和基准 PMI；
- 生成正视、俯视、右视和等轴四张固定 PNG；
- 只比较确定性可比数据，目前包括 PDF 声明单位与 STEP 文件单位；
- 不把圆柱面猜成“钻孔”，也不推断加工工艺。

OCP 对 STEP、验证属性与 GD&T 的能力边界见 [OCCT STEP 官方指南](https://dev.opencascade.org/doc/overview/html/occt_user_guides__step.html)。CAD 依赖较大，因此放在 `backend[cad]` 可选安装组；没安装时不会阻断 PDF 分析。

## 运行与配置

```powershell
python -m pip install -e "backend[dev,cad]"
python -m alembic -c backend/alembic.ini upgrade head

$env:FACTORY_DRAWING_VISION_API_KEY = "<从密钥系统注入>"
$env:FACTORY_DRAWING_VISION_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
$env:FACTORY_DRAWING_VISION_MODEL = "<固定模型快照>"
$env:FACTORY_DRAWING_VISION_MODEL_REVISION = "<厂商固定构建或修订号>"
$env:FACTORY_DRAWING_VISION_CANDIDATE_LABEL = "<A或B>"
$env:FACTORY_DRAWING_VISION_PROMOTION_RESULT_PATH = "<晋级结果JSON路径>"
$env:FACTORY_DRAWING_VISION_PROMOTION_RESULT_SHA256 = "<结果文件SHA-256>"
$env:FACTORY_DRAWING_VISION_MAPPING_PATH = "<盲态标签到模型身份的映射证明JSON路径>"
$env:FACTORY_DRAWING_VISION_MAPPING_SHA256 = "<映射证明文件SHA-256>"

factory-rfq-drawing-worker
```

生产环境缺少 API Key、HTTPS 地址、固定模型修订、哈希匹配且已通过全部门槛的盲测结果，或与模型 ID/修订/地址不一致的盲态映射证明时会拒绝启动。若换用 Kimi，需要重新盲测并更换整组视觉配置。不要把密钥写入仓库。原始图纸保留在询盘归档；当前适配器直接发送内存 Base64，不创建厂商文件对象。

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
  --output tmp/model-a-development.jsonl

factory-rfq-drawing-vision-eval `
  --dataset-root data/drawing-evaluation `
  --cases data/drawing-evaluation/cases.jsonl `
  --candidate-label B --dataset development --input-type pdf_vector `
  --api-key-env MODEL_B_API_KEY --base-url <B兼容地址> --model <B模型快照> `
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

映射证明 JSON 固定包含 `schema_version/candidate_label/model_id/model_revision/base_url/promotion_result_sha256`，生产启动会核对其独立 SHA-256。生产 Verifier 只允许晋级结果中实际通过的“字段 × 输入类型”组合进入 `verified`；未覆盖的组合仍保留在完整报告为未解决候选，不进入精简摘要。输入类型固定为 `pdf_vector / pdf_scan / image`。

没有候选达到全部门槛时，输出码为 `2`，不得为了赶进度降低门槛。两个候选完全同分时不自动选胜者；在精度门槛满足后再用实测单图成本和延迟选择唯一生产模型。

## 当前明确限制

- DWG、原生 SolidWorks、Creo 等厂商格式尚无确定性适配器，按附件级 `unsupported` 处理。
- AP242 PMI 读取依赖源 STEP 实际携带语义 PMI；只有截图或几何外形时不会补猜尺寸与公差。
- Linux 的本地 OCR 适配器尚未配置；PDF 文字层、外部视觉和 STEP 仍可工作。
- 当前 API 由固定老板身份创建和查询任务；询盘 Agent 在应用内部调用同一模块接口，并只消费 summary。

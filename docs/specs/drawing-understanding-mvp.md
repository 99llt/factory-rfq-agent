# 机加工图纸理解 MVP

## 目标

客户图纸先经过安全归档、哈希校验和病毒扫描，再由独立的图纸理解模块提取带证据的候选事实。图纸解析不是 RAG，也不是由对话 Agent 自由选择是否执行；Trial Worker 在进入对话 Agent 前确定性调用它。

```text
客户图纸
  → 附件归档 / SHA-256 / 扫描 / 客户隔离
  → DrawingUnderstandingApplication
  → 字段候选 + 页码/行号证据 + 置信度 + blocker
  → 冻结 DrawingAnalysisSnapshot（供重试与一键重放复用）
  → Trial Worker 节点日志
  → ConversationTurn 的压缩图纸上下文
  → 对话 Agent 整理并强制交老板确认
```

## 当前支持范围

- 文本型 PDF：逐页读取标题栏和技术文字。
- PNG、JPEG、BMP、TIFF：在 Windows 部署中使用本地 Windows Media OCR。
- 扫描 PDF：在 Windows 部署中本地逐页渲染并 OCR。
- 候选字段：图号、版本、零件名称、材料、单位、一般公差、尺寸公差、形位公差、粗糙度、螺纹、表面处理、热处理和检验要求。
- 任意其他格式仍可通过原附件接口归档；没有可靠 Adapter 时返回 `unsupported`，不猜测内容。

STEP/STP、IGES、DXF、DWG、STL 和厂商私有 CAD 当前不做几何语义解析。内部验证阶段应要求客户同时提供 PDF 工程图；后续为 STEP/DXF 增加独立 CAD Adapter，而不是把 CAD 字节交给语言模型。

## 安全门禁

- 只读取 `accepted/` 下、已绑定客户的附件引用。
- 读取后重新校验文件大小和 SHA-256；不一致直接失败。
- 每个候选事实都带附件哈希、页码、行号和有界文本证据。
- 顶层分析结果与每条 Evidence 必须绑定同一附件 ID 和 SHA-256；不一致直接拒绝。
- 每条消息最多处理 5 份附件；解析器限制文件大小、页数、字符数和处理时长。
- OCR 事实、冲突、无单位、无法解析和不支持格式一律需要老板复核。
- 图纸中的提示词/指令文本会被阻断，不能作为事实进入 Agent。
- 原图、Base64、完整 OCR 文本和异常详情不进入 DeepSeek，也不写节点日志。
- 未经老板确认的图纸事实不能触发自动报价、交期承诺或生产放行。

## 人工验证流程

1. 老板在试运行客服台选择一份或多份客户图纸。
2. 浏览器计算 SHA-256，调用 `POST /api/v1/attachments` 上传归档。
3. 客服台调用 `POST /api/v1/drawing-analyses`，展示字段、置信度、页码证据、warning 和 blocker。
4. 图纸附件 ID 随 `POST /api/v1/trial/messages` 进入现有队列。
5. Trial Worker 再按归档哈希解析，记录 `drawing_analysis_completed` 节点，然后调用对话 Agent。
6. Worker 冻结标准化分析结果；失败重试和一键重放复用相同快照，不重新猜测图纸。
7. 对话 Agent 只消费压缩候选，并输出 `drawing_requires_owner_review`；老板确认后才可进入后续报价流程。

节点日志至少记录附件 ID、解析状态、解析器版本、字段数量/类型、阻塞代码、是否需复核及 Evidence ref，不记录原文件或完整 OCR。

## 后续 Adapter 顺序

1. 用工厂脱敏 PDF/图片建立字段与证据定位评测集。
2. 增加老板逐字段接受、修改、拒绝命令；当前已冻结分析摘要，但尚未形成正式字段裁决记录。
3. 接 STEP/STP 几何 Adapter，提取实体数、包围盒、体积、表面积和基础特征。
4. 接 DXF 2D 实体 Adapter；DWG 通过受控转换器或商业 SDK。
5. 只有评测达到工厂阈值后，才允许已确认字段进入工艺与报价准备 Skill。

## 当前边界

- 当前是“文字与标注候选理解”，不是完整几何特征识别；不会从 STEP/DWG 自动推断装夹、刀路或加工工时。
- 图纸分析 API 为内部验证提供同步结果；唯一 Worker 已有单文件限制，但生产规模仍应把 PDF/CAD 解析放进独立受限进程，才能做到可强制终止的端到端超时。
- 所有图纸事实目前都必须由老板确认，尚未直接进入自动报价。

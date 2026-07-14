# 机加工资料处理系统：业务资料与文件格式调研

> 调研日期：2026-07-14。范围：单家 CNC 机加工厂、老板单用户内测的资料处理/知识数据库。本文只使用标准组织、行业组织、原厂格式文档和制造服务商第一方资料。文中“来源事实”与“项目建议”分开表述；P0/P1/P2 是本项目的实施优先级，不是行业标准等级。

## 结论摘要

1. **数据库必须把“业务资料类型”和“文件格式”分开。** `.pdf` 可能是图纸、SOP、报价单或检验报告；`.xlsx` 可能是 BOM、材料价格表、设备台账或测量结果。扩展名只能选择解析器，不能决定资料分类和落库位置。
2. **同一文件可以同时产生 SQL 数据、RAG 文本和原件归档。** 原件永远归档；可重复筛选、计算和关联的字段先进入 SQL 候选区；说明、规则、备注和上下文进入 RAG；CAD、NC 程序和测量原始文件在没有专用解析器时只归档。
3. **首版应“广接收、窄解析”。** P0 真正解析文本型 PDF、DOCX、XLSX、CSV、TXT/Markdown；常见 CAD、图片、NC 程序也允许上传，但先只保存原件和人工填写的元数据，不能因为系统暂时不会解析就拒收有价值的询单资料。
4. **3D 模型与 2D 图纸通常共同构成机加工询价技术包。** Protolabs 的官方 FAQ 接受 SLDPRT、PRT、IGES、STEP、ACIS、Parasolid 等 3D 格式并允许附带 2D 图纸；Fictiv 要求 CNC 使用参数化实体模型，图纸以 PDF 随 CAD 一起上传；Xometry 也列出了 STEP、SLDPRT、IPT、PRT、SAT、Parasolid 等实体格式。[Protolabs FAQ](https://www.protolabs.com/resources/faqs/)、[Fictiv 支持格式](https://www.fictiv.com/help/uploading-and-organizing-parts/what-file-formats-does-fictiv-support)、[Xometry 支持格式](https://community.xometry.com/kb/articles/643-what-file-types-does-xometry-accept)
5. **不要把 CAD/NC/CMM 文件原始内容直接切块向量化。** STEP/DXF 内的大量坐标、实体编号和控制代码不等于可读知识；首版只把文件级元数据、经验证的摘要和配套图纸说明放入 RAG。完整几何、PMI、刀路和测量语义需要专用解析器及人工校验。

## 1. 本项目的两层分类

用户上传时继续选择已经确认的大类：

- 工艺技术
- 质量规范
- 设备材料
- 报价商务
- 包装物流
- 其他

AI 再写入独立的 `document_type` 细分类。机加工行业中，产品定义资料非常重要；在不增加用户大类的前提下，建议把它放在 `工艺技术 > 产品图纸/产品定义`，数据库仍将其作为独立类型处理。

| 用户大类 | 建议的 AI 细分类 | 典型内容 |
|---|---|---|
| 工艺技术 | 产品图纸/产品定义、BOM、工艺路线、工序卡、装夹/调机卡、作业指导书、刀具清单、NC 程序 | 零件几何、材料与表处要求、工序顺序、设备/刀具/夹具、参数、注意事项 |
| 质量规范 | 质量标准、检验计划、检验报告、首件报告、材料证明、不合格报告、量具校准 | 公差与验收条件、测量结果、证书、偏差及处置 |
| 设备材料 | 设备能力表、设备说明书、刀具/夹具目录、材料牌号与规格、材料价格表 | 行程、精度、转速、尺寸范围、单位价格、生效日期、供应商 |
| 报价商务 | 询价单、报价单、采购订单、价格目录、付款/交付条款 | 客户/供应商、料号、数量、币种、单价、交期、有效期、条款 |
| 包装物流 | 包装规范、标签规范、装箱单、运输要求 | 包材、包装数量、重量/尺寸、标签、运输限制 |
| 其他 | 邮件正文、混合文档、暂未识别资料 | 先进入待确认区，不自动发布 |

此拆分与正式制造数据模型相符：ISO 10303-240 对机加工工艺计划覆盖工艺路线、工序与装夹顺序、几何与尺寸公差、材料、标准引用、作业指导、资源及 NC 编程支持信息。[ISO 10303-240:2005](https://www.iso.org/standard/37836.html)

## 2. 机加工初始资料通常出现的格式

### 2.1 2D 工程图

常见输入包括数字文本 PDF、扫描 PDF、TIFF/JPEG/PNG 图片，以及 DWG/DXF 等 CAD 图纸。ASME Y14.5 明确工程图或数字模型会承载尺寸、公差和 GD&T 等设计要求，因此图纸不是普通说明文档，自动抽取结果必须人工确认。[ASME Y14.5](https://www.asme.org/codes-standards/find-codes-standards/dimensioning-and-tolerancing/2018)

PDF 是面向跨环境交换和查看的电子文档格式，但标准并不保证每份 PDF 都有可提取文本层；系统必须区分“数字文本 PDF”和“只有页面图像的扫描 PDF”。[ISO 32000-1](https://www.iso.org/standard/51502.html)

DXF 是 Autodesk 定义的带标签绘图数据表示，可为 ASCII 或二进制；DWG 是 AutoCAD 原生数据格式且存在版本兼容问题。因此即使 ASCII DXF 看起来像文本，也不应交给普通文本切块器处理，而应走 CAD 解析器。[Autodesk DXF 格式](https://help.autodesk.com/cloudhelp/2021/ENU/AutoCAD-DXF/files/GUID-235B22E0-A567-4CF6-92D3-38A2306D73F3.htm)、[Autodesk DWG 兼容性](https://help.autodesk.com/view/ACADWEB/ENU/?caas=caas%2Fsfdcarticles%2Fsfdcarticles%2FAutoCAD-drawing-file-format.html)

**首版落库：**原图归档；从文本型 PDF 抽取标题栏、图号、版本、材料、表处、通用公差和备注作为 SQL 候选；说明与技术备注进入询单范围 RAG。扫描件进入“待 OCR”，DWG/DXF 只存文件元数据。

### 2.2 3D CAD、装配与网格模型

机加工询价常见的中性实体格式为 STEP/STP、IGES/IGS、ACIS/SAT、Parasolid/X_T/X_B；也会收到 SLDPRT、PRT、IPT、CATPART、JT 等原生或厂商格式。STEP AP242 的正式范围包括零件、装配、原材料、配置/版本和长期归档等产品数据；STEP Part 21 定义的是产品数据交换的文本编码，不能把“文本编码”误认为“适合普通 RAG”。[ISO 10303-242:2025](https://www.iso.org/standard/84300.html)、[ISO 10303-21:2016](https://www.iso.org/standard/63141.html)

STL、OBJ 等网格格式不能等同于可机加工的参数化实体。Fictiv 明确说明 CNC 需要参数化模型、网格不适用；Protolabs Network 也说明 STL/OBJ 不适合其 CNC、钣金和注塑报价精度要求。[Fictiv 支持格式](https://www.fictiv.com/help/uploading-and-organizing-parts/what-file-formats-does-fictiv-support)、[Protolabs Network CAD 上传](https://www.hubs.com/help-center/ordering-custom-parts/1-uploading-parts/uploading-cad-files/)

**首版落库：**全部原件归档；SQL 只保存文件级元数据，如料号、版本、声明单位、零件/装配、格式、哈希及与 2D 图纸的配套关系。P0 不从几何自动生成尺寸、体积、工艺或报价事实，也不把 STEP/DXF 原文放入 RAG。

### 2.3 询价、报价、订单与 BOM

单家工厂首先会遇到 PDF、DOCX、XLSX、CSV 和邮件附件；成熟供应链还可能用 X12 或 GS1 EANCOM EDI。X12 840 的官方示例包含询价编号、买卖双方、料号、数量和期望日期，843 用于返回价格、交期和条款，850 用于采购订单；GS1 EANCOM 也覆盖询价、报价、订单、物流与财务消息。[X12 840 示例](https://x12.org/examples/004010x354/example-01-basic-request-quotation)、[X12 交易集](https://x12.org/products/transaction-sets)、[GS1 EANCOM 消息](https://support.gs1.org/support/solutions/articles/43000734250/)

DOCX/XLSX 属于 Office Open XML 家族，规范定义了文字、表格和电子表格文档的表示与封装；CSV 有 RFC 4180 描述的行列格式。这些都适合首版做确定性解析，再交给 AI 做字段映射，不必先用视觉模型读表格。[ECMA-376](https://ecma-international.org/publications-and-standards/standards/ecma-376/)、[RFC 4180](https://www.rfc-editor.org/info/rfc4180/)

**首版落库：**询价/订单头、行项目、料号、数量、单位、币种、价格、交期、版本和有效期进入 SQL 候选；特殊条款和备注进入 RAG；原件归档。BOM 必须保留父项、子项、层级、用量、单位、替代料和版本，不能只保存一段 AI 摘要。

### 2.4 工艺卡、作业指导、刀具与 NC 程序

工艺路线、工序卡、装夹卡和作业指导通常以 XLSX、DOCX、PDF、CSV 或文本存在；它们同时包含结构化工序字段与自然语言经验，适合 SQL + RAG 双路。刀具主数据可参考 ISO 13399 的类别、属性和值域思想，但首版不必实现完整标准模型。[ISO 13399-1](https://www.iso.org/standard/36757.html)

NC/G-code 常见扩展名会因控制器和软件不同而变化，例如 `.nc`、`.tap`、`.ngc`、`.gcode`。ISO 6983 规定数控机床程序的数据格式和地址字，但具体控制器仍可能存在方言、宏和机床相关状态。[ISO 6983-1:2009](https://www.iso.org/standard/34608.html)

**首版落库：**工序号、工序名称、设备类型、刀具、夹具、标准工时和经过确认的参数进入 SQL 候选；操作方法、安全/质量注意事项进入 RAG；NC/CAM 原文件只归档并关联零件、版本、机床/控制器。未经专用解释器和仿真，禁止 AI 根据 NC 文本做可执行结论。

### 2.5 材料、价格、设备能力与说明书

材料清单、供应商价格、设备能力和刀具/夹具台账通常适合用 XLSX/CSV 导入；供应商目录、机床说明书和维护手册通常以 PDF/DOCX 存在。材料质量证明还会以 PDF 或扫描图像随批次提供。BS EN 10204 的范围包括金属产品随订单提供的检验文件和证明，说明材料证明应与材料、炉批/批次及订单建立关系，而不是只进入向量库。[BS EN 10204](https://knowledge.bsigroup.com/products/metallic-products-types-of-inspection-documents)

**首版落库：**牌号、标准、形态/规格、供应商、单位、含税口径、价格、生效日期；机床型号、行程、精度、主轴、承重和能力边界进入 SQL 候选。手册中的操作、保养、限制和故障说明进入 RAG。价格必须带币种、计价单位、生效时间和来源位置。

### 2.6 质量、检验与测量数据

常见业务资料包括检验规范、检验计划、尺寸报告、首件报告、材料证明、校准证书和不合格报告，初始载体多为 PDF、XLSX、CSV 或扫描图像。更正式的数字质量格式包括 QIF 和 DMIS：QIF 是基于 XML 的制造质量信息框架，可表示测量计划、资源、规则、结果和统计；DMIS 用于在计算机与检验设备之间双向传递检验程序及结果。[DMSC QIF](https://qifstandards.org/about-qif/)、[DMSC DMIS](https://qifstandards.org/download-dmis/)

DMSC 还特别指出，PDF/TXT/TIF/CSV/XLS/STEP/JT/IGES/PRT/QIF/XML 等质量与制造数据并存，而 PDF 形式的 CMM 报告不利于软件数据挖掘。这支持“PDF 首版人工审核抽取、QIF/DMIS 后续专用解析”的路线。[DMSC QIF 白皮书](https://qifstandards.org/whitepaper-why-qif-matters-a-road-map-for-digital-manufacturing/)

**首版落库：**检验特性、名义值、上下限、单位、实测值、判定、批次/序列号、量具和检验时间进入 SQL 候选；标准解释、抽样规则、偏差说明和处置意见进入 RAG；签章报告、证书及 CMM 原始文件归档。任何公差或判定字段都必须保留页码、表格/单元格位置并由老板确认。

### 2.7 设备运行数据

设备静态资料可以作为文档上传，但实时状态、轴/主轴、报警、程序、作业和过程数据不应长期依赖“上传文件”。MTConnect 提供制造设备数据的开放标准和 XML schema；OPC UA 的 CNC/机床信息模型定义了轴、主轴、通道、报警、作业等结构化接口，并支持 Binary、XML 和 JSON 编码。[MTConnect 文档](https://www.mtconnect.org/documentation)、[OPC UA CNC 信息模型](https://reference.opcfoundation.org/specs/OPC-40502/5)、[OPC UA 编码](https://reference.opcfoundation.org/specs/OPC-10000-6/5)

**项目建议：**CSV/XML/JSON 离线日志首版可归档并做受限导入；MTConnect/OPC UA 属于 P2 连接器和时序/事件数据，不进入普通 RAG 文档上传流水线。

## 3. P0 / P1 / P2 格式支持矩阵

“支持”需要拆成两件事：**允许上传保存**与**能够可靠解析发布**。P0 可以接收比它能解析更多的格式。

| 优先级 | 格式/扩展名 | P0/P1/P2 行为 | 默认落库 |
|---|---|---|---|
| P0 解析 | 文本型 `.pdf` | 提取页、段落、表格；识别文档细分类；保留页码 | 原件 + RAG + SQL 候选 |
| P0 解析 | `.docx` | 解析标题、段落、表格、页眉页脚；不执行嵌入对象/宏 | 原件 + RAG + SQL 候选 |
| P0 解析 | `.xlsx` | 按工作表、行、列、单元格解析；同时保存公式文本和显示/缓存值，不能默默重算 | 原件 + SQL 候选；说明单元格可进 RAG |
| P0 解析 | `.csv`、`.tsv` | 编码/分隔符检测、列名映射、单位与类型校验 | 原件 + SQL 候选 |
| P0 解析 | `.txt`、`.md` | 文本清洗、章节切分 | 原件 + RAG；识别出的字段进 SQL 候选 |
| P0 受限解析 | `.json`、`.xml` | 只做安全语法解析；命中已知 schema 才映射 SQL，未知结构只预览并待确认。JSON 是结构化文本交换格式；XML/QIF/设备 XML 的语义不能只靠扩展名判断。[RFC 8259](https://www.rfc-editor.org/rfc/rfc8259.html)、[W3C XML](https://www.w3.org/TR/xml/) | 原件 + 待确认候选 |
| P0 接收、仅归档 | `.step/.stp`、`.iges/.igs`、`.sat`、`.x_t/.x_b`、`.sldprt`、`.prt`、`.ipt`、`.catpart`、`.jt`、`.stl` | 校验文件类型、大小、哈希；记录用户声明的料号/版本/单位；不解析几何 | 原件 + 文件元数据 SQL |
| P0 接收、仅归档 | `.dwg`、`.dxf`、`.dwf/.dwfx` | 记录图号、版本和配套关系；不当普通文本切块 | 原件 + 文件元数据 SQL |
| P0 接收、待 OCR | 扫描 `.pdf`、`.png`、`.jpg/.jpeg`、`.tif/.tiff`、`.bmp` | 检测无文本层或图像文件，状态标为 `ocr_required`，不自动发布事实 | 原件 |
| P0 接收、仅归档 | `.nc`、`.tap`、`.ngc`、`.gcode` 及 CAM 原生项目 | 只关联零件、版本、控制器/机床（若用户提供） | 原件 + 文件元数据 SQL |
| P1 | 扫描 PDF/图片 OCR | OCR、版面/表格恢复；工程图与检验报告抽取必须人工确认 | 原件 + RAG + SQL 候选 |
| P1 | 旧版 `.doc`、`.xls`；宏格式 `.docm/.xlsm` | 沙箱转换或专用解析，永不执行宏。微软说明 `.xls` 是 OLE 复合文件中的二进制记录；宏也可能携带恶意代码。[MS-XLS 结构](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/2e6147d9-e8ad-48b0-9ff7-bbfc51ca950d)、[Microsoft 宏安全](https://learn.microsoft.com/en-us/microsoft-365-apps/security/internet-macros-blocked) | 原件 + 转换派生件 + 候选 |
| P1 | `.eml`、`.msg`、`.zip` | 邮件正文/附件关联；压缩包递归解包、数量/深度/解压尺寸限额，防止压缩炸弹 | 原件 + 子文件关系 |
| P1 | STEP/DXF 基础解析 | 生成预览、提取格式版本、单位、包围盒/基本属性；自动事实仍待确认 | 原件 + CAD 元数据 SQL；人审摘要进 RAG |
| P1（按实际样本启用） | QIF/XML、DMIS/文本 | 使用 schema/语法解析质量计划与结果；只有工厂确实收到此类文件才开发 | 原件 + 质量 SQL 候选 |
| P2 | 原生 CAD/装配/PMI、DWG 完整语义 | 商业或开源 CAD 内核、版本兼容、装配引用、PMI/GD&T 语义验证 | 产品定义库/SQL + 原件；派生摘要可进 RAG |
| P2 | CAM 项目和 NC/G-code 语义 | 按 CAM/控制器/机床方言解析、仿真和安全校验 | 工艺/程序库 + 原件，不直接进 RAG |
| P2 | CMM/量仪厂商原生格式 | 厂商 SDK 或导出 QIF/DMIS/CSV 后解析 | 质量结果库 + 原件 |
| P2 | X12/EDIFACT、ERP/MES、MTConnect、OPC UA | 做系统连接器或流式采集，不走普通文档上传 | 业务 SQL / 事件或时序库 |

## 4. SQL、RAG、归档的具体判定

| 内容单元 | SQL | RAG | 归档 |
|---|---:|---:|---:|
| 图号、料号、版本、材料、数量、单位、尺寸/公差候选 | 是 | 可选摘要 | 原图必须 |
| BOM 行、询价/报价/订单行、材料价格、设备参数 | 是 | 备注可进 | 原件必须 |
| SOP、质量规范、加工经验、故障说明、商务/包装条款 | 可抽关键字段 | 是 | 原件必须 |
| 工艺路线/工序卡 | 工序、设备、刀具、工时等 | 方法、注意事项 | 原件必须 |
| 检验结果与证书 | 特性、上下限、实测、判定、批次 | 说明与处置 | 签章原件必须 |
| STEP/DWG/DXF/原生 CAD、CAM、NC、CMM 原始内容 | P0 仅文件元数据 | 否；仅经审核摘要 | 是 |
| 实时设备状态/报警/轴数据 | 事件/时序表 | 否 | 可按策略冷归档 |

建议所有结构化抽取先进入 `structured_fact_candidates`，至少包含 `entity_type`、`payload_json`、`source_document_id`、`page/sheet/cell_range`、`unit`、`confidence`、`validation_status` 和 `review_status`。老板确认后再发布到正式业务表。

即使内测暂不做人员权限，仍要保留 `knowledge_scope = factory | inquiry | customer`。客户图纸、客户报价和单次询价附件默认属于 `inquiry`，不能自动进入全厂公共 RAG；厂内 SOP、设备能力和通用质量规范才适合发布为 `factory` 知识。这是知识污染边界，不是人员权限功能。

## 5. 给首版实现的收敛建议

P0 后台上传白名单建议直接分成：

- **可解析并生成待审核结果：** PDF、DOCX、XLSX、CSV、TXT、Markdown；JSON/XML 只做受限解析。
- **可上传但显示“暂不解析，仅归档”：** STEP/STP、IGES/IGS、SAT、X_T/X_B、SLDPRT、PRT、IPT、CATPART、JT、STL、DWG、DXF、DWF/DWFx、NC/TAP/NGC/GCODE。
- **可上传但显示“需要 OCR”：** 扫描 PDF、PNG、JPG/JPEG、TIF/TIFF、BMP。
- **暂不自动处理：** 加密/口令文件、损坏文件、旧 DOC/XLS、宏文件、邮件、压缩包、原生 CAM/CMM 项目；原件隔离保存并给出明确状态。

第一批用于验收流水线的真实样本应各选 2–3 份：设备能力表（XLSX）、材料价格表（XLSX/CSV）、工艺/SOP（DOCX/PDF）、质量规范或检验报告（PDF/XLSX）、客户技术包（STEP + PDF 图纸）。这组样本刚好覆盖 SQL、RAG、双路、仅归档和配套文件关系五种行为。

首版成功标准不是“支持最多扩展名”，而是：每份文件有原件、版本、哈希、用户大类、AI 细分类、处理状态和可追溯来源；任何 SQL/RAG 发布都要经过老板确认；系统对不能可靠解析的 CAD、扫描件和专用格式明确降级为归档，而不是猜测。

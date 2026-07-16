# 机加工图纸 / CAD 识别：公开训练与评测数据调研

> 调研日期：2026-07-16。范围：面向单家机加工工厂询单 Agent 的 2D 工程图理解、STEP/CAD 几何解析、机加工特征识别与持续评测。本文只采用数据集作者、大学/政府数据仓库、项目官方仓库和论文原文等一手来源。许可证判断用于工程选型，不构成法律意见。

## 结论先行

1. **不能把“网上找类似图纸”直接等同于训练。** 公开数据应先形成可复现评测集，再决定是否微调。当前最缺的是字段级真值（尺寸、公差、GD&T、粗糙度、螺纹、材料、热处理、表面处理、标题栏/BOM）和工厂老板的纠错记录，而不是更多无标签图片。
2. **2D 读图、3D CAD 解析必须分成两条数据线。** MFCAD/MFCAD++、ABC、Fusion 360 Gallery 主要是 3D B-Rep/STEP 数据，能训练几何与机加工特征能力，但不能直接训练 PDF 图纸中的尺寸、公差、材料和标题栏识别。
3. **首批可安全落地的公开数据是：**
   - NIST MBE/PMI 测试件：作为 2D PMI 与 STEP AP242 的权威小型评测集；
   - MFCAD 与 MFCAD++：作为 STEP 机加工特征训练集；
   - ABC 的一个 10,000 模型分块：只用于 CAD 解析器健壮性与几何预训练；
   - MUSE、CADGenBench：只作为视觉/几何推理的隔离测试集，不进入训练。
4. **Fusion 360 Gallery 不应进入本工厂商业系统的训练集。** Autodesk 官方许可证只允许非商业研究；TechMB 又基于该数据，虽然自身数据卡写 CC BY 4.0，但仓库同时附带 Autodesk 的非商业许可证，存在明显上游许可证冲突。
5. **真正提高询单读图准确率的主数据应来自工厂内部。** 首期目标应是 100–300 份脱敏真实询单图纸，由老板对每个字段做接受/修改/拒绝；公开数据用于预热与回归测试，内部纠错才用于校准工厂语境。

## 1. 数据准入规则

数据只有同时满足以下条件，才进入 `approved`：

- 来源页和下载入口由作者/机构直接维护；
- 数据内容许可证明确，并允许项目预期用途；不能只因为代码仓库有 MIT 许可证，就推定仓库内第三方图纸也已获授权；
- 格式、版本、规模、标签定义可追溯；
- 下载后能记录 SHA-256、字节数、来源 URL、获取日期和许可证快照；
- 训练集、验证集、测试集按**原始零件/客户/零件族**分组，不能把同一 CAD 派生出的不同视图分到不同集合；
- 未知来源、含客户标识或可能受出口管制/保密协议约束的图纸一律隔离。

状态定义：

- `approved_training`：许可证和标签适合训练；
- `approved_eval_only`：只做隔离评测，避免基准污染；
- `quarantine`：价值可能较高，但许可证、规模或来源尚未核清；
- `rejected`：不适合本项目或不能证明授权。

## 2. 可准入的 3D CAD / 机加工特征数据

### 2.1 MFCAD（推荐：`approved_training`）

| 项目 | 核验结果 |
|---|---|
| 官方入口 | [hducg/MFCAD](https://github.com/hducg/MFCAD) |
| 许可证 | 仓库根目录 [MIT License](https://raw.githubusercontent.com/hducg/MFCAD/master/LICENSE)，允许使用、修改、分发和商业使用，需保留版权与许可证声明。 |
| 规模 | 原论文报告 15,488 个合成 CAD 模型、16 类平面机加工特征；论文由 MFCAD++ 作者在 [Hierarchical CADNet 论文](https://pureadmin.qub.ac.uk/ws/portalfiles/portal/328098955/1_s2.0_S0010448522000240_main.pdf) 中给出该统计。 |
| 格式与标签 | 仓库 `dataset/step` 中为 STEP；模型带机加工特征标签，配套 PythonOCC 浏览脚本。 |
| 适用 | STEP 读取、B-Rep 面图构建、基础机加工特征分类/分割、CAD 适配器回归。 |
| 不适用 | 不含 2D 尺寸、公差、GD&T、材料、标题栏；模型简单、全为合成数据，不能代表真实客户零件分布。 |

建议：完整下载并固定 Git commit；保留官方或论文使用的模型级切分。它适合做第一条“STEP → 面/边拓扑 → 机加工特征候选”的训练链路，但不能证明零件可加工、工艺路线正确或报价合理。

### 2.2 MFCAD++（推荐：`approved_training`）

| 项目 | 核验结果 |
|---|---|
| 官方入口 | Queen's University Belfast 数据仓库：[MFCAD++ Dataset](https://pure.qub.ac.uk/en/datasets/mfcad-dataset-dataset-for-paper-hierarchical-cadnet-learning-from/)；DOI `10.17034/d1fec5a0-8c10-4630-b02e-b92dc81df823`。 |
| 许可证 | 官方数据页明确标注 **CC BY**；允许再利用和商业使用，但须正确署名。 |
| 规模 | 59,665 个样本，1.5 GB；官方切分为 train 41,766、validation 8,950、test 8,949（70:15:15）。 |
| 格式与标签 | 每个 CAD 模型为 STEP；每个 B-Rep 面有机加工特征类别；`feature_labels.txt` 给出标签；还包含 HDF5 图结构说明与官方 split 文件。论文描述为 24 类机加工特征加 stock face，共 25 类，每个模型包含 3–10 个特征。 |
| 适用 | 相交特征、平面/非平面特征的面级分割；比 MFCAD 更适合作为机加工特征 Skill 的基线训练集。 |
| 不适用 | 仍是 PythonOCC 自动生成的合成 3D 数据；没有 2D 工程图、图纸文字、材料、质量等级、装夹或真实工时。 |

建议：下载完整官方压缩包，但首轮只从**官方训练集**抽取约 5,000 个按特征类别分层的模型开发解析器；官方 validation/test 永不参与训练。系统稳定后再扩大训练量。

### 2.3 ABC Dataset（条件准入：`approved_training`，仅几何任务）

| 项目 | 核验结果 |
|---|---|
| 官方入口 | [ABC Dataset 官方站](https://deep-geometry.github.io/abc-dataset/) |
| 许可证 | 官方站说明 CAD 模型版权属于创作者，并指向 Onshape Terms 1(g)(ii)。Onshape 当前条款对符合条件的 Public Document 授予第三方全球、免版税、非独占且“无限制”的使用、复制、修改、分发、再许可和销售权（[Onshape Terms, Public Documents](https://www.onshape.com/en/legal/terms-of-use)）。仍应保存获取时的条款快照，并保留作者/来源元数据。 |
| 规模 | 1,000,000 个 CAD 模型；按格式分成每块 10,000 个模型。约 750,000 个模型另有 OBJ、feature 和 statistics。 |
| 格式 | 始终提供 `meta` YAML、STEP、Parasolid、完整 STL；部分模型还有分件 STL、OBJ、surface/curve feature YAML、canonical-view PNG、statistics YAML、FeatureScript。官方提供 URL 清单、每个压缩块的 MD5 和字节数。 |
| 标签 | 参数曲线/曲面、patch segmentation、法线/曲率、几何 feature；不是机加工工序标签。 |
| 适用 | STEP/Parasolid 解析器健壮性、B-Rep 几何预训练、曲面/曲线/法线/分片任务。 |
| 不适用 | 不含 2D 生产图纸、GD&T、材料和制造要求；模型来自公开 Onshape 文档，不等于真实机加工询单分布。 |

建议：只取第一个 10,000 模型的 STEP + meta + feature 分块做解析压力测试，不下载全部一百万。先核对官方 MD5，再计算 SHA-256。

### 2.4 Durham Machining Features Dataset（条件准入：`quarantine` → 审核后训练）

Durham University 官方仓库发布了一个用于 STEP 语言建模的机加工特征数据包：[Approaching STEP file analysis as a language processing task — dataset](https://collections.durham.ac.uk/files/r26q182k16s)。

- 许可证：CC BY 4.0；
- 文件：`machining_features_dataset.zip`，75,209,606 字节；
- 官方原始 checksum：`0da7f562ff0b7c01f3f8316e1d9889c2`；
- 标签：24 类机加工特征，模型包含 2–10 个相交特征；
- 适用：作为 MFCAD++ 以外的 STEP 特征识别交叉验证；
- 限制：公开页面没有列出模型总数和内部文件 schema，必须先在隔离区检查压缩包清单、标签映射和重复率，不能直接合并训练。

## 3. 可准入的 2D 图纸 / 视觉评测数据

### 3.1 NIST MBE PMI Validation and Conformance Test Cases（首选：`approved_eval_only`）

| 项目 | 核验结果 |
|---|---|
| 官方入口 | NIST：[Download Free CAD Models, STEP Files, and Test Results](https://www.nist.gov/ctl/smart-connected-systems-division/smart-connected-manufacturing-systems-group/mbe-pmi-0)；美国政府数据目录也登记为 [NIST CAD Models and STEP Files with PMI](https://catalog.data.gov/dataset/nist-cad-models-and-step-files-with-pmi)。 |
| 许可证 | NIST 明确写明测试件、CAD 模型和 STEP 文件可**不受限制地使用**；希望署名，但不得把 NIST 标识用于宣传。data.gov 同时链接 NIST Open License。 |
| 核心规模 | 6 个 Fully-Toleranced Test Cases（FTC-06…11）、5 个 Simplified Test Cases（由 FTC-06…10 简化）、5 个 Combined Test Cases（CTC-01…05）；另有 Hole Test Case、Modified Test Case 和多个 CAD 厂商/版本导出的变体。 |
| 格式 | 2D test-case definition/PDF 与 PMI 说明、原生 CATIA/NX/Inventor/Creo/SolidWorks 模型、STEP AP203/AP242、部分 JT/3D PDF、验证与一致性报告。 |
| 标签/真值 | 2D 定义中给出尺寸和 PMI；STEP AP242 可包含 semantic PMI 与 graphic PMI；验证报告记录 PMI 表示/呈现和 validation properties。 |
| 适用 | 尺寸、公差、GD&T/FCF、基准、孔、语义 PMI、2D ↔ STEP 对照；非常适合字段级回归测试和证据定位验证。 |
| 不适用 | 样本量太小，且 NIST 明确说明这些 FTC/CTC 是为了覆盖标准能力，不代表最简或最常见的工业 GD&T 最佳实践；不适合作为唯一训练集。 |

这是本项目价值最高的首批数据。建议把 16 个核心定义都加入隔离评测，不用它们微调模型；按 `drawing_id + vendor_export + format` 建测试矩阵，验证同一要求从 PDF OCR、PDF 文本层和 STEP semantic PMI 三条路径得到的标准化结果是否一致。

### 3.2 CAx-IF（作为标准/互操作参照，不是通用训练集）

[CAx Interoperability Forum](https://www.mbx-if.org/home/cax/) 官方说明，其任务是测试 STEP AP242 在机械 CAD 中的精确 B-Rep、tessellated geometry、PMI、kinematics、composites、validation properties 等实现；semantic PMI 面向软件自动消费，而 graphic PMI 主要面向人类显示。CAx-IF 每年进行两轮测试，并发布版本化 test suite（[官方 Test Rounds](https://www.mbx-if.org/home/cax/testrounds/)）。

项目中应把 CAx-IF Recommended Practices 用作 STEP/AP242 解析器的规则来源，把 NIST 公开模型作为实际测试数据。不能把 CAx-IF 网站上的测试轮次或文档数量宣传成“训练样本量”。

### 3.3 MUSE（推荐：`approved_eval_only`）

| 项目 | 核验结果 |
|---|---|
| 官方入口 | 作者发布的 [MUSE Dataset](https://huggingface.co/datasets/dongxiaoyu/MUSE)，对应论文 `arXiv:2605.28579`。 |
| 许可证 | CC BY 4.0；数据卡明确允许商业使用并要求署名。作者声明数据完全原创，CAD 几何为合成/作者筛选，描述与 rubric 为作者编写，不含抓取网页或第三方 CAD。 |
| 规模 | 106 个 case，23.9 MB，官方仅有 test split。 |
| 格式 | 每个 case 包含 4-view dimensioned engineering drawing PNG、3D STEP render PNG、`design_description.md`、`evaluation_rubric.md`；根目录有 `metadata.jsonl`。注意：数据集中提供的是 STEP 的渲染图，不是 STEP 文件本体。 |
| 标签 | 每个 case 有关于装配准备度、连接方式、公差、功能和可制造性的二值 rubric；没有每个尺寸/GD&T 的 bbox 与结构化真值。 |
| 适用 | VLM 的多视图几何理解、设计说明 ↔ 图纸一致性、可制造性推理回归。 |
| 不适用 | 数据卡明确说它不是训练语料；领域偏家具、夹具和家用品，缺少汽车/航空；不能代替金属零件尺寸 OCR 评测。 |

必须保持为测试集，不可用来微调后再报告同一基准成绩。

### 3.4 CADGenBench public inputs（推荐：`approved_eval_only`）

作者组织发布的 [CADGenBench inputs](https://huggingface.co/datasets/HuggingAI4Engineering/cadgenbench-data) 使用 ODC-BY 许可证，总计 199 MB、81 个 fixture：

- 49 个 generation fixture：`description.yaml` + 一张或多张工程图 `input.png`；
- 32 个 editing fixture：描述、起始 STEP、mesh sidecar 和正交/等轴渲染；
- 零件是真实机械接口类零件，包括定位夹具、孔阵列和槽；
- 正确 STEP 和接口子体保存在私有评测端，公开数据没有结构化尺寸真值；
- 官方明确称其为 benchmark input，不是 training corpus。

适合做“看工程图生成/校核几何”的黑盒回放，不适合训练字段抽取器。只使用 49 个 generation 图纸做隔离评测即可。

### 3.5 TriView-CAD（候选：`quarantine`）

Mendeley Data 于 2026-07-13 发布 [TriView-CAD](https://data.mendeley.com/datasets/ynyjsmcjd6/1)，DOI `10.17632/ynyjsmcjd6.1`，许可证为 CC BY 4.0。官方描述确认：

- 数据是机械零件的 front/top/side 正交视图裁剪；
- 正样本来自同一零件，负样本混合不同零件视图；
- 有二分类 consistency label 和按 part ID 固定的 train/validation/test split；
- 图框、残线和背景被去除。

但官方静态落地页没有公开显示样本数、压缩包字节数、原始图纸来源清单或校验和；它又是刚发布的数据集。下载并审计清单之前，不应进入生产训练。即使通过审核，它也只适合跨视图一致性，不适合标题栏、尺寸、公差和材料抽取。

## 4. 有技术价值但当前不应进入商业训练的数据

### 4.1 Fusion 360 Gallery Dataset（`rejected` for commercial training）

[Autodesk 官方仓库](https://github.com/AutodeskAILab/Fusion360GalleryDataset) 提供：

- Reconstruction：8,625 条建模序列，2.0 GB；JSON 构造序列 + SMT/STEP B-Rep + OBJ + PNG，官方 6,900/1,725 train/test；
- Segmentation：35,680 个零件，3.1 GB；每个 B-Rep face 标注为 Extrude/Cut/Fillet/Chamfer/Revolve 等八类；另有 42,912 个 STEP 的扩展包；
- Assembly：8,251 个装配、154,468 个零件；joint 子集含 32,148 个 joint / 23,029 个零件。

但 [Autodesk 数据许可证](https://raw.githubusercontent.com/AutodeskAILab/Fusion360GalleryDataset/master/LICENSE.md) 明确限制为**非商业研究**，禁止完整再分发，并要求衍生数据继续受非商业限制；受雇于营利实体时，雇主也受该许可证约束。因此不能把它用于本工厂商业询单 Agent 的模型训练或生产知识资产。它的缩略图也不是带标题栏/GD&T 的生产图纸。

### 4.2 TechMB（`quarantine`，上游许可证冲突）

[TechMB 官方数据卡](https://huggingface.co/datasets/WSKL/techmb) 报告 180 张技术图纸、947 个英/德文 question-answer pair、476 MB TSV；字段包含任务类型、图纸 ID、Base64 图像、复杂度、问题、答案和人工标签置信度。技术上非常接近 VLM 可制造性问答。

问题是这些图纸由 Fusion 360 Gallery Segmentation Dataset 的零件派生。TechMB 数据卡标记 CC BY 4.0，但仓库同时附带 `LICENSE_Fusion360GalleryDataset.txt`；Autodesk 上游条款只允许非商业研究，并要求衍生集沿用非商业限制。对商业工厂系统，应以更严格的上游条款为准，在获得 Autodesk/数据作者的书面许可前不要下载到训练区。

### 4.3 eDOCr2（代码可参考，真实 PDF 暂不纳入）

[eDOCr2 官方仓库](https://github.com/javvi51/edocr2) 的软件为 [MIT License](https://raw.githubusercontent.com/javvi51/edocr2/main/LICENSE)。论文 [Optimizing Text Recognition in Mechanical Drawings](https://www.mdpi.com/2075-1702/13/3/254) 给出的重要事实是：

- 公开 benchmark 只有 7 张工程图，其中仅 3 张含 FCF；
- GD&T recognizer 使用 25,000 个合成字符样本，dimension recognizer 使用 40,000 个合成样本；
- 滑窗、图框/表格分割、直径符号模板匹配和细笔画修复都显著影响结果；
- 仓库 `tests` 中包含来自其他研究的 PDF（例如 Aufspannung、Elevator Bottom）。

可采用其“先分割/定位，再 OCR/VLM”的方法和合成数据思想，但不能仅凭代码的 MIT 许可证推定每份第三方测试 PDF、工程字体和权重都适合商业再训练。建议自己用许可证已审计的字体和公开 CAD 生成合成图，而不是把该仓库的 PDF 复制进训练集。

### 4.4 论文中存在、但没有可核验公开许可证的数据（`rejected`）

- [2D Cross-View Object Segmentation and Perceptual Grouping](https://openaccess.thecvf.com/content/ICCV2023W/SHARP/html/Besbes_2D_Cross-View_Object_Segmentation_and_Perceptual_Grouping_in_Computer-Aided_Design_ICCVW_2023_paper.html)：论文报告 371 张图纸、825 个 view、7,120 个 object、744 个跨视图 group，并描述 JSON 标注；但 CVF 页面没有数据下载/许可证，论文还说明原图来自技术手册、蓝图和 CAD 模型等多种来源。论文开放阅读不等于图纸获准训练。
- [From Drawings to Decisions](https://arxiv.org/abs/2506.17374)：论文报告 1,367 张、9 类 oriented-bbox 标注，但未提供可核验的官方数据下载和数据许可证。
- [LinYiHsin/recg_drawing](https://github.com/LinYiHsin/recg_drawing)：仓库有代码、图像和 YOLO 文件，但根目录没有明确许可证；不能用于商业训练。
- 随机 Google/Baidu 图片、论坛附件、GrabCAD 用户上传、供应商样本图、课程讲义：即使可公开浏览，也不能推定作者同意批量下载、再分发或 AI 训练；一律不纳入。

## 5. 推荐的最小首批数据

| 数据线 | 首批范围 | 用途 | 是否训练 |
|---|---:|---|---:|
| NIST 2D/PMI | 6 FTC + 5 STC + 5 CTC；每个至少保留 definition PDF 与一个 AP242 | 尺寸/GD&T/基准/孔/PMI 字段级回归、2D↔3D 对照 | 否，隔离评测 |
| MFCAD | 全集 15,488 STEP（固定 commit） | 基础机加工特征与 CAD 解析 | 是 |
| MFCAD++ | 下载官方包；第一轮仅取官方 train 中约 5,000 个分层样本 | 相交/非平面机加工特征 | 是；官方 val/test 隔离 |
| ABC | 1 个 10,000-model STEP + meta + feature 分块 | 解析器压力测试、几何预训练 | 可训练几何任务 |
| MUSE | 106 个 case | 视觉几何/可制造性推理回归 | 否，隔离评测 |
| CADGenBench | 49 个 generation fixture | 工程图理解与几何一致性黑盒评测 | 否，隔离评测 |
| 工厂内部 | 100–300 份脱敏真实询单图纸，优先覆盖常见材料/工艺/客户表达 | 字段抽取、置信度校准、澄清问题与人工转接 | 经老板审核后训练/校准 |

公开数据之外，再建立自己的合成 2D 数据生成器：从 MFCAD++/NIST/经许可的 CAD 生成正交、剖视和局部视图，使用已审计字体程序化添加尺寸、上下偏差、配合、公差框、基准、粗糙度、螺纹、材料、热处理和表面处理，同时直接输出 bbox/polygon 与标准化 JSON 真值。合成数据用于预训练，真实老板标注用于校准和最终验收。

首批内部数据不要按“图纸数量”平均收集，而要按失败风险分层：

- 40% 常规车/铣零件、清晰数字 PDF；
- 20% 扫描件、拍照件、旋转/低分辨率图；
- 15% 多页/多零件/BOM；
- 15% 高精度、GD&T、形位/表面粗糙度密集；
- 10% 前后矛盾、缺字段、图文冲突和异常单位。

## 6. 统一标注格式

每个字段都必须保留“值 + 位置 + 证据 + 审核”，而不是只存一段 LLM 总结。建议最小 JSONL 记录：

```json
{
  "document_id": "sha256:...",
  "sheet": 1,
  "field_type": "dimension|tolerance|gdt|roughness|thread|material|heat_treatment|surface_treatment|title_block|bom",
  "raw_text": "⌀10 H7",
  "normalized": {"nominal_mm": 10.0, "fit": "H7"},
  "bbox": [0.12, 0.34, 0.19, 0.38],
  "feature_ref": "hole:3",
  "source_method": "pdf_text|ocr|vision|step_pmi|human",
  "model_confidence": 0.81,
  "review": {"decision": "accept|edit|reject", "corrected_value": null, "reviewer": "owner"},
  "license_source": "nist-open",
  "split": "train|validation|test"
}
```

标注必须区分：图纸明确值、模型推断值、系统计算值、老板确认值。任何报价/工艺事实只能由“明确值或老板确认值”驱动；视觉模型的推断不能直接成为生产放行依据。

## 7. 下载、校验与隔离策略

### 7.1 数据清单

每个数据集保存一条版本化 manifest：

```yaml
dataset_id: mfcad-plus-plus
source_url: https://pure.qub.ac.uk/...
version_or_commit: "DOI-version / git commit"
retrieved_at: "2026-07-16T00:00:00Z"
license: CC-BY-4.0
license_url: https://pure.qub.ac.uk/...
allowed_use: commercial-training-with-attribution
upstream_checksum: null
sha256: "..."
bytes: 0
status: quarantined|approved_training|approved_eval_only|rejected
attribution: "..."
```

### 7.2 安全下载

1. 只允许 NIST、大学仓库、作者官方 Git/Hugging Face/Mendeley 和数据集官方对象存储域名；禁止搜索结果页直接作为下载源。
2. 所有压缩包先进入 `quarantine` 对象存储；限制压缩层数、文件总数、解压后总大小和路径长度，拒绝绝对路径与 `../` 路径穿越。
3. 不执行数据集附带的脚本、宏、二进制 CAD 转换器或 notebook；先做 MIME magic、杀毒和文件清单检查。
4. ABC 先核对官方 MD5/字节数，再计算 SHA-256；Durham 可核对官方 MD5；没有上游校验和的数据自己计算 SHA-256 并保存来源 URL/DOI/commit。
5. 大数据不提交 Git；Git 只保存 manifest、许可快照、选取索引和少量许可证允许的测试 fixture。原始数据放 MinIO/S3，并用内容哈希寻址。

### 7.3 防止评测污染

- NIST、MUSE、CADGenBench 与工厂最终验收集设为 immutable `eval_only`；
- 所有从同一 STEP/CAD 派生的 PNG/PDF/crop 必须继承同一个 `group_id`；
- 内部图纸按 customer + part_family + drawing_revision 分组切分；同一零件的修订版不得跨 train/test；
- 每次模型/提示词/解析器变更都记录数据版本、模型版本、字段级 precision/recall、严重漏项率、老板修改率和转人工率。

## 8. 面向当前询单 Agent 的实施顺序

1. **先接 NIST 小型评测，不先微调。** 建立 PDF 文本层、OCR、视觉、STEP PMI 四路对照，输出字段、页码/bbox 和不确定性。
2. **用 MFCAD/MFCAD++ 建 STEP 机加工特征基线。** 输出孔、槽、台阶、圆角、倒角等候选，但仍由工艺 Skill/老板判断制造方案。
3. **建立合成 2D 生成器。** 由程序直接产生图和真值，解决公开 2D 字段标注稀缺、中文标题栏缺失的问题。
4. **接入老板逐字段纠错。** 每个候选可接受/修改/拒绝；记录漏检字段和图文冲突，而不是只给整张图“对/错”。
5. **累计 100–300 份真实脱敏样本后再决定微调。** 先比较提示词/裁剪/OCR/规则/视觉模型组合；只有同类错误高频、标签稳定且外部模型无法通过检索/工具修复时，才训练专用小模型。
6. **始终保留硬门禁。** 任何关键尺寸、公差、材料、图纸版本、数量或单位未确认，Agent 只能追问或转人工；图纸识别提升不改变“两次老板审核后才放行”的业务规则。

最终目标不是让模型“看起来能描述图”，而是让每一个会影响工艺、价格、交期和质量的字段都有可定位证据、可重复评测、可人工纠错和可追溯版本。

# 公开二维机加工图纸评测源：补充核验
> 核验日期：2026-07-17。本文是对 [`machining-drawing-training-data.md`](./machining-drawing-training-data.md) 的补充，不重复展开其中已核验的 NIST MBE/PMI、MUSE、CADGenBench、TriView-CAD、MFCAD/MFCAD++ 等条目。只采用数据发布者、政府、大学、官方仓库或官方数据仓库的一手页面。许可证判断用于工程筛选，不构成法律意见。

## 结论

网上能找到若干机械图纸，但截至本次核验，**没有发现一个同时满足以下条件的公开二维数据集**：来源和商业训练授权清楚、以 CNC 单零件为主、含 PDF/扫描件、中英混排，并提供材料、单位、尺寸/公差、GD&T、粗糙度、螺纹、热处理和表面处理的字段级真值与证据框。

因此，公开数据可以用于 API 适配器的早期盲测和回归，却不能代替工厂自己的脱敏验收集。最有价值的公开二维真值仍是现有报告中的 **NIST MBE/PMI 小型测试件**；本次新增来源没有一个应直接晋升为生产级训练语料。

## 新增或重点复核的来源

| 来源 | 第一方入口、许可证与规模 | 格式、内容与真值 | 建议状态 | 训练与泄漏判断 |
|---|---|---|---|---|
| **ViewConsNet supporting dataset** | 发布者在 [Mendeley Data](https://data.mendeley.com/datasets/n5w53gtj2r/1) 发布，V1，2026-04-27，DOI `10.17632/n5w53gtj2r.1`；落地页标为 CC BY 4.0。页面没有给出完整样本数，并明确说因保密和知识产权原因，部分原始图或完整项目材料受限。 | 公开材料包括工程图图片、标注、实验结果、训练/推理代码、权重，以及约 1.13 MB 的 `train_consistency.json`；任务是多视图对象投影一致性和图像级冗余检测。没有材料、标题栏、尺寸、GD&T 等字段级真值说明。 | `quarantine`；文件清单和图像来源审计后，公开匿名子集可做**跨视图专项评测**。 | CC BY 允许对实际公开且由发布者有权授权的内容再利用，但许可证不能自动覆盖页面所称的受限原始材料。仓库同时含训练标注和最佳权重；若用其 train JSON、官方权重或同零件视图调参，再测同源图片会污染结果。必须按原始零件 ID 隔离。 |
| **TriView-CAD**（复核） | [Mendeley Data](https://data.mendeley.com/datasets/ynyjsmcjd6/1)，V1，2026-07-13，DOI `10.17632/ynyjsmcjd6.1`，CC BY 4.0。发布页仍未显示样本总数、字节数、校验和和原始 CAD/图纸来源清单。 | front/top/side 视图裁剪、二分类一致性标签和固定 train/validation/test split；发布者称先按 part ID 切分，再构造负样本。图框、背景和残线已被去除。 | 维持现有报告的 `quarantine`，不因“新发布”而自动准入。 | 许可证表面允许训练，但应先审计完整文件和上游来源。它只测跨视图一致性；已去除标题栏和背景，不能测试 OCR、PDF、材料、公差或图像质量。 |
| **Engineering Drawings AS1100 Compliance** | 作者账号的 [Hugging Face 官方数据页](https://huggingface.co/datasets/jcrzd/engineering-drawings-as1100) 标 CC BY 4.0。数据卡声称 210 图/5 个零件，但当前 Dataset Viewer 实际只有 24 行（19/2/3）和 3 个 part ID；作者、机构、论文、联系信息仍是模板占位符。 | JPG/Parquet，英文；机械零件正交视图。标题栏基准含 title、mild steel、scale 1:1、±0.1 general tolerance、Ra 3.2、drawn-by、date、drawing number；标签是“移除哪些字段”的 VQA 文本，没有 bbox/逐字段 OCR 真值。 | `rejected`，待作者身份、源图权属、规模差异和按零件切分修复后再复核。 | CC BY 元数据本身不足以消除出处疑点。数据卡的规模与托管文件冲突；同一少量零件有大量删字段派生图，若随机跨 split 会造成严重模板/零件泄漏。不能据此汇报真实图纸泛化能力。 |
| **Iowa State 开放教材中的 part drawings** | Iowa State University Pressbooks 的 [Engineering Drawings and MPIs](https://iastate.pressbooks.pub/me270baughman/chapter/engineering-drawings/)；章节按 CC BY-SA 4.0 发布（个别另行标注材料除外）。不是正式数据集，无固定样本数。 | 网页/教材中的多张英文零件和装配图示例，含 title block、材料、尺寸、一般公差、BOM 等；无 JSON、bbox 或完整字段真值，也不是扫描噪声样本。 | `approved_eval_fixture`（少量人工标注的教学回归样例），不作为主 benchmark。 | 许可证允许商业再利用，但需署名；公开分发改编材料时还要遵守 ShareAlike，并逐图确认没有另行版权标记。网页公开且可能进入基础模型预训练，存在基准记忆风险；只适合流程冒烟测试。 |
| **CAD_MV80** | 作者在 [Mendeley Data](https://data.mendeley.com/datasets/94njwwgcrs/1) 发布；80 个 3D CAD，8 类；每个模型 26 个 solid view 和 26 个 line view，共 4,160 张 224×224 图；CC BY-NC 3.0。 | PNG/图像压缩包和 Python 版本；类别包括管接头、轴承座、环法兰、刀杆、泵等。没有标题栏、尺寸、公差、制造说明或 PDF。 | 对本商业询单系统为 `rejected_training`；如确有研究隔离环境，可做非商业视图检索实验。 | **NC 条款不允许商业训练/评测用途。** 同一 CAD 的 52 个视图必须同组切分，否则视图级随机切分会产生极强泄漏。 |
| **10-part single-setup 3-axis milling benchmark** | RPTU 作者团队发布于 [Zenodo](https://zenodo.org/records/17035762)，V1，2025-09-02，DOI `10.5281/zenodo.17035762`，CC BY 4.0；10 个三轴铣削零件，总数据约 110.3 MB。 | 每件有 STEP、NGC G-code 和成品/渲染 PNG；覆盖孔、槽、台阶、口袋和自由曲面，且作者说明已实际加工。**没有二维尺寸图、标题栏或字段标注。** | `approved_training` 仅限 STEP/G-code/加工特征链路；不纳入二维视觉评测。 | 可训练并可商用，需署名。只有 10 个零件，同一零件的 STEP、G-code、图片必须作为一组；不能跨训练/测试。 |
| **MFCAD-VLM** | A*STAR/NTU 作者在 [Zenodo](https://zenodo.org/records/14038050) 登记，约 329.9 MB，页面标 CC BY 4.0，但文件当前为 **Restricted**。 | STEP、专家制造特征 JSON、每个模型 3 个等轴渲染；涵盖机加工等多类制造过程。不是二维生产图纸，没有尺寸/GD&T/标题栏。页面未公开样本总数。 | `quarantine`；取得访问权限并核验文件内许可证、规模和来源前不可使用。 | 即使获准，也只适合制造特征/VLM 评测。公开元数据页不等于文件已获下载和训练授权；三个视图与 STEP 必须按模型分组。 |

## 字段覆盖核对

符号：`✓` 明确覆盖；`△` 仅可能出现在图中或需人工补标；`—` 不覆盖。

| 来源 | 标题栏/材料/单位 | 尺寸/普通公差 | GD&T | 粗糙度 | 螺纹 | 热处理/表面处理 | 中英文字段 | 扫描/矢量 PDF |
|---|---|---|---|---|---|---|---|---|
| NIST MBE/PMI（现有首选） | △ | ✓ | ✓ | △ | △ | — | 英文 | PDF/3D PDF；非真实脏扫描集 |
| ViewConsNet | — | — | — | — | — | — | 未说明 | 图片；未说明扫描/矢量来源 |
| TriView-CAD | — | — | — | — | — | — | — | 裁剪图片，无 PDF |
| AS1100 合成集 | ✓（英文） | △/✓ 一般公差 | — | ✓（标题栏 Ra 3.2） | — | — | 仅英文 | JPG，数字生成/转换风格 |
| Iowa State 教材样例 | ✓（英文） | ✓ | △ | △ | △ | △ | 仅英文 | 网页图/教材导出；不是扫描基准 |

**空白仍然很大：** 本次没有找到许可证和字段真值都清楚的中文机械图纸集，也没有覆盖低清扫描、手机拍照、手写修改、热处理/表面处理和螺纹密集标注的公开基准。

## 对 Qwen/Kimi 盲测的可执行用法

1. 先用 **NIST 16 个核心定义**测试尺寸、公差、GD&T 和证据定位；保持 immutable `eval_only`。
2. ViewConsNet/TriView-CAD 只在文件审计后测试跨视图一致性，不混进字段准确率总分。
3. 从 Iowa State 章节挑少量许可清楚的零件图，人工做 JSON+bbox，作为 PDF/图片管线冒烟测试；记录其“公开网页，可能被基础模型见过”的污染标记。
4. AS1100 当前 24 图只可用于检查适配器是否能输出“缺失字段”状态，不能用于模型选型排名。
5. 两家 API 使用完全相同的页面渲染、裁剪、提示词和 JSON Schema；按**原始零件**分组，绝不按 crop/视图随机切分。
6. 公开集得分只能作为开发信号。主模型最终验收仍需至少 30–50 份工厂自有、脱敏、老板标注且从未用于提示词调试的 CNC 图纸；系统稳定后再扩到 100–300 份持续校准。

## 许可证与下载门禁

- 只记录数据发布者的落地页、DOI/版本、许可证快照、文件清单、上游来源和 SHA-256；本次核验未下载任何大文件。
- “仓库/页面标 CC BY”不自动授权其中明确标为第三方、受限或出处不明的图纸。
- `eval_only` 数据不得进入提示词示例、微调、RAG 或错误分析训练回流；错误分析应在冻结一次正式结果后进行并创建新的测试版本。
- 对所有由同一 CAD/零件派生的页面、视图、裁剪、不同 DPI 和修订版使用同一 `group_id`，防止数据泄漏。

# GitHub 开源项目调研：机加工询单客服 Agent

> 调研日期：2026-07-13。范围：单一机加工工厂、API-first、未来接入微信公众号/微信客服/企业微信，不建设业务网页端；常规三轴铣削和数控车削可尝试自动报价，高精度、紧交期、信息不足等转人工；正式报价前和客户接受后投产前均由老板审核。

## 结论

本轮没有发现一个同时满足“图纸解析、机加工 DFM、工时与价格计算、客服询单、三路分流、两道人工审核、微信渠道接入”，且许可证清晰、持续维护、可直接用于生产的开源一体化项目。GitHub 上最接近的 CNC 报价仓库多为演示或早期原型，不能作为系统底座。

建议采用“领域核心自研，成熟组件复用”的组合：

- 自研 API、询单状态机、报价规则、置信度分流、两道审核、审计日志和幂等控制。这些逻辑直接对应本厂管理规则，不能交给通用 Agent 平台代管。
- 复用 CadQuery/OCCT 处理 STEP 等中性三维格式，ezdxf 处理 DXF，PaddleOCR 处理 PDF/图片文字；解析均放在隔离的异步 worker 中。
- [Pydantic AI](https://github.com/pydantic/pydantic-ai) 可用于对话和结构化字段抽取；只有当多轮补资料、工具调用和暂停/恢复明显复杂后，再评估 LangGraph。数据库中的询单、报价与审批记录始终是事实来源。
- 微信、企业微信等只做薄适配器，转换成统一消息协议。渠道未确定前，先实现通用 webhook 和模拟适配器。
- ERP 暂不作为 MVP 前置条件；以后若工厂采用 ERPNext，再通过 REST API 同步客户、报价单、订单和工单。

“支持任何格式的图纸”应定义为“任何文件都可上传、保存和进入工单”，不能定义为“任何格式都能自动识别并报价”。STEP/IGES/DXF 也只有在材料、数量、公差、表面处理等信息齐全且解析置信度达标时才能进入自动报价；DWG、网格文件、扫描 PDF、损坏文件和未知格式默认转人工。

## 推荐组合

| 层级 | 推荐 | 用法与边界 |
|---|---|---|
| API 与领域核心 | 自研 Python API + 关系数据库 | 询单、附件、报价版本、风险标签、审核、审计、渠道映射均建成明确的数据模型；不依赖某个聊天框或 Agent 平台 |
| 三维 CAD | [CadQuery](https://github.com/CadQuery/cadquery) + [OCCT](https://github.com/Open-Cascade-SAS/OCCT) | 提取包围盒、体积、表面积等基础几何信息；不把几何解析等同于可制造性和工时计算 |
| 二维图纸 | [ezdxf](https://github.com/mozman/ezdxf) | 读取 DXF 实体、图层和文字；其[官方文档](https://ezdxf.readthedocs.io/en/stable/introduction.html)明确说明不能把 DWG 转为 DXF，也不是完整 CAD 内核 |
| PDF/图片 | [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | 提取材料、数量、公差和备注的候选值；OCR 结果必须保留来源坐标和置信度，关键尺寸不得仅凭 OCR 自动放行 |
| 对话与抽取 | [Pydantic AI](https://github.com/pydantic/pydantic-ai) | MIT、Python、模型无关；只输出经过类型校验的候选字段，不拥有报价或审批决定权 |
| 对话编排 | [LangGraph](https://github.com/langchain-ai/langgraph)（后续可选） | 仅在对话流程变复杂后用于补问和人工中断；正式状态、审批和报价计算仍由领域服务控制 |
| 微信渠道 | Python 优先评估 [wechatpy](https://github.com/wechatpy/wechatpy)；Java 侧车可评估 [WxJava](https://github.com/binarywang/WxJava) | 两者都是 SDK，不是完整客服系统；封装后可替换，避免渠道对象渗入报价领域 |
| ERP | [ERPNext](https://github.com/frappe/erpnext)（后续集成） | 借鉴或同步 Quotation、Sales Order、BOM、Work Order、Job Card；不承担 CAD 分析和报价决策 |

## 候选核验与取舍

### CAD、DFM 与图纸处理

**CadQuery** 是 Python 参数化 CAD 库，基于 OCCT，适合无 GUI 的服务端任务，并支持 STEP 等导入导出；许可证为 [Apache-2.0](https://github.com/CadQuery/cadquery/blob/master/LICENSE)。它最适合作为 MVP 几何分析入口，但没有现成的 CNC 特征识别、装夹规划、刀路、机时或价格模型。

**Open CASCADE Technology（OCCT）** 是成熟的 C++ CAD 内核，官方列出的数据交换能力包括 STEP、IGES、STL、glTF 等，见[数据交换说明](https://dev.opencascade.org/about/data_exchange)。许可证为 LGPL-2.1 加附加例外，闭源部署前仍应阅读其[官方许可证说明](https://github.com/Open-Cascade-SAS/OCCT/wiki)。它能力强但接口底层、部署较重，没有 REST API，也不提供工厂报价规则。官方 STEP 说明还显示 PMI/GD&T 支持存在限制，因此高精度图纸必须人工核验。

**Analysis Situs** 是本轮最接近 DFM/特征识别的项目。其开源核心采用 [BSD-3-Clause](https://analysissitus.org/license.html)，能做 STEP/IGES/BREP、几何修复和部分基础特征；但官网的[开源与扩展能力表](https://analysissitus.org/)明确把 CNC 铣削特征识别、车削特征识别、螺纹、厚度、可达性等关键能力列为商业扩展。结论是：可以做技术验证，不能把其开源版当作免费的一体化报价引擎。

**FreeCAD** 采用 LGPL-2.1，具备 Python 能力和 Path/CAM 工作台，官方有[刀路工作台说明](https://blog.freecad.org/2023/11/24/tutorial-getting-started-with-the-path-workbench-part-one/)。但其整体偏桌面应用且依赖较重；CAM 仍需刀具、材料、机床、装夹和策略选择，不适合作为内部试运行的自动报价核心。

**LibreDWG** 是 [GPL-3.0](https://github.com/LibreDWG/libredwg/blob/master/COPYING) 的 C 库。其[仓库说明](https://github.com/LibreDWG/libredwg)披露部分新版本对象和写入能力仍有限。若必须处理 DWG，应作为独立转换服务并经过许可证评审；转换失败或信息缺失直接转人工。

### Agent、工作流与 RAG

**Pydantic AI** 采用 [MIT](https://github.com/pydantic/pydantic-ai/blob/main/LICENSE)，强调类型化输出、依赖注入和模型无关，适合把客户自然语言转换成受校验的询单候选字段。它不应直接写入正式价格、审批状态或生产放行状态；这些动作必须通过领域 API 和权限检查。

**LangGraph** 采用 [MIT](https://github.com/langchain-ai/langgraph/blob/main/LICENSE)，官方支持持久化执行和 [interrupt 人工中断](https://docs.langchain.com/oss/python/langgraph/interrupts)，与“补充信息后暂停、等待老板审核”相符。风险是把业务流程全写成图后，审批追踪、数据库事务和迁移会变复杂。因此建议只负责对话编排，审批状态机另行实现。

**Temporal** 采用 [MIT](https://github.com/temporalio/temporal/blob/main/LICENSE)，适合长时间等待、重试和可靠异步任务，但需要额外服务和 worker 运维。单厂内部试运行先用数据库状态机与任务队列；当 CAD/OCR 任务量、超时重试和审批 SLA 明显增加后再引入。

**Dify** 能通过 REST API 发布工作流，也有人工输入节点，但其[许可证](https://github.com/langgenius/dify/blob/main/LICENSE)在 Apache-2.0 之上增加了多租户和前端标识限制。单厂内部使用未必触发主要限制，但整套平台对 API-only 的垂直报价系统偏重，而且不能代替确定性的计价与审批。

**RAGFlow** 采用 [Apache-2.0](https://github.com/infiniflow/ragflow/blob/main/LICENSE)，适合大规模知识库文档检索；其[官方仓库](https://github.com/infiniflow/ragflow)列出的资源和依赖明显高于轻量 MVP。图纸几何也不是普通 RAG 问题，故暂缓采用。

### 微信与企业微信

**wechatpy** 采用 [MIT](https://github.com/wechatpy/wechatpy/blob/master/LICENSE)，覆盖公众号、企业微信、小程序等 Python API，和推荐后端技术栈一致；但正式版本发布间隔较长，接入前必须以微信当前官方接口做回归测试并封装在适配器内。

**WxJava** 采用 [Apache-2.0](https://github.com/binarywang/WxJava/blob/develop/LICENSE)，模块覆盖公众号和企业微信，维护历史和覆盖面更强，但需要 Java 运行时。只有在 Python SDK 兼容性不足时，才建议做独立 Java 渠道侧车，不应为它改写报价核心。

腾讯企业微信团队的 [wecom-openclaw-plugin](https://github.com/WecomTeam/wecom-openclaw-plugin) 是 MIT 项目，展示了 WebSocket/HTTP、加密 XML、媒体与主动消息的官方实现方式；但它绑定 OpenClaw，且项目较新，适合作为协议参考，不作为领域后端基础。

## 接近“一体化报价”的 GitHub 项目

| 项目 | 核验结果 | 结论 |
|---|---|---|
| [Timo2026/cnc-quote-rag-system](https://github.com/Timo2026/cnc-quote-rag-system) | MIT；仓库仅有一次提交，无正式版本；requirements 未声明源码可选导入的 CadQuery/PDFMiner，也没有 Web API 框架，README 的性能与准确率声明没有可复核基准 | 只可参考检索和估价思路，不可作为生产底座 |
| [AxisEdgeUK/Shop-Quote](https://github.com/AxisEdgeUK/Shop-Quote) | 有 TypeScript 报价界面代码，但未发现许可证与正式发布 | “源码可见”不等于获准复用，暂不使用 |
| [huizai0722/cnc-quote-backend](https://github.com/huizai0722/cnc-quote-backend) | 极少提交，无 README、许可证和发行版 | 无法评估业务完整性与合法复用边界，淘汰 |

因此，本项目不应从上述仓库 fork。可复用的是通用 CAD/OCR/消息 SDK，必须自研的是工厂价格参数、制造能力矩阵、置信度门槛、三路分流、报价版本、两次老板审核和完整审计链。

## API-first 落地边界

核心接口建议围绕 `RFQ`、`Attachment`、`AnalysisResult`、`QuoteDraft`、`Approval`、`CustomerAcceptance`、`ProductionRelease` 建模。渠道适配器只负责验签/解密、消息去重、附件下载和发送回复；所有入口转换为统一的 `InboundMessage` 与 `AttachmentRef`。大图纸超过渠道限制时，提供有时效的签名上传端点并返回附件令牌，这仍是 API 能力，不需要建设完整业务网页端。

推荐状态主线为：收单 → 补资料 → 文件分析 → 自动报价候选/预算价/人工 → 老板审核正式报价 → 发客户 → 客户接受 → 老板第二次审核 → 允许生产。任一解析不确定、精度/交期高风险、非三轴铣削或非普通数控车削、价格参数缺失，都只能转人工。现阶段尚无工厂真实费率与历史订单，自动报价只能作为内部测试结果，不得对外承诺。

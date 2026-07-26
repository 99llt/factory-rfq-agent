# 知识入库 Agent 生产规格

## 目标与边界

`KnowledgeIngestionAgent` 负责把散落在文档、对话和报价实践中的工厂知识，筛选、起草成高质量入库候选。它只做四件事：路由、查重、过滤、起草。**它不发布任何内容**——所有候选必须经过现有"处理 → 审核 → 发布"管线，由老板显式裁决后入库。

这条原则与询单侧一致：agent 提案，人裁决。入库候选与图纸复核项同构（候选值 + 证据 + 待裁决），复用同一套 ReviewItem 心智、复核队列和追加式裁决事件，老板面对同一个收件箱。

入库 agent 的存在理由是"库精度比广度值钱"：每进一条垃圾（通用常识、过期价格、营销内容、客户专属信息），询单 agent 的检索质量就掉一分。所以本模块的核心指标是拦截率，不是入库量。

非目标：

- 不做实时数据（当前排产、即时库存）——这类数据应走接口查询，不走知识库
- 不采集公开网络的通用加工知识——大模型本身就会，入库只会稀释工厂事实
- 不做自动发布——任何路径都不能绕过人工裁决
- 客户图纸、合同、单次询单专属信息永远不入库（沿用现有确认约束）

```mermaid
flowchart LR
    DOC["文档上传<br/>设备表 / 价格表 / 规范"] --> A["KnowledgeIngestionAgent<br/>解析 · 路由 · 查重 · 过滤 · 起草"]
    GAP["询单 Agent 报告<br/>工厂资料缺口"] --> A
    ASK["老板微信回复<br/>价格 / 参数 / 规则"] --> A
    A --> C["IngestionCandidate<br/>ReviewItem 同构 · 带证据"]
    C --> Q{"质量与查重门"}
    Q -- "垃圾 / 重复" --> LOG["只记日志，不进队列"]
    Q -- "通过" --> R["入库复核队列"]
    R --> D["老板一键裁决<br/>publish / edit / reject / defer"]
    D --> E["追加式<br/>IngestionDecisionRecorded"]
    E --> P["现有发布管线<br/>ReviewWorkspace → publish"]
    P --> DB[("RAG 段落 + SQL 台账")]
    DB -. "引用率 / 缺口复发" .-> A
```

## 候选类型

| review_type | 含义 | 示例 |
| --- | --- | --- |
| `new_knowledge` | 库里没有的新知识 | 新购机床的行程参数 |
| `update_existing` | 对已有条目的更新 | 6061 价格从 42 涨到 46 |
| `conflict_existing` | 与已发布内容矛盾 | 新表写 X 行程 700，库里是 800 |
| `expired_refresh` | 过期条目刷新 | 三个月前的材料价待确认 |
| `gap_fill` | 填补询单暴露的缺口 | 客户问 7075，库里没有 |

## 数据模型

```python
IngestionCandidate:
    candidate_id: str          # 稳定 ID：hash(来源指纹 + 规范化 payload)
    review_type: ReviewType
    target: RagChunkTarget | SqlLedgerTarget   # 路由结果，二选一
    payload_draft: dict        # 起草内容（RAG 段落文本或台账 JSON）
    evidence: list[Evidence]   # 页码/单元格/原文摘录/老板回复引用
    source_ref: str            # 文档版本、询盘 ID 或对话引用
    quote_impact: bool         # 是否影响报价（影响才推老板）
    quality_flags: list[str]   # 见下
    review_after: date | None  # 有效期，到点生成 expired_refresh
    recommended_action: str    # agent 建议，老板可一键接受
    status: str                # pending / published / rejected / deferred
```

`quality_flags` 取值：`generic_knowledge`（通用常识）、`outdated`（内容过期）、`marketing`（营销话术）、`customer_specific`（疑似客户专属）、`duplicate_of:<entry_id>`（与库内重复）、`low_evidence`（证据不足）。带前四类标记的候选**不进复核队列，只记日志**——这是拦截，不是删除，日志可审计。

稳定 ID 规则与图纸复核项一致：来源和内容不变则 `candidate_id` 复现（重复提交不产生重复队列项），内容变化则生成新候选（正确地要求重新裁决）。

## 路由与查重

- **SQL 台账**：可精确查询的结构化事实——设备、材料、价格、工艺能力、质量边界。对应 `StructuredRecordType` 五类，payload 起草为台账 JSON
- **RAG 段落**：需要语义理解的叙述性内容——政策、规范、经验、包装物流规则
- 路由规则优先（表格/键值 → 台账，段落文本 → RAG），规则判不了的交给模型分类，置信度低时降级为 RAG（台账错路由的代价更高）
- 台账查重：按业务键与已发布台账及 `structured_fact_candidates` 对比，同键不同值 → `update_existing` 或 `conflict_existing`
- RAG 查重：与现有 chunk 向量相似度超过阈值 → `duplicate_of`，只在内容实质变化时升级为 `update_existing`

## 缺口闭环

询单 agent 报告的"工厂资料缺口"是本模块最有价值的输入：

1. 询单侧产生缺口事件（如"缺 7075 价格"）
2. 入库 agent 生成 `gap_fill` 候选，附上缺口来源询盘作为证据
3. 有可用来源（老板过往回复、供应商价格表）就直接起草 payload；没有就先生成"待补充"候选
4. 老板裁决后入库；同一缺口再次出现时 agent 应能引用新条目

企业微信渠道就绪后，第 3 步升级为主动追问："7075 最近采购价多少？"老板回一句即起草，全程一次点击。

## 裁决接口

复用图纸复核的裁决风格，稳定 ID + 幂等 + 版本检查：

```
POST /api/v1/knowledge-ingestion/{candidate_id}/decisions
{
  "decision_id": "幂等ID",
  "expected_version": 1,
  "action": "publish | publish_with_edit | reject | defer",
  "edited_payload": null,
  "note": ""
}
```

- `publish`：候选转入现有发布管线（预填的 `KnowledgeReview` 草稿 + 推荐决定），由 `KnowledgeDocumentModule.publish` 完成入库
- `publish_with_edit`：老板改过的 payload 以 `edited_payload` 为准，原始起草保留在事件中
- `reject` / `defer`：只记事件；`defer` 的候选在 `review_after` 或新证据到达时重新入队
- 每次裁决追加不可变事件 `IngestionDecisionRecorded`；原始候选永不被覆盖，可回放"agent 当时起草了什么、老板看到了什么、最终选了什么"

## 前端

知识后台新增"入库候选"视图，复用图纸复核卡组件：候选值与证据一一对应、`quality_flags` 以徽章显示、`gap_fill` 卡标注来源询盘、默认突出 agent 推荐操作。正常状态老板应只看到个位数卡片；`quote_impact=false` 且质量门全过的候选可以批量一键入库。

## 阶段划分

1. **阶段 1**：候选模型 + 路由 + 查重冲突 + 质量过滤 + 复核队列（仅文档来源）+ 追加式裁决事件
2. **阶段 2**：有效期标注 + `expired_refresh` 到点生成
3. **阶段 3**：缺口闭环（缺口事件 → `gap_fill` 候选）
4. **阶段 4**：企业微信追问与裁决（依赖微信渠道，渠道未就绪前降级为后台队列）

## 验收指标

- 零自动发布：任何路径下未经裁决的内容不入库（回归测试）
- 拦截有效：`generic_knowledge / outdated / customer_specific` 抽样人工复核，误拦率 < 5%
- 查重准确：同键冲突与重复 RAG 的检出率，用构造的真值表测试
- 稳定重放：同一来源重复提交不产生重复候选；同一裁决幂等
- 缺口闭环时效：`gap_fill` 从缺口出现到入库的中位时长（阶段 3 起统计）
- 入库质量：入库条目被询单 agent 的引用率逐月上升；引用后未被老板改判
- 老板负担：正常周入队卡片中位数为个位数；`quote_impact=false` 不主动打扰

## 与现有模块的关系

- 不改动 `KnowledgeDocumentModule` 的提交、审核、发布契约；入库 agent 的产物以"预填草稿 + 推荐决定"的形式进入现有管线
- 复用 `SourceLocator`、证据结构和 `structured_fact_candidates` 存储
- 复核队列与裁决事件的结构对齐图纸 ReviewItem（见 drawing-vision-agent.md 与复核方案），两套队列在前端可以同视图聚合

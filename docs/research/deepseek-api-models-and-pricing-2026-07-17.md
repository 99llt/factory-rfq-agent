# DeepSeek API 模型与询盘 Agent 成本基线

> 核对日期：2026-07-17（Asia/Shanghai）  
> 资料范围：仅使用 DeepSeek 官方 API 文档、官方更新日志和官方发布说明。价格可能调整，实施和预算复核时应重新打开官方价格页。

## 结论

1. **“DeepSeek V4 Pro”是官方型号。** 当前准确的 API `model` 参数是 `deepseek-v4-pro`；另一个当前型号是 `deepseek-v4-flash`。DeepSeek 官方更新日志记录二者于 2026-04-24 上线，官方首次调用文档也将它们列为可用模型。[官方首次调用文档](https://api-docs.deepseek.com/zh-cn/) · [官方更新日志](https://api-docs.deepseek.com/updates/)
2. 旧名称 `deepseek-chat`、`deepseek-reasoner` 在 2026-07-17 仍处于兼容期，但将于**北京时间 2026-07-24 23:59**弃用；当前它们分别路由到 `deepseek-v4-flash` 的非思考模式和思考模式。新系统不应再以这两个旧名称作为长期配置。[官方模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)
3. 官方人民币价中，V4 Pro 每百万 token 为：缓存命中输入 **0.025 元**、缓存未命中输入 **3 元**、输出 **6 元**；V4 Flash 分别是 **0.02 元、1 元、2 元**。[官方人民币价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)
4. 官方没有为“思考模式”列出额外固定附加费；同一型号的思考和非思考模式共用一组 token 单价。但是思维链 token 会出现在 completion 的 `reasoning_tokens` 明细中，因此思考越长，completion token 总量通常越大，实际费用也越高。这一点是根据官方价格规则和 API usage 结构作出的直接推论。[官方价格规则](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [官方 Chat Completion usage 结构](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)
5. 对当前单工厂、内部试运行的文本询盘 Agent，纯模型费用通常不是主要成本。按本文的普通询盘假设，V4 Pro 约 **0.018 元/次模型调用**，V4 Flash 约 **0.006 元/次模型调用**；真正需要控制的是一次询盘触发多少次 Agent Loop、每次发送多少历史和知识、思考输出有多长。

## 当前官方 API 型号与能力

| API `model` | 官方版本名 | 思考模式 | 上下文 | 最大输出 | Tool Calls | 官方并发限制 |
| --- | --- | --- | ---: | ---: | --- | ---: |
| `deepseek-v4-flash` | DeepSeek-V4-Flash | 支持思考/非思考，默认思考 | 1M | 384K | 支持 | 2500 |
| `deepseek-v4-pro` | DeepSeek-V4-Pro | 支持思考/非思考，默认思考 | 1M | 384K | 支持 | 500 |

来源：[DeepSeek 官方模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。官方发布说明也明确要求 API 将 `model` 更新为 `deepseek-v4-pro` 或 `deepseek-v4-flash`；发布页把这一版本称为 DeepSeek-V4 Preview，但 API 已上线可用。[DeepSeek V4 官方发布说明](https://api-docs.deepseek.com/news/news260424/)

> 注意：搜索引擎仍可能返回旧的 `pricing-details-cny/usd` 或 `reasoning_model` 页面，其中会出现 64K 上下文、R1/V3 旧价格。它们与 2026-04-24 之后的 V4 当前导航页和更新日志不一致；本报告以当前 `/quick_start/pricing/`、V4 发布说明及更新日志为准。

## 官方 token 价格

### 人民币计价

单位：元/百万 token。

| 模型 | 输入：缓存命中 | 输入：缓存未命中 | 输出 |
| --- | ---: | ---: | ---: |
| `deepseek-v4-flash` | ¥0.02 | ¥1.00 | ¥2.00 |
| `deepseek-v4-pro` | ¥0.025 | ¥3.00 | ¥6.00 |

来源：[DeepSeek 官方人民币价格页](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。

### 美元计价

单位：美元/百万 token。

| 模型 | 输入：缓存命中 | 输入：缓存未命中 | 输出 |
| --- | ---: | ---: | ---: |
| `deepseek-v4-flash` | $0.0028 | $0.14 | $0.28 |
| `deepseek-v4-pro` | $0.003625 | $0.435 | $0.87 |

来源：[DeepSeek 官方美元价格页](https://api-docs.deepseek.com/quick_start/pricing/)。人民币和美元表是官方分别发布的价目，不应自行假设二者仅按实时汇率机械换算。

### 费用公式

```text
单次费用 =
  缓存命中输入 tokens / 1,000,000 × 缓存命中单价
+ 缓存未命中输入 tokens / 1,000,000 × 缓存未命中单价
+ completion tokens / 1,000,000 × 输出单价
```

API 响应中应持久化以下 usage 字段，以便按真实调用回放成本：

- `prompt_cache_hit_tokens`
- `prompt_cache_miss_tokens`
- `completion_tokens`
- `completion_tokens_details.reasoning_tokens`
- `total_tokens`

官方 API 结构说明 `prompt_tokens = prompt_cache_hit_tokens + prompt_cache_miss_tokens`，并把 `reasoning_tokens` 放在 completion token 的明细中。[官方 Chat Completion API](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)

## 思考模式如何影响费用

官方当前规则：

- 两个 V4 型号都默认开启思考模式；可通过 `thinking.type` 显式设置 `enabled` 或 `disabled`。
- 普通请求的默认 `reasoning_effort` 是 `high`。
- 部分复杂 Agent 请求可能自动使用 `max`。
- `low`、`medium` 会映射为 `high`，`xhigh` 会映射为 `max`，因此不能依赖 `low` 来获得真正的低思考成本。
- 思考模式输出 `reasoning_content`；发生工具调用时，官方要求后续请求完整回传相关 `reasoning_content`，否则可能返回 400。这也可能增加后续 Agent 步骤的输入 token。

来源：[DeepSeek 官方思考模式文档](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)。

官方价格表没有列出“思考模式单独单价”。结合 API usage 定义，合理的计费理解是：思维链属于 completion token 明细，按该模型的输出单价计费；思考模式的成本差异来自生成 token 更多、工具回路更多，而不是另加一笔固定费用。生产系统仍应以每次 API 响应的 usage 和实际账单为最终依据。

## 缓存规则与成本控制边界

DeepSeek 的上下文硬盘缓存默认对所有用户开启，不需要额外修改代码。只有后续请求完整复用已落盘的前缀单元时，重复部分才计为缓存命中。缓存是“尽力而为”，不保证 100% 命中；缓存构建是秒级，未使用的缓存通常会在数小时至数天后清除。[官方上下文缓存文档](https://api-docs.deepseek.com/zh-cn/guides/kv_cache/)

对询盘 Agent 的工程含义：

- 把稳定的系统提示、Tool Schema 和固定工厂政策放在消息前缀，动态询盘内容放在后面，更容易复用缓存前缀。
- 不要把整库材料、机台、历史询盘和完整审计日志直接塞给模型；先由 Tool 做结构化查询，只返回本次任务需要的少量字段。
- 缓存命中可以显著降低输入费，但不能当成预算上限保证；预算应按缓存未命中价格预留。

## 询盘调用成本示例

以下均是便于预算的假设，不是对当前系统实测；只计算 DeepSeek 文本 API，不包含 OCR/视觉模型、文件存储、数据库、服务器和微信通道成本。

### 示例 A：一次普通文字询盘调用

假设本次调用输入 4,000 token、输出 1,000 token，输入全部缓存未命中：

| 模型 | 单次 | 1,000 次/月 | 10,000 次/月 |
| --- | ---: | ---: | ---: |
| V4 Flash | ¥0.006 | ¥6 | ¥60 |
| V4 Pro | ¥0.018 | ¥18 | ¥180 |

这里的“次”是**模型调用次数**，不是客户询盘数。若一次询盘平均触发 5 次同等规模的 Planner/Skill/Verifier 调用，则模型成本约乘以 5：V4 Flash 约 ¥0.03/询盘，V4 Pro 约 ¥0.09/询盘。

### 示例 B：稳定前缀命中缓存

仍为 4,000 输入 + 1,000 输出，但 3,000 输入 token 命中缓存、1,000 未命中：

| 模型 | 单次成本 |
| --- | ---: |
| V4 Flash | ¥0.00306（约 ¥0.0031） |
| V4 Pro | ¥0.009075（约 ¥0.0091） |

### 示例 C：复杂思考/多工具步骤

按一个汇总后的运行量估算：缓存未命中输入 20,000 token、包含思维链在内的 completion 10,000 token：

| 模型 | 单次成本 |
| --- | ---: |
| V4 Flash | ¥0.04 |
| V4 Pro | ¥0.12 |

这说明单次 API 价格很低，但无上限 Agent Loop、重复回传长上下文、过长思维链会线性放大费用。

## 面向当前询盘 Agent 的建议

1. 简单意图识别、字段抽取、礼貌回复默认使用 `deepseek-v4-flash`，并显式关闭思考模式。
2. 只有客户前后矛盾、加工要求复杂、风险判断或复杂 Tool 编排时，升级到 `deepseek-v4-pro` 的 `high` 思考。
3. `max` 只用于少量明确的高难任务，并由 AgentRun 的 token、步骤和人民币预算硬门禁控制。
4. 每个 AgentRun、Step 和模型调用都记录 usage、模型名、思考模式、缓存命中率和估算人民币费用；不要只看整月平台余额。
5. 成本预算按缓存未命中单价计算，把缓存收益视为节省项。
6. 2026-07-24 前把任何 `deepseek-chat` / `deepseek-reasoner` 配置迁移为明确的 V4 型号和思考开关。

## 一手来源

- [DeepSeek：首次调用 API](https://api-docs.deepseek.com/zh-cn/)
- [DeepSeek：模型与人民币价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)
- [DeepSeek：模型与美元价格](https://api-docs.deepseek.com/quick_start/pricing/)
- [DeepSeek：思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)
- [DeepSeek：上下文硬盘缓存](https://api-docs.deepseek.com/zh-cn/guides/kv_cache/)
- [DeepSeek：Chat Completion API](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)
- [DeepSeek：更新日志](https://api-docs.deepseek.com/updates/)
- [DeepSeek V4 官方发布说明](https://api-docs.deepseek.com/news/news260424/)

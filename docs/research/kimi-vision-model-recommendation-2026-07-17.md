# Kimi 视觉模型接入建议（2026-07-17）

> 范围：仅核对 Moonshot/Kimi 官方 API 文档与官方价格页；目标是当前 `DrawingVisionAgent` 的机械图纸图片理解与 JSON 事实抽取。

## 结论

能力优先时默认选择 **`kimi-k3`**：它是 Kimi 当前能力最强的旗舰模型，原生支持视觉理解，官方明确称其适合 CAD 等视觉推理场景；同时稳定支持 Structured Output，更适合图纸事实抽取的强结构契约。[Kimi K3 模型说明](https://platform.kimi.com/docs/guide/kimi-k3-quickstart) [结构化输出说明](https://platform.kimi.com/docs/guide/response_format)

降本选择是 **`kimi-k2.6`**：同样支持图片输入和 JSON Mode，但官方提示复杂 JSON Schema 偶有不稳定；它适合作为成本可控的首轮 Demo 模型，但不能未经同一套图纸盲测就直接晋级生产。[Kimi K2.6 模型说明](https://platform.kimi.com/docs/guide/kimi-k2-6-quickstart) [结构化输出说明](https://platform.kimi.com/docs/guide/response_format)

本项目当前决策：由于 K3 单价不适合作为首轮人工试用，独立 Demo 先用 `kimi-k2.6` 建立成本可控的真实图纸基线。该选择只代表测试顺序，不代表 K2.6 已通过生产晋级门槛；系统稳定后仍需在同一封装和数据集下与更强模型盲测。

## 接入事实

| 项目 | `kimi-k3`（能力参照） | `kimi-k2.6`（当前 Demo） |
| --- | --- | --- |
| 精确模型 ID | `kimi-k3` | `kimi-k2.6` |
| Base URL | `https://api.moonshot.cn/v1` | 同左 |
| 接口 | OpenAI-compatible `POST /chat/completions` | 同左 |
| 图片输入 | `image_url.url` 中传 `data:image/...;base64,...`；不支持公网图片 URL | 同左 |
| 上下文 | 1,048,576 tokens | 262,144 tokens |
| 输出上限 | 默认 131,072；最大受 1M 总上下文约束 | 默认 32,768；最大受 256K 总上下文约束 |
| JSON | JSON Mode；稳定支持 `json_schema` Structured Output | JSON Mode；复杂 schema 需业务二次校验 |
| 价格/1M tokens | 缓存输入 ¥2、未命中输入 ¥20、输出 ¥100 | 缓存输入 ¥1.10、未命中输入 ¥6.50、输出 ¥27 |

图片按动态 token 计费，分辨率越高 token 越多；官方建议图片不超过 4096×2160，请用 Token 计算接口做真实图纸成本采样。[视觉输入与限制](https://platform.kimi.com/docs/guide/use-kimi-vision-model) [K3 定价](https://platform.kimi.com/docs/pricing/chat-k3) [K2.6 定价](https://platform.kimi.com/docs/pricing/chat-k26)

官方 Chat Completion 契约说明响应中的 `model` 会按请求模型返回；当前适配器对响应模型 ID 做精确相等校验，因此直接使用官方模型 ID，不要填写展示名或自行构造别名。[Chat Completion API](https://platform.kimi.com/docs/api/chat)

## 当前代码的兼容要求

K3 固定为 `temperature=1.0` 并建议不要显式传入；K2.6 思考模式固定为 1.0、非思考模式固定为 0.6，传其他值会报错。当前 `kimi_k2` API profile 已按此约束不发送 `temperature`，并显式设置 `thinking={"type":"disabled"}` 与 `response_format={"type":"json_object"}`。选择 Kimi 时必须同时选择对应 profile，不能只替换模型 ID。[K3 参数限制](https://platform.kimi.com/docs/guide/kimi-k3-quickstart) [K2.6 参数限制](https://platform.kimi.com/docs/guide/kimi-k2-6-quickstart)

建议首轮配置：

```dotenv
FACTORY_DRAWING_VISION_BASE_URL=https://api.moonshot.cn/v1
FACTORY_DRAWING_VISION_MODEL=kimi-k2.6
FACTORY_DRAWING_VISION_API_PROFILE=kimi_k2
FACTORY_DRAWING_VISION_API_KEY=<在本机填写，不要提交>
```

先用 `kimi-k2.6` 跑固定的真实脱敏图纸集，记录字段准确率、漏检、证据框和单任务 token/人民币成本；若准确率达不到门槛，再在同一套封装和数据集下加入 `kimi-k3` 盲测，不能只换模型 ID 而遗漏对应 API profile。

## K2.6 视觉请求的成本与长度控制

### 官方边界

- 图片按动态 token 计费，分辨率越高，通常消耗越多。官方提供 `POST /v1/tokenizers/estimate-token-count`，请求结构与 Chat Completion 基本一致；应把**实际提示词和实际 Base64 图片**一起送入估算，并读取 `data.total_tokens`。[计算 Token API](https://platform.kimi.com/docs/api/estimate)
- 图片支持 PNG、JPEG、WebP、GIF。官方建议图片不超过 4K（4096×2160）；更高分辨率只增加处理时间，并不会继续改善理解效果。[K2.6 视觉最佳实践](https://platform.kimi.com/docs/guide/kimi-k2-6-quickstart)
- Vision API 没有声明图片张数上限，但整个请求 Body 不得超过 100 MB；不支持公网图片 URL，只支持 Base64 或 `ms://<file-id>`。这只是接口上限，不应当作单次图纸请求的成本目标。[视觉输入与限制](https://platform.kimi.com/docs/guide/use-kimi-vision-model)
- K2.6 上下文窗口是 262,144 tokens。`max_completion_tokens` 只限制输出；输入 token 加该值若超过上下文窗口，请求会返回 `invalid_request_error`。K2.6 默认输出上限是 32,768，但图纸抽取无需使用如此大的默认值。[K2.6 模型说明](https://platform.kimi.com/docs/guide/kimi-k2-6-quickstart) [Chat Completion API](https://platform.kimi.com/docs/api/chat)
- `response_format={"type":"json_object"}` 保证返回合法 JSON Object，但提示词仍须明确字段和格式；它不保证字段语义正确。官方另指出 K2.6 对复杂 JSON Schema 偶有不稳定，因此业务层类型校验和 Verifier 不能省略。[JSON Mode](https://platform.kimi.com/docs/guide/use-json-mode-feature-of-kimi-api) [Structured Output](https://platform.kimi.com/docs/guide/response_format)
- `finish_reason="stop"` 表示正常结束；`finish_reason="length"` 表示输出达到 `max_completion_tokens` 后被截断。图纸任务遇到 `length` 时不得把可能恰好可解析的残缺 JSON 当成完整事实。[常见问题](https://platform.kimi.com/docs/guide/faq)
- 非流式响应的 `usage` 提供 `prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`；实际成本与质量测试都应逐次记录这些值。K2.6 开启思考时，`reasoning_content` 也占 token 和上下文；纯事实抽取建议继续关闭思考。[Chat Completion API](https://platform.kimi.com/docs/api/chat) [思考模式](https://platform.kimi.com/docs/guide/use-kimi-k2-thinking-model)
- 自动上下文缓存无需创建缓存 ID 或管理 TTL；稳定、重复的初始 system prompt、知识内容和工具定义更容易命中。图纸页图片每次通常不同，官方并未承诺动态图片部分一定命中，因此硬预算必须按缓存未命中计算，缓存收益只按响应中的 `cached_tokens` 事后确认。[Context Caching](https://platform.kimi.com/docs/guide/use-context-caching-feature-of-kimi-api)

### 本项目建议预算

以下是本项目已经采用的工程预算，不是 Moonshot 的接口限制：

| 项目 | 首轮 Demo 建议 | 理由 |
| --- | ---: | --- |
| 每次图片 | 1 页或 1 个局部裁剪 | 保留页码/坐标归属，隔离单页失败；不要因为 API 不限图片数就批量塞页 |
| 每页图像像素 | 不超过 4096×2160 的等效总像素 | A 系列图纸可保持纵向比例；细小公差用局部裁剪复查，不发送超过官方 4K 建议的像素量 |
| 每调用输入硬上限 | 12,000 tokens | 用官方估算接口按实际请求预检；超出时停止正式识图，避免不可控输入成本 |
| 输出目标 / `max_completion_tokens` | 2,500 / 6,000 | 提示词要求正常输出控制在约 2,500；6,000 是不可突破的硬上限，避免复杂图纸再次被 4,000 截断 |
| 每任务整页/裁剪/完成尝试 | 12 / 4 / 16 | 任何重试都占用 16 次完成尝试池；Kimi 每次尝试前至多增加 1 次 token 估算，因此外部 HTTP 请求最多 32 次 |
| `finish_reason=length` | 失败，不发布事实；最多一次有预算的重试 | 优先缩小候选范围或拆成局部复查；不做无上限续写 |

按 K2.6 缓存未命中输入 ¥6.50/M、输出 ¥27/M 计算，建议用下面的最坏成本公式：

```text
单次成本 = prompt_tokens × 6.50 / 1,000,000
         + completion_tokens × 27 / 1,000,000

命中缓存后的实际成本 = (prompt_tokens - cached_tokens) × 6.50 / 1,000,000
                     + cached_tokens × 1.10 / 1,000,000
                     + completion_tokens × 27 / 1,000,000
```

在“输入 12,000 + 输出硬上限 6,000”下，单次最坏约 ¥0.24；16 次全部打满时，单任务最坏约 **¥3.84**。如果实际输出平均 1,500 tokens，16 次调用约 ¥1.90；常见的 3 个整页加 1 次局部复查约 ¥0.47。上述估算不把缓存收益提前算入预算。[K2.6 定价](https://platform.kimi.com/docs/pricing/chat-k26)

首轮人工验证应对每次调用保存以下最小成本记录：模型 ID、图纸/页/裁剪标识、渲染像素尺寸、估算输入 token、`usage.prompt_tokens`、`usage.cached_tokens`、`usage.completion_tokens`、`finish_reason` 和按上式计算的人民币成本。累计至少 20 幅真实脱敏图纸后，再用 P50/P95 单页 token、单任务调用数和单任务人民币成本调整 12,000/6,000/16 三个预算；在此之前不要根据少量简单图纸放宽上限。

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

## 当前代码的阻塞兼容点

当前 `DrawingVisionAgent` 请求固定发送 `temperature: 0`。这与两个候选都不兼容：K3 固定为 `temperature=1.0` 并建议不要显式传入；K2.6 思考模式固定为 1.0、非思考模式固定为 0.6，传其他值会报错。因此，在人工 Demo 前必须让 Kimi 请求不发送 `temperature`；并建议显式启用 `response_format={"type":"json_object"}`，继续保留现有业务层结构校验。[K3 参数限制](https://platform.kimi.com/docs/guide/kimi-k3-quickstart) [K2.6 参数限制](https://platform.kimi.com/docs/guide/kimi-k2-6-quickstart)

建议首轮配置：

```dotenv
FACTORY_DRAWING_VISION_BASE_URL=https://api.moonshot.cn/v1
FACTORY_DRAWING_VISION_MODEL=kimi-k2.6
FACTORY_DRAWING_VISION_API_PROFILE=kimi_k2
FACTORY_DRAWING_VISION_API_KEY=<在本机填写，不要提交>
```

先用 `kimi-k2.6` 跑固定的真实脱敏图纸集，记录字段准确率、漏检、证据框和单任务 token/人民币成本；若准确率达不到门槛，再在同一套封装和数据集下加入 `kimi-k3` 盲测，不能只换模型 ID 而遗漏对应 API profile。

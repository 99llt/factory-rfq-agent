# 千问视觉模型的图像 Token 计算基线

> 调研日期：2026-07-17  
> 范围：阿里云百炼 Qwen3-VL / Qwen-VL 视觉理解 API；仅使用阿里云官方文档。

## 结论

1. **图像输入 Token 不是按图内“语义信息量”计算**。它主要由预处理后的图像尺寸、像素上限和模型的像素网格决定。因此，两张分辨率相同的图，即使一张空白、一张标注密集，图像输入 Token 估算值也基本相同。这是由官方像素公式直接推导出的结论；图内信息密度更可能影响的是识别难度和输出 Token 数。
2. Qwen3-VL 等当前系列每个视觉 Token 对应 `32×32` 像素；QVQ 及其他 Qwen2.5-VL 模型为 `28×28` 像素。
3. 一次视觉调用的输入包含：**文本 Token + 图像 Token**；输出是模型生成的文本 Token，思考模式的思考过程也计入输出 Token。
4. API 能返回真实用量。DashScope 响应提供 `input_tokens` / `output_tokens` / `image_tokens`，新的响应结构还可用 `input_tokens_details.image_tokens` 分离图像和文本用量。应以 API `usage` 为计费与监控真值，本地公式只用于预算。

官方依据：[视觉理解——计费与图像 Token 公式](https://help.aliyun.com/zh/model-studio/vision)、[DashScope API 的 `usage` 字段](https://help.aliyun.com/zh/model-studio/qwen-api-via-dashscope)。

## 官方公式

```text
图像 Token = h_bar × w_bar / token_pixels + 2
```

- `h_bar` 和 `w_bar` 是图像经过模型预处理和缩放后的高、宽，并按模型网格对齐。
- Qwen3-VL / qwen-vl-max / qwen-vl-plus 等的 `token_pixels = 32 × 32 = 1,024`。
- QVQ 及其他 Qwen2.5-VL 的 `token_pixels = 28 × 28 = 784`。
- `+2` 是每张图的 `<vision_bos>` 和 `<vision_eos>` 两个特殊 Token。

官方还给出了近似缩放算法：先将高宽对齐到 32 像素（或旧模型的 28 像素）的倍数，超过 `max_pixels` 时保持宽高比缩小，然后按上式计算。[官方公式与 `smart_size` 示例](https://help.aliyun.com/zh/model-studio/vision)

## 默认像素与 Token 上限

| 模型类别 | `vl_high_resolution_images=false` 时的默认 `max_pixels` | 默认图像 Token 上限（不含 `+2`） | 开启高分辨率后的图像 Token 上限 |
|---|---:|---:|---:|
| Qwen3-VL 系列 | 2,621,440 | 2,560 | 16,384 |
| 当前 `qwen-vl-max` / `qwen-vl-plus` | 1,310,720 | 1,280 | 16,384 |
| 其他旧版 qwen-vl-max / plus、Qwen2.5-VL、QVQ | 1,003,520 | 1,280（按 28×28） | 16,384 |

当 `vl_high_resolution_images=true` 时，Qwen3-VL 图像像素上限固定为 16,777,216，`max_pixels` 不再生效。默认高分辨率开关为 `false`。[官方高分辨率图像规则](https://help.aliyun.com/zh/model-studio/qwen-api-via-dashscope)

## 180 DPI 机加工图纸估算

以 PDF 按 180 DPI 渲染为整页 PNG 为例，纸张方向不影响总像素：

| 纸张 | 180 DPI 近似尺寸 | Qwen3-VL 默认模式 | Qwen3-VL 高分辨率模式 |
|---|---:|---:|---:|
| A4 | 1,488 × 2,105（约 313 万像素） | 缩放到约 1,344 × 1,920，**约 2,522 图像 Token** | 对齐到约 1,472 × 2,112，**约 3,038 图像 Token** |
| A3 | 2,105 × 2,976（约 626 万像素） | 缩放到约 1,344 × 1,920，**约 2,522 图像 Token** | 对齐到约 2,112 × 2,976，**约 6,140 图像 Token** |

两种纸张在默认模式下都高于 2,621,440 像素上限，且宽高比接近，所以都会被缩放到接近同一上限，估算 Token 也相同。上表使用官方 `smart_size` 近似算法；实际图像尺寸、取整和服务端预处理可能带来少量差异，最终以 `usage.image_tokens` 为准。

对机加工图纸，A3 整页在默认模式下会从 180 DPI 缩小到约 116 DPI 的长边尺度，小字、几何公差框和尺寸箭头可能丢失细节。更经济的方式通常是：先用默认分辨率做整页扫描，再只对低置信区域做原分辨率局部裁剪复查。例如，一张 800×800 的局部裁剪约为 `800×800/1024+2 = 627` 个图像 Token。

## 多图、局部裁剪与输出

- **多图**：每张图独立进行缩放和图像 Token 计算，每张都有额外 `+2`；请求总输入是所有图像 Token 与文本 Token 的合计。官方明确要求多图与文本总 Token 不得超过模型最大输入。[官方多图输入规则](https://help.aliyun.com/zh/model-studio/vision)
- **局部裁剪**：裁剪后的新宽高决定本次图像 Token。只复查少量疑点区域通常比再次上传整页更省；若将整页切成很多块全部调用，总 Token 可能反而增加。
- **输出 Token**：按模型生成的文本计数，不按图像像素计数。详细 JSON、尺寸表、证据坐标会比简短结论使用更多输出 Token；思考模式的 reasoning Token 也属于输出用量。

## API 用量记录建议

官方 DashScope 响应可包含：

```json
{
  "usage": {
    "input_tokens": 1271,
    "output_tokens": 55,
    "image_tokens": 1247
  }
}
```

新的细分格式还可提供：

```json
{
  "usage": {
    "input_tokens_details": {
      "text_tokens": 24,
      "image_tokens": 1247
    },
    "output_tokens_details": {
      "text_tokens": 55,
      "reasoning_tokens": 0
    }
  }
}
```

询盘系统应对每次整页分析和局部复查单独持久化：`model_id`、页码/裁剪区域、`input_tokens`、`image_tokens`、`output_tokens`、`reasoning_tokens`、请求 ID 与价格版本。不应用预估值代替供应商的 `usage` 真值。[官方 DashScope 响应定义](https://help.aliyun.com/zh/model-studio/qwen-api-via-dashscope)

## 与询盘 Agent 的成本边界

“询盘 Agent 调用视觉 Agent”这个程序动作本身不是一个独立的供应商计费项；但只要其中发生了模型 API 请求，就会消耗 Token。一次完整链路的模型用量应按以下方式相加：

```text
询盘主模型的委派/决策 Token
+ 视觉 Agent 每次模型调用的（文本输入 + 图像输入 + 输出/思考）
+ 询盘主模型读取图纸报告并生成回复的 Token
```

若系统用固定规则在上传图纸后直接建立异步视觉任务，则可以不让询盘主模型为“是否调用”再花一次 Token；主 Agent 后续只读取精简的结构化报告，也能避免将整张图纸或大量 OCR 文本重复输入主模型。

## 官方来源

- [阿里云百炼：视觉理解（图像分辨率、多图输入、Token 公式与计费构成）](https://help.aliyun.com/zh/model-studio/vision)
- [阿里云百炼：DashScope API 参考（`min_pixels`、`max_pixels`、高分辨率策略、`usage` 字段）](https://help.aliyun.com/zh/model-studio/qwen-api-via-dashscope)
- [阿里云百炼：Qwen-VL-OCR API 参考（OpenAI 兼容响应的图像/文本 Token 细分）](https://help.aliyun.com/en/model-studio/qwen-vl-ocr-api-reference)
- [阿里云百炼：模型用量统计口径](https://help.aliyun.com/zh/model-studio/model-usage-statistics)

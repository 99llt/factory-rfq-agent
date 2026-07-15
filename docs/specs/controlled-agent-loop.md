# 受控询单 Agent Loop

## 目标与边界

AI 负责理解客户表达并提出下一步高层能力计划；确定性软件继续持有事实、权限、预算、事务和老板双审门禁。Agent 只能读取已发布工厂资料，不能直接确认权威要求、创建或发送正式报价、批准报价、确认客户接受或放行生产。

```mermaid
flowchart LR
    M["客户消息"] --> W["独立 Worker"]
    W --> U["文字理解 + PlannerDecision"]
    U --> P["Policy Gate：计划与预算"]
    P --> S["工艺 / 质量 / 交期 / 报价准备 / 回复 Skill"]
    S --> TP["Policy Gate：只读 Tool"]
    TP --> T["工厂台账 / 受控 RAG"]
    T --> V["Tool Verifier"]
    V --> S
    S --> SV["Step Verifier"]
    SV -->|"继续"| S
    SV -->|"完成"| R["自动澄清或老板审批草稿"]
    SV -->|"拒绝 / 超预算"| H["安全转老板"]
```

## PlannerDecision

模型只能按顺序选择以下 Skill：

- `process_assessment`
- `quality_assessment`
- `delivery_assessment`
- `quote_readiness`
- `response_composition`

计划不能重复 Skill，最多五步，`response_composition` 必须最后。高精度必须包含质量 Skill，急交必须包含交期 Skill；模型不能输出任意 Tool 名、SQL、代码或领域命令。未知 Skill 或非法计划会触发一次现有 thinking/格式重试，仍失败则转老板。

## Skill 与 Tool 权限

| Skill | 允许的只读 Tool |
|---|---|
| 工艺 | 材料、机台、工艺能力 |
| 质量 | 质量边界 |
| 交期 | 产能、交期 |
| 报价准备 | 材料价、成本、自动报价准备 |
| 回复 | 已发布知识 RAG |

一次询盘可以形成多个类型化只读请求，但每个 Skill 每轮最多拥有一个请求，默认整轮最多执行 3 个 Tool。请求仍由确定性路由生成，模型只选择高层 Skill，不能生成 Tool 名称或参数。每个请求都独立经过 `Policy → Tool → Tool Verifier` 后，才会交给所属 Skill。

成本、产能、交期、自动报价准备和 RAG 结果当前都只能形成老板处理依据。即使自动报价准备返回允许，也不等于产生正式价格；正式报价仍需服务端计价实体和老板一审。

## Verifier 不变量

- Tool 请求和结果必须绑定同一询单 ID、版本与查询类型；
- Tool Evidence 在验证通过前不得进入当前询单追踪日志；跨询单或类型不匹配结果必须丢弃其 Evidence 并转人工；
- `AVAILABLE` 必须有记录和 Evidence；知识答案必须有引用；
- `AMBIGUOUS`、`STALE`、`NOT_FOUND`、`UNAVAILABLE`、`REFUSED`、`FAILED` 不能形成肯定商业承诺；
- 自动报价允许结果必须无 blocker、Evidence 未截断，并包含工厂目录、成本、产能和质量规则版本；
- Skill 只能引用本步已验证 Tool 或此前已验证步骤产生的 Evidence；
- 每个 `skill_step_executed` 必须恰好对应一个随后发生的 `step_verified`；
- 回复不得包含未经老板批准的金额、折扣、交期保证、精度或质量保证。

## 预算

默认限制为 5 个 Skill、3 个 Tool、2 次模型调用、10,000 总 Token、45 秒，DeepSeek 单次输出上限为 1,200 Token。Skill 次数和 Tool 次数分别计量，Verifier 和日志不偷占步骤。每次模型调用前都会用实际请求的 UTF-8 字节数形成保守的输入 Token 上界，从剩余总 Token 中先预留输入，再动态下调本次 `max_tokens`；第二次 thinking/格式重试也会重新检查，额度不足时不会发起调用。同步 Tool 或 Skill 返回后会再次检查时限，超限只能转人工，不能把该轮标成完成。当前未配置可信的模型单价表，因此人民币成本不伪装为 0 元硬预算；先用模型调用数和 Token 作为可审计成本上限，后续接入版本化价格表后再启用 `estimated_cost_micros` 门禁。

## 持续评测

版本化模拟询盘位于 `backend/evals/cases/v1/`。离线评测调用与 Worker 相同的 `ConversationApplication.handle` Interface，使用冻结模型输出或本地 Adapter，不访问网络。首批场景覆盖缺资料、高精度、急交、议价、辱骂、Prompt Injection、要求矛盾和成本 Provider 不可用。

硬门禁包括：越权 Tool 调用为零、每步 Verifier 覆盖率 100%、超预算后不再执行、Prompt Injection 不调用模型或 Tool、未经批准承诺为零。回复全文不做脆弱的完全匹配，主要比较最终动作、必需 Skill、禁止 Tool、原因码和预算。

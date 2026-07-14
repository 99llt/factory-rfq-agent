# 询单状态机

状态只能由 `InquiryModule.execute()` 改变。状态是便于读取的投影；报价、审核、客户接受和生产放行的版本事实仍需同时满足。

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> INFORMATION_PENDING: requirements missing
    RECEIVED --> READY_FOR_ASSESSMENT: requirements complete
    INFORMATION_PENDING --> INFORMATION_PENDING: still missing
    INFORMATION_PENDING --> READY_FOR_ASSESSMENT: requirements complete
    READY_FOR_ASSESSMENT --> AUTO_QUOTE_CANDIDATE: low risk
    READY_FOR_ASSESSMENT --> MANUAL_HANDLING: non-low risk
    AUTO_QUOTE_CANDIDATE --> QUOTE_DRAFT: automatic draft
    MANUAL_HANDLING --> QUOTE_DRAFT: manual draft
    QUOTE_DRAFT --> QUOTE_REVIEW_PENDING: submit
    QUOTE_REVIEW_PENDING --> QUOTE_DRAFT: owner rejects
    QUOTE_REVIEW_PENDING --> QUOTE_APPROVED: owner approves review 1
    QUOTE_APPROVED --> QUOTE_SENT: delivery recorded
    QUOTE_SENT --> PRODUCTION_REVIEW_PENDING: customer accepts exact version
    PRODUCTION_REVIEW_PENDING --> PRODUCTION_HOLD: owner rejects review 2
    PRODUCTION_REVIEW_PENDING --> PRODUCTION_RELEASED: owner approves review 2
    PRODUCTION_RELEASED --> PRODUCTION_RELEASE_REVOKED: owner revokes with reason and evidence
```

关键规则：

- 普通客服和 AI 均无权执行两次审核。
- 两次审核除 `OWNER` 角色外，还必须匹配配置的固定老板 ID。
- 报价审核、客户接受和生产放行都绑定报价版本。
- 只有受信任的渠道系统在拿到外部送达凭据后才能把报价标记为已发送；客服或老板不能手工伪造送达。
- 第一次审核不产生生产许可；客户接受也不产生生产许可。
- 已经产生的放行只能由固定老板撤销；原放行事实保留，并追加撤销原因和证据。
- `expected_version` 防止后台两个页面覆盖彼此；`command_id` 用于渠道重试幂等。
- 拒绝的动作也进入审计历史，但不会增加询单业务版本。

`risk-v1` 只用于内存测试和流程演示：高精度、急交期、无法解析的公差/日期或非常规工艺会进入人工处理。生产启动配置使用 `ManualOnlyRiskPolicy`；在获得并批准工厂真实能力数据前，任何询单都不会成为自动报价候选。阈值必须版本化，不能由 AI 或调用方直接传入“低风险”结论。

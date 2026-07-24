# LangGraph 正式询盘主链（内部试运行）

## 目标

LangGraph 直接负责一次客户消息的流程顺序、并行上下文准备、制造分析、询盘回复、检查点和老板审批暂停/恢复。现有业务命令、图纸事实、询盘状态和审计事件仍是唯一权威数据，不迁入 Graph State。

## 当前链路

```text
Worker 领取消息
  → 冻结 InquiryCaseSnapshot
  → LangGraph 并行准备文字/图纸上下文指纹
  → ContextAssembler 生成制造分析私有上下文
  → 持久化 ManufacturingAnalysisSnapshot
  → ContextAssembler 生成询盘私有上下文
  → ConversationAgent 生成结构化结果
  → 追加保存 PreparedAgentCompletion
  → 幂等应用命令提交回复和待办
  → 如需老板审批则 interrupt；否则结束
  → 审批恢复前重新校验消息、图纸、裁决、知识、规则和模型版本
```

客户原文、完整 OCR、完整 PDF、制造报告正文和隐藏推理不会写入 checkpoint。checkpoint 只保存业务 ID、版本、指纹、计数、Token 摘要和已提交结果 ID。

## 运行模式

- `FACTORY_TRIAL_ORCHESTRATOR_MODE=langgraph`：LangGraph 是正式主链，当前内部 Demo 默认使用。
- `FACTORY_TRIAL_ORCHESTRATOR_MODE=shadow`：旧 Worker 正式提交，LangGraph 只比较且无副作用。
- `FACTORY_TRIAL_ORCHESTRATOR_MODE=custom`：一键回退到原编排。

本地可使用 SQLite checkpointer；正式环境继续使用独立 PostgreSQL checkpointer。它只记录运行进度，不替代业务数据库。

## 已验证

- `PreparedAgentCompletion` 已追加成功后，重试或进程重启不会重复调用模型，也不会重复提交回复；Worker 会持续恢复到老板暂停点或终态。
- 模型已经返回、但准备结果尚未首次追加成功的极短窗口，仍依赖模型供应商支持幂等键才能做到调用级 exactly-once；当前系统保证业务命令 exactly-once，不虚构供应商能力。
- 模型结果先保存为脱敏、可执行的准备命令，checkpoint 只保存其 ID；在准备结果或业务提交之后崩溃都可继续原运行。
- 制造分析先持久化，节点恢复可按 ID 读取；分析身份同时绑定业务快照与上下文策略版本。
- 上下文条数上限按事实项计数，共用同一证据引用也不能绕过限额。
- 老板审批暂停不占用 Worker，恢复不重复执行前序节点。
- 暂停期间出现新客户消息或版本变化时，旧运行进入 `stale`，不会继续发送旧结论。
- 每次制造分析和询盘模型调用都有 `ContextManifest`，可查看来源、版本、裁剪量和 Token。

## 当前边界

视觉解析仍是独立异步任务，LangGraph 消费其权威快照；不会把视觉模型本身塞进询盘上下文。报价 Agent、排单 Agent、价格/产能专用上下文和受控 RAG 引用在 G4/G5 接入同一上下文管理模块。

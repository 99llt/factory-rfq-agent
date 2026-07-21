# 渐进采用 LangGraph，并保留权威询单核心

## 状态

已接受，G0 已完成。

## 背景

当前模块化单体已经通过 `TrialWorker`、`WorkItem`、`AgentRun`、类型化 Skill、Policy Gate、Verifier 和追加式事件实现了询单专用编排。未来明确需要视觉、制造、报价、排单和质量等多个 Agent 的并行执行、节点级恢复与老板审批暂停。继续扩展通用调度实现会提高单人维护成本，但整体重写会破坏已经通过评测的业务模块。

## 决策

在 `InquiryOrchestrator` Interface 建立迁移缝，并提供可替换 Adapter：

- `CurrentOrchestratorAdapter`：保持当前 `TrialWorker` 行为；
- `ShadowOrchestrator`：未来用于当前实现发送、LangGraph 无副作用对比；
- `LangGraphOrchestratorAdapter`：通过验收后逐步接管正式编排。

采用 LangGraph 的低层 `StateGraph` 和持久化 checkpointer，不采用允许模型任意选择业务副作用的自由 ReAct 编排。迁移只替换任务内部的通用节点调度、并行、checkpoint 和 interrupt/resume。

PostgreSQL 询单核心仍是权威业务事实来源。Graph State 只保存业务对象 ID、版本、输入指纹和有限运行摘要；图纸、报价、产能、客户要求和老板裁决继续通过现有应用命令与追加式审计写入。

## Interface 约束

- 调用方通过统一 Interface 领取并处理至多一个询单工作项。
- 未配置的 `shadow` 或 `langgraph` 模式必须启动失败，不能静默退回当前实现。
- 每个有副作用的Graph节点必须具有稳定幂等命令，并在执行前验证输入版本。
- LangGraph checkpoint 用于恢复执行位置，不能替代 `AgentRun / Node Observation / Evidence` 业务解释记录。
- 正式切换前必须经历离线回放、故障注入、影子运行和可回退灰度。

## 结果

短期增加一个很小的编排Interface和配置选择；当前业务行为不变。后续迁移可以逐节点进行，视觉、制造分析、本地RAG、Skill、Tool、Policy、Verifier、老板后台和数据库无需重写。

在迁移完成前会同时存在两个编排Adapter，但只有一个拥有正式副作用。通过G6门槛后删除被LangGraph替代的通用调度实现，避免永久维护两套运行时。

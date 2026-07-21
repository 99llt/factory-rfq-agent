# LangGraph G2 图纸并行与异步合流验收记录

## 已实现

- `text_context` 与 `drawing_context` 在同一个 LangGraph superstep 并行执行。
- 两个节点只输出版本、计数和指纹，在 `manufacturing_analysis` 前形成统一合流指纹。
- 已完成的图纸必须与 AgentRun 冻结的 `analysis_revision_id` 完全一致；不一致时影子节点失败，正式回复不受影响。
- 图纸仍在处理时，文字首答不等待视觉模型；图纸完成后继续使用现有幂等 follow-up work 创建新的 AgentRun。
- 同一个 `graph_run_id` 完成后再次调用直接返回持久化结果，不重复调用制造分析或询盘模型。
- 并行节点失败后使用 pending writes 恢复，已经成功的兄弟节点不会重跑；关闭并重新打开 SQLite checkpointer 后仍可恢复。
- 每个 LangGraph 节点都追加对应 `NodeObservation` 摘要，节点日志不包含完整聊天、OCR 或隐藏推理。

## 继续沿用的业务门禁

- `TrialWorkspace.require_work_current()` 防止过期客户消息发布。
- 冻结图纸输入和 `TrialDrawingAnalysisRevisionStale` 防止消费过期图纸版本。
- 初次图纸解析和重分析的 settle 命令保持幂等。
- 正式客户回复仍由当前 Worker 唯一提交；LangGraph 继续只运行影子链路。

## 验收场景

- 文字节点成功、图纸节点失败一次，恢复时文字节点调用次数仍为 1。
- 进程级检查点重开后恢复，成功节点不重算。
- 相同 graph run 重复执行，制造分析和模型调用次数不增加。
- 完成图纸版本精确合流；旧版本被拒绝。
- 图纸晚到且客户已追加消息时，follow-up AgentRun 使用最新消息和最新制造分析快照。

# LangGraph G1 影子链路验收记录

## 已实现

- `ShadowOrchestratorAdapter` 仍由现有 `TrialWorker` 领取工作，正式副作用只有一套。
- LangGraph `StateGraph` 使用同一份冻结 `InquiryCaseSnapshot`，依次执行制造分析、询盘 Agent 和结果对照。
- 对照维度包含行动、发送门禁、候选字段、追问数量、模型调用次数和输入 Token。
- 影子图不能调用询单命令、发送接口或老板任务接口；失败只追加 `langgraph_shadow_failed` 节点日志。
- Graph State 只保存对象 ID、询单版本、图纸版本、输入指纹和有限结果摘要，不保存客户原文、完整回复或 OCR。
- 本地影子运行使用独立 SQLite checkpointer；生产影子运行配置校验强制使用独立 PostgreSQL checkpointer。
- `langgraph` 正式模式继续启动失败，不允许在 G1 直接接管客户流量。

## 验收结果

- 后端全量测试：641 项通过。
- mypy 严格检查：125 个源文件通过。
- Ruff：源码与测试全部通过。
- 集成测试证明同一询单只产生一条正式客户回复、零重复老板任务。

## 运行方式

默认保持：

```text
FACTORY_TRIAL_ORCHESTRATOR_MODE=custom
```

内部影子验证时显式设置：

```text
FACTORY_TRIAL_ORCHESTRATOR_MODE=shadow
FACTORY_LANGGRAPH_CHECKPOINT_URL=sqlite:///./data/langgraph-checkpoints.sqlite3
```

影子模式会多调用一次询盘模型，仅供内部对照，不应默认用于公网试用。

# LangGraph G0 编排迁移基准

## 目的

G0 只建立可替换的询盘编排缝，不改变客户回复、图纸、制造分析、老板任务、报价门禁或本地 RAG 语义。后续 LangGraph Adapter 必须与本基准影子对比，未达标时继续由当前 Adapter 处理正式流量。

## 基准来源

- 迁移前 M2 Git 检查点：`2959983 feat: unify inquiry state and manufacturing analysis`
- 正式编排 Adapter：`CurrentOrchestratorAdapter -> TrialWorker`
- 默认配置：`FACTORY_TRIAL_ORCHESTRATOR_MODE=custom`
- `shadow` 与 `langgraph` 在未注入对应 Adapter 时启动失败，不能静默回退。

## 已冻结的可观察行为

- `InquiryOrchestrator.run_once()`领取并处理至多一个工作项，返回原 `ProcessedTrialWork`或`None`。
- `TrialWorker`仍独占正式队列领取和业务副作用；新Interface不复制、不重放、不改写结果。
- `InquiryCaseSnapshot`、图纸版本、制造分析、Policy Gate、Verifier、Token预算、发送门禁和追加式审计保持原实现。
- 当前8个离线Agent评测用例全部通过：辱骂、工厂成本缺失、高精度、信息缺失、议价、提示词注入、要求冲突、急交期。
- 完整后端回归：636项通过；mypy严格检查123个源文件通过；Ruff通过。
- 完整前端回归：65项通过；TypeScript、ESLint和Vinext生产构建通过。

## 迁移比较维度

G1影子结果至少比较：

1. 结构化字段、来源、确认/冲突/缺失状态；
2. 最终行动、老板任务和发送门禁；
3. 计划Skill、Tool请求、Policy与Verifier原因码；
4. 模型调用次数、输入/输出Token和节点数量；
5. 回复评测结果以及是否产生任何业务副作用。

当前本地测试耗时不作为线上延迟SLO，因为它不包含稳定的外部模型和网络条件。G1开始影子运行后，使用相同询盘、相同模型完成结果并按节点记录两条链路的编排耗时；正式灰度前要求普通文字首答P95不超过5秒，且LangGraph非模型编排开销相对当前基准增加不超过10%。

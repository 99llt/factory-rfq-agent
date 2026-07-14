# Agent 模块依赖规则

本目录只负责非权威的询单辅助。`InquiryModule` 仍是要求、报价、审核和生产放行的唯一权威写入口。

```text
contracts.py  <-  main.py
     ^              ^
     |              |
  skills/        bootstrap.py  ->  tools/
     ^                              |
     +----------- contracts.py <----+
```

- `contracts.py`：冻结 DTO 与 Protocol；只依赖 Python 标准库。
- `main.py`：有界编排；只依赖 `contracts.py`，所有依赖必须从构造函数传入。
- `skills/`：纯业务判断；只依赖 `contracts.py`，禁止 I/O、SDK、数据库和权威命令。
- `tools/`：外部能力 Adapter；可依赖 `contracts.py`、领域/应用读接口或外部 SDK，禁止依赖 skill、main、bootstrap、API 和持久化实现。
- `factory_rfq/bootstrap.py`：唯一允许同时导入具体 skill、tool 和 main 的组合根。

禁止使用全局容器、服务定位器、字符串函数执行或 `dict[str, Any]` 作为跨层主契约。架构测试位于 `backend/tests/test_agent_architecture.py`。

触发类型到 skill 的路由必须在组合根中显式配置，`main` 不扫描或猜测 skill。工具返回的询单 ID 必须与触发器一致；版本变化只返回 `SUPERSEDED`，两类证据都不会进入 skill。

当前第一条垂直切片只读取最小询单上下文，识别缺失要求，并返回追问或人工接管决定。skill 只能返回追问或转人工，不能产生 `SUPERSEDED` 等编排状态。它不会确认要求、生成正式报价、执行审核或生产放行。

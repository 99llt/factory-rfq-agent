# 工厂询单助手 · 客户演示

面向机加工询盘的独立客户演示前端。询单入口只保留客户演示，`/` 与 `/demo` 复用同一页面和运行时配置。

客户演示通过独立 Demo API 创建匿名会话、上传图纸并轮询 `DrawingVisionAgent` 的异步处理状态；分析成功后，浏览器只把公开分析别名交给询盘 Agent，不接触内部任务 ID、报告 ID 或受信管理接口。浏览器不得自行推断或覆盖询单状态。真实知识资料管理是独立子系统，不属于客户 Demo 的询盘入口。

附件已上传后，页面刷新会恢复同一匿名会话中的幂等命令和公开图纸任务；点击“继续处理”会复用原任务，不会重复上传或计费。“重新开始”会清除这份浏览器临时恢复记录。服务端任务及归档仍是权威状态。

图纸在提交 DrawingVisionAgent 分析时即进入 accepted 归档。页面临时副本可随会话清理，但 accepted 归档和验证记录不会因分析失败、尚未发送询盘或用户点击“重新开始”而删除；演示只能使用已脱敏、已获授权并同意该留存规则的文件。

## 本地运行

从仓库根目录复制并配置 `.env.demo`，其中外部视觉 API Key 和模型 ID 是必填项：

```powershell
Copy-Item .env.demo.example .env.demo
powershell -ExecutionPolicy Bypass -File scripts\start-demo.ps1
```

启动脚本只提供独立 Demo，并管理 `trial_worker`、`drawing_worker`、`demo_api`、`frontend` 四个进程。`trial_worker` 是 Demo 的后台持久询盘队列内核，不是可访问的内部测试台。访问 `http://127.0.0.1:3010/demo` 或同页入口 `http://127.0.0.1:3010/`；停止时运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\stop-demo.ps1
```

知识资料与业务附件严格分离：

- 客户图纸属于询单附件，只参与该客户的业务流程；
- SOP、质量规范和标准话术等资料经审核后进入 RAG；
- 材料价、机台、成本、产能和质量阈值进入结构化工厂主数据，不依赖 RAG 作权威判断。

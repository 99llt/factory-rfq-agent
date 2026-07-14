# TGO 架构与生产成熟度审计

> 审计日期：2026-07-13
> 审计范围：TGO 主仓库的架构、发布、自动化测试、CI、可观测性、运维、安全与企业微信链路。
> 结论仅基于公开仓库与项目官方资料，不把第三方 issue 中未经验证的说法当作已确认事实。

## 结论

TGO **有较完整的功能架构，但尚不属于生产级成熟项目**。它更接近一个快速扩展中的早期 Beta：服务边界、数据库迁移、异步任务、渠道适配、RAG 和工作流等骨架已经存在，但测试质量门禁、发布一致性、可观测性、安全治理和核心渠道可靠性还没有闭环。

对本工厂询单 Agent 的判断：

| 使用方式 | 判断 |
| --- | --- |
| 隔离环境中的功能验证 | 可以，但需限制范围并做好替换准备 |
| 作为渠道/会话外壳 | 仅适合短期 PoC，不应形成强耦合 |
| 直接承载客户图纸、正式报价和审核 | 当前不建议 |
| 作为机加工报价与生产放行的核心系统 | 不适合 |

因此，TGO 应从“优先客服底座”降级为“可替换的验证候选”。报价规则、风险分流、老板两次审核、审计记录和生产放行必须留在自研核心中。

## 成熟的部分

1. **功能边界较齐全。** 仓库拆分出 API、AI、RAG、渠道平台、工作流、插件运行时和前端等模块，覆盖客服系统常见能力。[仓库结构](https://github.com/tgoai/tgo#repository-structure)
2. **已有数据库演进机制。** 多个服务包含 Alembic 迁移，启动/升级脚本会按顺序执行迁移。[升级脚本](https://github.com/tgoai/tgo/blob/main/tgo.sh)
3. **消息处理考虑了部分可靠性。** 企业微信入站记录包含状态、重试与数据库锁等机制。[企微监听器](https://github.com/tgoai/tgo/blob/main/repos/tgo-platform/app/domain/services/listeners/wecom_listener.py)、[入站数据模型](https://github.com/tgoai/tgo/blob/main/repos/tgo-platform/app/db/models.py)
4. **有基本部署与备份说明。** Docker Compose、健康检查、备份和升级文档均已提供。[部署编排](https://github.com/tgoai/tgo/blob/main/docker-compose.yml)、[重启与升级文档](https://github.com/tgoai/tgo/blob/main/docs-site/docs/development/restart-upgrade.md)

这些说明项目不是演示级空壳；问题在于这些机制尚不足以证明它能稳定承载正式业务。

## 主要风险证据

### 1. 发布边界不清晰

- 最新整包标签仍是 `v0.5.0`，而 [GitHub Releases](https://github.com/tgoai/tgo/releases) 没有正式 Release。[Tags](https://github.com/tgoai/tgo/tags)
- `v0.5.0` 之后主分支又有大量变更，但没有新的整包稳定版本。[版本比较](https://github.com/tgoai/tgo/compare/v0.5.0...main)
- 默认 Compose 大量引用 `latest`，镜像构建工作流又会跳过耗时较长的 RAG 镜像，因此检出同一代码标签也不能自然保证所有运行镜像来自同一版本。[构建工作流](https://github.com/tgoai/tgo/blob/main/.github/workflows/build-and-push.yml)、[Docker Compose](https://github.com/tgoai/tgo/blob/main/docker-compose.yml)

### 2. 自动化测试和 CI 不构成质量门禁

- 主 CI 负责发现、构建和推送镜像，没有在 PR 上执行 pytest、lint、类型检查、覆盖率或安全扫描。[工作流目录](https://github.com/tgoai/tgo/tree/main/.github/workflows)、[镜像构建工作流](https://github.com/tgoai/tgo/blob/main/.github/workflows/build-and-push.yml)
- 核心 RAG 服务的 tests 目录只有初始化和配置文件，没有实际测试用例。[RAG tests](https://github.com/tgoai/tgo/tree/main/repos/tgo-rag/tests)
- API 和 AI 服务虽有部分测试，但各服务覆盖极不均衡，无法形成跨服务、跨渠道的回归保障。[API tests](https://github.com/tgoai/tgo/tree/main/repos/tgo-api/tests)、[AI tests](https://github.com/tgoai/tgo/tree/main/repos/tgo-ai/tests)

### 3. 可观测性仍含占位实现

- RAG 的 JSON 指标接口返回固定示例数值，而非真实运行指标。[monitoring.py](https://github.com/tgoai/tgo/blob/main/repos/tgo-rag/src/rag_service/routers/monitoring.py)
- RAG 健康检查把 Redis 和向量库状态直接写为健康，并留有 TODO；容器显示 healthy 不等于依赖真实可用。[health.py](https://github.com/tgoai/tgo/blob/main/repos/tgo-rag/src/rag_service/routers/health.py)

### 4. 运维面明显偏重

默认 Compose 约含 18 个服务/容器，涉及 PostgreSQL、Redis、WuKongIM、多个 Python 服务、多个 worker、Flower、Nginx 与前端组件。[Docker Compose](https://github.com/tgoai/tgo/blob/main/docker-compose.yml)

这套拓扑体现了功能覆盖，但对一家工厂的 API-first 内部试运行而言故障面和维护成本较高。公开配置中没有完整的高可用、自动回滚、集中告警和灾难恢复闭环；官方备份恢复仍以手工步骤为主。[重启与升级文档](https://github.com/tgoai/tgo/blob/main/docs-site/docs/development/restart-upgrade.md)

### 5. 安全治理还不适合直接暴露给客户

- 仓库当前未提供成熟的私密漏洞披露流程；一名研究者在 issue 中请求安全联系渠道。该 issue **不能证明漏洞已经确认**，但能说明安全响应机制尚不成熟。[Security 页面](https://github.com/tgoai/tgo/security)、[Issue #43](https://github.com/tgoai/tgo/issues/43)
- 默认编排暴露多个管理/调试端口，WuKongIM Token 鉴权默认关闭，生产环境必须自行收口和加固。[Docker Compose](https://github.com/tgoai/tgo/blob/main/docker-compose.yml)
- 部分渠道工具和回调代码会输出凭证参数或原始消息/请求信息，接入真实客户数据前必须统一清理、脱敏并审计。[飞书工具](https://github.com/tgoai/tgo/blob/main/repos/tgo-platform/app/api/feishu_utils.py)、[企微工具](https://github.com/tgoai/tgo/blob/main/repos/tgo-platform/app/api/wecom_utils.py)、[渠道回调](https://github.com/tgoai/tgo/blob/main/repos/tgo-platform/app/api/v1/callbacks.py)

### 6. 企业微信恰好是当前风险点

公开 issue 中仍有“企业微信机器人接收不到消息”“微信客服无法回复消息”“AI 员工无法自动回复”等未解决问题。这些 issue 只代表公开报告，不等同于所有部署都会复现；但由于本项目未来优先接入微信/企微，它们必须被视为阻断正式采用的验证项。[Issue #31](https://github.com/tgoai/tgo/issues/31)、[Issue #32](https://github.com/tgoai/tgo/issues/32)、[Issue #37](https://github.com/tgoai/tgo/issues/37)

### 7. 维护与许可存在集中风险

- 公开贡献记录高度集中于主要维护者，存在维护单点风险。[贡献者统计](https://github.com/tgoai/tgo/graphs/contributors)
- 许可证是修改版 Apache 2.0。单一工厂自用通常落在允许范围内，但多租户、前端品牌和未来条款变化仍需在正式采用前由法务确认。[中文许可证](https://github.com/tgoai/tgo/blob/main/LICENSE_CN)

## 对本项目的架构决策

采用以下边界：

```text
微信/企微/其他渠道
        ↓
可替换的 ConversationGateway 适配层
        ↓
自研 RFQ 核心
  - 图纸与询单归档
  - 信息完整性检查
  - 风险分流与报价规则
  - 老板第一次审核：正式报价
  - 客户确认
  - 老板第二次审核：生产放行
  - 全流程审计
        ↓
可替换的知识检索/RAG 服务
```

TGO 若参与，只能位于可替换的渠道/会话或 RAG 适配层，不能持有正式报价和生产放行的权威状态。

## 若仍要试用 TGO，最低验收门槛

1. 锁定审计过的 commit 与镜像 digest，禁止 `latest` 和自动升级。
2. 关闭不需要的公网端口，启用消息鉴权，并将内部接口隔离在私网。
3. 清理、脱敏所有凭证、客户消息、联系人资料和图纸相关日志。
4. 为本项目补建 CI、依赖/镜像扫描和真实企微端到端测试。
5. 验证消息重复、乱序、超时、回调重试、人工接管与附件失败场景。
6. 做数据库和附件的定期备份，并实际完成一次恢复演练。
7. PoC 期间不发送正式报价、不写入生产系统、不绕过老板两次审核。

## 最终判断

TGO 的“功能架构”达到中等水平，但“生产工程成熟度”偏低。**可以借鉴，也可以在隔离环境做短期 PoC；当前不应成为工厂询单 Agent 的不可替换底座。**

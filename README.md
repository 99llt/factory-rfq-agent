# 工厂询单 Agent

面向单家机加工工厂的询单、报价与双审核系统。采用模块化单体：询单核心持有权威业务状态，网页后台、渠道、RAG、模型、数据库和文件存储通过 Adapter 接入。

## 当前完成范围

- PostgreSQL/SQLAlchemy 持久化、Alembic 迁移、事务 Unit of Work 和乐观版本控制；
- 持久化命令幂等 inbox、不可覆盖审计历史和事务 outbox；
- JWT Bearer 鉴权、固定老板身份约束和接口级角色权限；
- MinIO/S3 隔离归档、流式 SHA-256、ClamAV 扫描和可配置上传大小上限；上传结果登记为不可修改的服务端回执，询单接口只接受附件 ID，不能由调用方伪造哈希或存储地址；
- 信息完整性、风险分流、报价草案、老板一审、客户接受、老板二审和生产放行；
- 已放行后的带证据撤销，不删除原放行事实；
- 报价送达只能由配置的专用渠道 Adapter subject 携带外部回执确认；人工角色和其他 `SYSTEM` subject 都不能直接标记“已发送”；
- 要求修订、文件处理、人工待办、计价运行、报价发送、客户决定和生产交接等过程实体及追加式历史；
- 版本化材料、机台、成本、产能和质量能力模型；未知或过期数据默认转人工；
- 覆盖完整询单命令链的 FastAPI 接口；内存 Adapter 仅用于快速测试。
- 内部客服工作台第一版：工作台、询单详情、人工任务、双审核、RAG 知识治理、工厂主数据和审计页面；当前使用演示数据，并已预留 FastAPI Adapter。

当前生产配置固定使用 `ManualOnlyRiskPolicy`：在录入并由工厂批准真实能力、成本、产能和质量规则前，系统只做资料收集与人工辅助，不向客户自动给出正式价格或交期。业务资料收集见 [业务资料收集清单](docs/business-data-collection-checklist.md)。

## 目录

```text
backend/
  src/factory_rfq/
    domain/       # 领域模型和有类型命令
    application/  # InquiryModule、持久化命令包装与 outbox 调度
    agent/        # contracts、薄 main、纯 skills 与外部 tools Adapter
    persistence/  # SQLAlchemy Repository、UoW、inbox/outbox、过程历史
    security/     # JWT 身份认证
    files/        # S3/MinIO、哈希、隔离区和 ClamAV
    adapters/     # 内存测试 Adapter
    api/          # FastAPI 薄适配层
  tests/          # 通过 InquiryModule Interface 验证业务行为
docs/
  adr/            # 重要架构决策
  research/       # 行业与开源项目调研
frontend/         # React/TypeScript 内部客服工作台
CONTEXT.md        # 项目统一领域语言
```

## 本地运行

```powershell
python -m pip install -e "backend[dev]"
$env:FACTORY_DATABASE_URL = "postgresql+psycopg://user:password@localhost/factory_rfq"
python -m alembic -c backend/alembic.ini upgrade head
python -m uvicorn factory_rfq.api.app:app --reload
```

测试：

```powershell
$env:PYTHONPATH = "$PWD\backend\src"
python -m unittest discover -s backend\tests -p "test_*.py" -v
```

接口文档启动后位于 `http://127.0.0.1:8000/docs`。

生产环境还必须配置 JWT、对象存储和扫描服务：

```text
FACTORY_ENVIRONMENT=production
FACTORY_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>/<database>
FACTORY_OWNER_ACTOR_ID=<老板在身份系统中的固定 subject>
FACTORY_QUOTE_DELIVERY_ACTOR_ID=<专用报价投递 Adapter 的固定 subject，不能与老板相同>
FACTORY_JWT_KEY=<验签公钥>
FACTORY_JWT_ALGORITHMS=RS256
FACTORY_JWT_ISSUER=<issuer>
FACTORY_JWT_AUDIENCE=factory-rfq
FACTORY_S3_BUCKET=<bucket>
FACTORY_S3_ENDPOINT_URL=<MinIO 或 S3 endpoint，可选>
FACTORY_S3_ACCESS_KEY_ID=<从密钥系统注入>
FACTORY_S3_SECRET_ACCESS_KEY=<从密钥系统注入>
FACTORY_CLAMAV_HOST=<clamd host>
FACTORY_CLAMAV_PORT=3310
FACTORY_MAX_UPLOAD_SIZE_BYTES=104857600
```

开发和测试环境未配置 `FACTORY_QUOTE_DELIVERY_ACTOR_ID` 时使用明确默认值 `quote-delivery-adapter`；生产环境缺少该变量会拒绝启动。不要把真实密钥提交到仓库。当前尚未接入工厂真实主数据、知识库后端、客服后台列表/任务接口和微信 Adapter；这些是下一阶段工作。

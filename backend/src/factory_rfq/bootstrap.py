from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from factory_rfq.agent.contracts import (
    AgentApplication,
    AgentLoopBudget,
    AgentTriggerKind,
    ConversationApplication,
)
from factory_rfq.agent.main import ConversationAgent, InquiryAgent
from factory_rfq.agent.orchestration.loop import BoundedAgentLoop
from factory_rfq.agent.orchestration.planning import DefaultAgentExecutionPlanCompiler
from factory_rfq.agent.orchestration.policy import DefaultAgentPolicyGate
from factory_rfq.agent.orchestration.verifier import DefaultAgentStepVerifier
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.agent.skills.delivery_assessment import DeliveryAssessmentSkill
from factory_rfq.agent.skills.factory_inquiry_routing import FactoryInquiryRoutingSkill
from factory_rfq.agent.skills.process_assessment import ProcessAssessmentSkill
from factory_rfq.agent.skills.quality_assessment import QualityAssessmentSkill
from factory_rfq.agent.skills.quote_readiness import QuoteReadinessSkill
from factory_rfq.agent.skills.requirement_intake import RequirementIntakeSkill
from factory_rfq.agent.skills.response_composition import ResponseCompositionSkill
from factory_rfq.agent.tools.deepseek import (
    DeepSeekConfig,
    DeepSeekConversationModel,
    LocalRuleConversationModel,
)
from factory_rfq.agent.tools.factory_inquiry import LiveFactoryInquiryTool
from factory_rfq.agent.tools.inquiry_context import InquiryViewContextTool
from factory_rfq.application.durable_inquiry_module import DurableInquiryModule
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.drawing import (
    DrawingUnderstandingApplication,
    UniversalDrawingParser,
    WindowsMediaOcrAdapter,
)
from factory_rfq.files import (
    AttachmentRegistry,
    ClamAVScanner,
    FileArchive,
    LocalObjectStore,
    ObjectStore,
    S3ObjectStore,
    Scanner,
    WindowsDefenderScanner,
)
from factory_rfq.knowledge import (
    DeepSeekKnowledgeAnalyzer,
    DeepSeekKnowledgeAnswerer,
    KnowledgeDocumentModule,
    KnowledgeFileProcessor,
    KnowledgeProcessingWorker,
    KnowledgeSearchModule,
    LocalBgeSmallZhEmbedder,
    ReferenceDataModule,
    UniversalDocumentParser,
)
from factory_rfq.persistence import (
    SqlAlchemyAttachmentRegistry,
    SqlAlchemyKnowledgeRepository,
    SqlAlchemyPersistence,
)
from factory_rfq.security import (
    ActorAuthenticator,
    AuthenticationError,
    JwtActorAuthenticator,
    OwnerSessionManager,
)
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
    TrialOwnerOperations,
    TrialWorker,
    TrialWorkerVersions,
)
from factory_rfq.trial.jsonl import JsonlTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace


class ConfigurationError(ValueError):
    pass


_SCHEMA_HEAD = "0005_knowledge_document_system"
_NON_PRODUCTION_QUOTE_DELIVERY_ACTOR_ID = "quote-delivery-adapter"
_APPEND_ONLY_GUARDS = frozenset(
    {
        ("audit_events", "audit_events_no_update"),
        ("audit_events", "audit_events_no_delete"),
        ("process_events", "process_events_no_update"),
        ("process_events", "process_events_no_delete"),
        ("archived_attachments", "archived_attachments_no_update"),
        ("archived_attachments", "archived_attachments_no_delete"),
    }
)


class RejectingAuthenticator:
    def authenticate(self, bearer_token: str) -> Actor:
        raise AuthenticationError("No identity provider is configured.")


@dataclass(frozen=True, slots=True)
class AppSettings:
    environment: str = "development"
    database_url: str = "sqlite+pysqlite:///./factory-rfq.db"
    owner_actor_id: str = "owner-001"
    owner_password: str = ""
    owner_session_key: str = ""
    quote_delivery_actor_id: str = ""
    jwt_key: str = ""
    jwt_algorithms: tuple[str, ...] = ("RS256",)
    jwt_issuer: str = ""
    jwt_audience: str = ""
    s3_bucket: str = ""
    s3_prefix: str = "factory-rfq"
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_use_ssl: bool = True
    local_archive_path: str = "./data/trial-attachments"
    clamav_host: str = "127.0.0.1"
    clamav_port: int = 3310
    max_upload_size_bytes: int = 100 * 1024 * 1024
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-pro"
    embedding_device: str | None = None
    trial_event_path: str = "./data/trial-events.jsonl"
    trial_code_version: str = "development"
    trial_worker_id: str = ""
    cors_origins: tuple[str, ...] = (
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    )

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> AppSettings:
        algorithms = tuple(
            algorithm.strip()
            for algorithm in values.get("FACTORY_JWT_ALGORITHMS", "RS256").split(",")
            if algorithm.strip()
        )
        return cls(
            environment=values.get("FACTORY_ENVIRONMENT", "development"),
            database_url=values.get("FACTORY_DATABASE_URL", "sqlite+pysqlite:///./factory-rfq.db"),
            owner_actor_id=values.get("FACTORY_OWNER_ACTOR_ID", "owner-001"),
            owner_password=values.get("FACTORY_OWNER_PASSWORD", ""),
            owner_session_key=values.get("FACTORY_OWNER_SESSION_KEY", ""),
            quote_delivery_actor_id=values.get("FACTORY_QUOTE_DELIVERY_ACTOR_ID", ""),
            jwt_key=values.get("FACTORY_JWT_KEY", "").replace("\\n", "\n"),
            jwt_algorithms=algorithms,
            jwt_issuer=values.get("FACTORY_JWT_ISSUER", ""),
            jwt_audience=values.get("FACTORY_JWT_AUDIENCE", ""),
            s3_bucket=values.get("FACTORY_S3_BUCKET", ""),
            s3_prefix=values.get("FACTORY_S3_PREFIX", "factory-rfq"),
            s3_endpoint_url=values.get("FACTORY_S3_ENDPOINT_URL") or None,
            s3_region=values.get("FACTORY_S3_REGION") or None,
            s3_access_key_id=values.get("FACTORY_S3_ACCESS_KEY_ID") or None,
            s3_secret_access_key=values.get("FACTORY_S3_SECRET_ACCESS_KEY") or None,
            s3_use_ssl=_parse_bool(values.get("FACTORY_S3_USE_SSL", "true")),
            local_archive_path=values.get(
                "FACTORY_LOCAL_ARCHIVE_PATH",
                "./data/trial-attachments",
            ),
            clamav_host=values.get("FACTORY_CLAMAV_HOST", "127.0.0.1"),
            clamav_port=int(values.get("FACTORY_CLAMAV_PORT", "3310")),
            max_upload_size_bytes=int(
                values.get("FACTORY_MAX_UPLOAD_SIZE_BYTES", str(100 * 1024 * 1024))
            ),
            deepseek_api_key=values.get("FACTORY_DEEPSEEK_API_KEY", ""),
            deepseek_base_url=values.get(
                "FACTORY_DEEPSEEK_BASE_URL",
                "https://api.deepseek.com",
            ),
            deepseek_model=values.get("FACTORY_DEEPSEEK_MODEL", "deepseek-v4-pro"),
            embedding_device=values.get("FACTORY_EMBEDDING_DEVICE") or None,
            trial_event_path=values.get(
                "FACTORY_TRIAL_EVENT_PATH",
                "./data/trial-events.jsonl",
            ),
            trial_code_version=values.get("FACTORY_TRIAL_CODE_VERSION", "development"),
            trial_worker_id=values.get("FACTORY_TRIAL_WORKER_ID", ""),
            cors_origins=tuple(
                origin.strip()
                for origin in values.get(
                    "FACTORY_CORS_ORIGINS",
                    "http://127.0.0.1:3000,http://localhost:3000",
                ).split(",")
                if origin.strip()
            ),
        )

    @classmethod
    def from_environment(cls) -> AppSettings:
        return cls.from_mapping(os.environ)

    @property
    def effective_quote_delivery_actor_id(self) -> str:
        configured = self.quote_delivery_actor_id.strip()
        if configured:
            return configured
        if self.environment.lower() != "production":
            return _NON_PRODUCTION_QUOTE_DELIVERY_ACTOR_ID
        raise ConfigurationError(
            "FACTORY_QUOTE_DELIVERY_ACTOR_ID must be configured in production."
        )

    def validate(self) -> None:
        if not self.owner_actor_id.strip():
            raise ConfigurationError("FACTORY_OWNER_ACTOR_ID must not be empty.")
        if not self.jwt_algorithms or any(item.lower() == "none" for item in self.jwt_algorithms):
            raise ConfigurationError("At least one signed JWT algorithm is required.")
        if self.max_upload_size_bytes < 1:
            raise ConfigurationError("FACTORY_MAX_UPLOAD_SIZE_BYTES must be positive.")
        if not self.local_archive_path.strip():
            raise ConfigurationError("FACTORY_LOCAL_ARCHIVE_PATH must not be empty.")
        if bool(self.owner_password) != bool(self.owner_session_key):
            raise ConfigurationError(
                "FACTORY_OWNER_PASSWORD and FACTORY_OWNER_SESSION_KEY must be configured together."
            )
        if "*" in self.cors_origins:
            raise ConfigurationError("FACTORY_CORS_ORIGINS must list explicit origins.")
        if not self.deepseek_model.strip():
            raise ConfigurationError("FACTORY_DEEPSEEK_MODEL must not be empty.")
        if not self.trial_event_path.strip():
            raise ConfigurationError("FACTORY_TRIAL_EVENT_PATH must not be empty.")
        if not self.trial_code_version.strip():
            raise ConfigurationError("FACTORY_TRIAL_CODE_VERSION must not be empty.")
        if self.environment.lower() == "production":
            missing = [
                name
                for name, value in (
                    ("FACTORY_JWT_KEY", self.jwt_key),
                    ("FACTORY_JWT_ISSUER", self.jwt_issuer),
                    ("FACTORY_JWT_AUDIENCE", self.jwt_audience),
                    ("FACTORY_S3_BUCKET", self.s3_bucket),
                    (
                        "FACTORY_QUOTE_DELIVERY_ACTOR_ID",
                        self.quote_delivery_actor_id,
                    ),
                )
                if not value.strip()
            ]
            if not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
                missing.append("PostgreSQL FACTORY_DATABASE_URL")
            if missing:
                raise ConfigurationError(
                    "Production configuration is incomplete: " + ", ".join(missing)
                )
        if self.effective_quote_delivery_actor_id == self.owner_actor_id:
            raise ConfigurationError(
                "FACTORY_QUOTE_DELIVERY_ACTOR_ID must identify a dedicated non-owner subject."
            )


@dataclass(slots=True)
class Runtime:
    settings: AppSettings
    engine: Engine
    inquiries: DurableInquiryModule
    agent: AgentApplication
    conversation_agent: ConversationApplication
    trial_workspace: TrialWorkspace
    trial_owner_operations: TrialOwnerOperations
    trial_worker: TrialWorker
    trial_replay_runner: ConversationReplayRunner
    authenticator: ActorAuthenticator
    owner_sessions: OwnerSessionManager | None
    file_archive: FileArchive | None
    attachment_registry: AttachmentRegistry
    drawing_understanding: DrawingUnderstandingApplication | None
    knowledge_documents: KnowledgeDocumentModule
    knowledge_worker: KnowledgeProcessingWorker | None
    knowledge_search: KnowledgeSearchModule | None

    def readiness(self) -> bool:
        try:
            with self.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                schema = inspect(connection)
                required_tables = (
                    "alembic_version",
                    "inquiries",
                    "audit_events",
                    "command_inbox",
                    "outbox_events",
                    "process_instances",
                    "process_events",
                    "archived_attachments",
                    "knowledge_documents",
                    "knowledge_document_versions",
                    "knowledge_processing_jobs",
                    "knowledge_chunks",
                    "structured_fact_candidates",
                    "materials",
                    "material_prices",
                    "machine_capabilities",
                    "process_capabilities",
                    "quality_boundaries",
                )
                if not all(schema.has_table(table) for table in required_tables):
                    return False
                version = connection.scalar(text("SELECT version_num FROM alembic_version"))
                if version != _SCHEMA_HEAD:
                    return False
                return _database_append_only_guards(connection) >= _APPEND_ONLY_GUARDS
        except SQLAlchemyError:
            return False

    def close(self) -> None:
        self.engine.dispose()


def build_runtime(settings: AppSettings | None = None) -> Runtime:
    resolved = settings or AppSettings.from_environment()
    resolved.validate()
    engine_options: dict[str, object] = {"pool_pre_ping": True}
    if resolved.database_url.startswith("sqlite"):
        engine_options["connect_args"] = {"check_same_thread": False}
    engine = create_engine(resolved.database_url, **engine_options)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    persistence = SqlAlchemyPersistence(sessions)

    def clock() -> datetime:
        return datetime.now(UTC)

    core = InquiryModule(
        repository=persistence,
        clock=clock,
        id_factory=lambda: str(uuid4()),
        owner_actor_id=resolved.owner_actor_id,
        quote_delivery_actor_id=resolved.effective_quote_delivery_actor_id,
        remember_command_results=False,
        risk_policy=ManualOnlyRiskPolicy(),
    )
    inquiries = DurableInquiryModule(
        core=core,
        persistence=persistence,
        clock=clock,
        event_id_factory=lambda: str(uuid4()),
    )
    intake_skill = RequirementIntakeSkill()
    agent = InquiryAgent(
        context_reader=InquiryViewContextTool(inquiries),
        routes={
            AgentTriggerKind.INQUIRY_RECEIVED: intake_skill,
            AgentTriggerKind.INQUIRY_CHANGED: intake_skill,
        },
    )
    knowledge_repository = SqlAlchemyKnowledgeRepository(sessions)
    reference_data = ReferenceDataModule(knowledge_repository)
    embedder = LocalBgeSmallZhEmbedder(device=resolved.embedding_device)
    knowledge_search = (
        KnowledgeSearchModule(
            repository=knowledge_repository,
            embedder=embedder,
            answerer=DeepSeekKnowledgeAnswerer(
                api_key=resolved.deepseek_api_key,
                base_url=resolved.deepseek_base_url,
            ),
        )
        if resolved.deepseek_api_key
        else None
    )
    factory_tool = LiveFactoryInquiryTool(
        reference_data=reference_data,
        knowledge_search=knowledge_search,
        catalog_provider=None,
    )
    factory_routing = FactoryInquiryRoutingSkill()
    conversation_model = (
        DeepSeekConversationModel(
            config=DeepSeekConfig(
                api_key=resolved.deepseek_api_key,
                base_url=resolved.deepseek_base_url,
                model_id=resolved.deepseek_model,
            )
        )
        if resolved.deepseek_api_key
        else LocalRuleConversationModel()
    )
    conversation_skill = ConversationIntakeSkill()
    planned_skills = (
        ProcessAssessmentSkill(),
        QualityAssessmentSkill(),
        DeliveryAssessmentSkill(),
        QuoteReadinessSkill(),
        ResponseCompositionSkill(),
    )
    policy_gate = DefaultAgentPolicyGate()
    verifier = DefaultAgentStepVerifier()
    planning_loop = BoundedAgentLoop(
        skills={skill.skill_name: skill for skill in planned_skills},
        policy_gate=policy_gate,
        verifier=verifier,
        factory_tool=factory_tool,
        budget=AgentLoopBudget(),
    )
    conversation_agent = ConversationAgent(
        model=conversation_model,
        skill=conversation_skill,
        factory_tool=factory_tool,
        factory_routing=factory_routing,
        execution_plan_compiler=DefaultAgentExecutionPlanCompiler(),
        planning_loop=planning_loop,
        clock=clock,
    )
    file_archive = _build_file_archive(resolved)
    drawing_understanding = (
        DrawingUnderstandingApplication(
            files=file_archive,
            parser=UniversalDrawingParser(
                ocr=WindowsMediaOcrAdapter() if os.name == "nt" else None
            ),
        )
        if file_archive is not None
        else None
    )
    trial_workspace = TrialWorkspace(
        event_store=JsonlTrialEventStore(Path(resolved.trial_event_path)),
        id_factory=lambda: str(uuid4()),
    )
    inbound_policy = InboundMessagePolicy()
    trial_worker = TrialWorker(
        workspace=trial_workspace,
        inquiries=inquiries,
        agent=conversation_agent,
        clock=clock,
        versions=TrialWorkerVersions(
            model=conversation_model.model_id,
            prompt=conversation_skill.prompt_version,
            skills=(
                conversation_skill.skill_id,
                factory_routing.skill_id,
                *(skill.skill_id for skill in planned_skills),
            ),
            rules=(
                f"{conversation_agent.policy_version}+{policy_gate.policy_version}+"
                f"{verifier.verifier_version}+{planning_loop.loop_version}"
            ),
            code=resolved.trial_code_version,
        ),
        worker_id=resolved.trial_worker_id.strip() or f"trial-worker-pid-{os.getpid()}",
        inbound_policy=inbound_policy,
        drawing_understanding=drawing_understanding,
    )
    trial_owner_operations = TrialOwnerOperations(
        workspace=trial_workspace,
        inquiries=inquiries,
        clock=clock,
        owner_actor_id=resolved.owner_actor_id,
        quote_delivery_actor_id=resolved.effective_quote_delivery_actor_id,
    )
    trial_replay_runner = ConversationReplayRunner(
        agent=conversation_agent,
        clock=clock,
        inbound_policy=inbound_policy,
    )
    owner_sessions = (
        OwnerSessionManager(
            owner_id=resolved.owner_actor_id,
            password=resolved.owner_password,
            signing_key=resolved.owner_session_key,
            clock=clock,
        )
        if resolved.owner_password and resolved.owner_session_key
        else None
    )
    authenticator: ActorAuthenticator = (
        owner_sessions
        if owner_sessions is not None
        else JwtActorAuthenticator(
            key=resolved.jwt_key,
            algorithms=resolved.jwt_algorithms,
            issuer=resolved.jwt_issuer,
            audience=resolved.jwt_audience,
            owner_subject=resolved.owner_actor_id,
        )
        if resolved.jwt_key and resolved.jwt_issuer and resolved.jwt_audience
        else RejectingAuthenticator()
    )
    attachment_registry = SqlAlchemyAttachmentRegistry(sessions, clock=clock)
    knowledge_documents = KnowledgeDocumentModule(
        repository=knowledge_repository,
        clock=clock,
        id_factory=lambda: str(uuid4()),
        review_embedder=embedder,
    )
    analyzer = (
        DeepSeekKnowledgeAnalyzer(
            api_key=resolved.deepseek_api_key,
            base_url=resolved.deepseek_base_url,
        )
        if resolved.deepseek_api_key
        else None
    )
    knowledge_worker = (
        KnowledgeProcessingWorker(
            repository=knowledge_repository,
            processor=KnowledgeFileProcessor(
                files=file_archive,
                parser=UniversalDocumentParser(),
                analyzer=analyzer,
                embedder=embedder,
            ),
            clock=clock,
            id_factory=lambda: str(uuid4()),
        )
        if file_archive is not None
        else None
    )
    return Runtime(
        settings=resolved,
        engine=engine,
        inquiries=inquiries,
        agent=agent,
        conversation_agent=conversation_agent,
        trial_workspace=trial_workspace,
        trial_owner_operations=trial_owner_operations,
        trial_worker=trial_worker,
        trial_replay_runner=trial_replay_runner,
        authenticator=authenticator,
        owner_sessions=owner_sessions,
        file_archive=file_archive,
        attachment_registry=attachment_registry,
        drawing_understanding=drawing_understanding,
        knowledge_documents=knowledge_documents,
        knowledge_worker=knowledge_worker,
        knowledge_search=knowledge_search,
    )


def _build_file_archive(settings: AppSettings) -> FileArchive | None:
    object_store: ObjectStore
    scanner: Scanner
    if settings.s3_bucket:
        object_store = S3ObjectStore.from_boto3(
            bucket=settings.s3_bucket,
            prefix=settings.s3_prefix,
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            use_ssl=settings.s3_use_ssl,
        )
        scanner = ClamAVScanner(host=settings.clamav_host, port=settings.clamav_port)
    elif settings.environment.lower() != "production":
        object_store = LocalObjectStore(Path(settings.local_archive_path))
        scanner = (
            WindowsDefenderScanner()
            if os.name == "nt"
            else ClamAVScanner(host=settings.clamav_host, port=settings.clamav_port)
        )
    else:
        return None
    return FileArchive(
        object_store=object_store,
        scanner=scanner,
        id_factory=lambda: str(uuid4()),
        max_size_bytes=settings.max_upload_size_bytes,
    )


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"Invalid boolean value: {value}")


def _database_append_only_guards(connection: Connection) -> frozenset[tuple[str, str]]:
    dialect = connection.dialect.name
    if dialect == "sqlite":
        rows = connection.execute(
            text("SELECT tbl_name, name FROM sqlite_master WHERE type = 'trigger'")
        )
    elif dialect == "postgresql":
        rows = connection.execute(
            text(
                """
                SELECT relation.relname, trigger.tgname
                FROM pg_trigger AS trigger
                JOIN pg_class AS relation ON relation.oid = trigger.tgrelid
                JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE NOT trigger.tgisinternal
                  AND namespace.nspname = current_schema()
                """
            )
        )
    else:
        return frozenset()
    return frozenset((str(table), str(trigger)) for table, trigger in rows)

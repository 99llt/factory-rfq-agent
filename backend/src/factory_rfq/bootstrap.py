from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from re import fullmatch
from typing import Any, cast
from urllib.parse import urlparse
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
from factory_rfq.agent.skills.response_composition import (
    ResponseCompositionSkill,
    drawing_handoff_response,
)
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
from factory_rfq.domain.risk import ConservativeRiskPolicy, ManualOnlyRiskPolicy
from factory_rfq.drawing import (
    DrawingFactKind,
    DrawingUnderstandingApplication,
    UniversalDrawingParser,
    WindowsMediaOcrAdapter,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisWorker,
    DrawingPackageProcessor,
    LegacyDrawingPackageProcessor,
)
from factory_rfq.drawing.cad import CadEnrichedDrawingPackageProcessor, OcpStepAdapter
from factory_rfq.drawing.fact_coordination import FACT_COORDINATION_POLICY_VERSION
from factory_rfq.drawing.ir import DrawingIrMode
from factory_rfq.drawing.promotion import DrawingPromotionGate
from factory_rfq.drawing.vision import (
    DEFAULT_DRAWING_VISION_MAX_IMAGE_PIXELS,
    DEFAULT_DRAWING_VISION_MAX_INPUT_TOKENS,
    DEFAULT_DRAWING_VISION_MAX_OUTPUT_TOKENS,
    DEFAULT_DRAWING_VISION_MAX_PAGES_PER_TASK,
    DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK,
    DEFAULT_DRAWING_VISION_MAX_RECHECKS_PER_TASK,
    DrawingVisionApiProfile,
    DrawingVisionConfig,
    EvidenceVerifiedDrawingPackageProcessor,
    OpenAICompatibleDrawingVisionModel,
    PdfiumDrawingPageRenderer,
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
from factory_rfq.manufacturing import (
    KimiManufacturingAnalysisModule,
    KimiManufacturingConfig,
    KimiManufacturingModel,
    ManufacturingAnalysisModule,
)
from factory_rfq.orchestration import (
    CurrentOrchestratorAdapter,
    InquiryOrchestrator,
    LangGraphPrimaryOrchestratorAdapter,
    OrchestratorMode,
    OrchestratorUnavailableError,
    ShadowOrchestratorAdapter,
    select_orchestrator,
)
from factory_rfq.orchestration.checkpoints import CheckpointerHandle, open_checkpointer
from factory_rfq.orchestration.context_management import ContextAssembler
from factory_rfq.orchestration.langgraph_primary_runtime import (
    LangGraphPrimaryExecution,
)
from factory_rfq.orchestration.langgraph_runtime import LangGraphShadowExecution
from factory_rfq.persistence import (
    SqlAlchemyAttachmentRegistry,
    SqlAlchemyDrawingAnalysisRepository,
    SqlAlchemyKnowledgeRepository,
    SqlAlchemyPersistence,
)
from factory_rfq.security import (
    ActorAuthenticator,
    AuthenticationError,
    JwtActorAuthenticator,
    OwnerSessionManager,
)
from factory_rfq.trial.contracts import DrawingAnalysisRevisionVersions
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
    TrialOwnerOperations,
    TrialWorker,
    TrialWorkerVersions,
)
from factory_rfq.trial.jsonl import JsonlTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace
from factory_rfq.usage import (
    JsonlModelUsageStore,
    TokenUsageModule,
    TrialWorkspaceUsageSource,
)


class ConfigurationError(ValueError):
    pass


_SCHEMA_HEAD = "0007_drawing_content_fingerprint"
_NON_PRODUCTION_QUOTE_DELIVERY_ACTOR_ID = "quote-delivery-adapter"
_APPEND_ONLY_GUARDS = frozenset(
    {
        ("audit_events", "audit_events_no_update"),
        ("audit_events", "audit_events_no_delete"),
        ("process_events", "process_events_no_update"),
        ("process_events", "process_events_no_delete"),
        ("archived_attachments", "archived_attachments_no_update"),
        ("archived_attachments", "archived_attachments_no_delete"),
        ("drawing_analysis_reports", "drawing_analysis_reports_no_update"),
        ("drawing_analysis_reports", "drawing_analysis_reports_no_delete"),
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
    drawing_vision_api_key: str = ""
    drawing_vision_base_url: str = (
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    drawing_vision_model: str = ""
    drawing_vision_model_revision: str = ""
    drawing_vision_api_profile: DrawingVisionApiProfile = (
        DrawingVisionApiProfile.GENERIC
    )
    drawing_vision_max_pages_per_task: int = (
        DEFAULT_DRAWING_VISION_MAX_PAGES_PER_TASK
    )
    drawing_vision_max_rechecks_per_task: int = (
        DEFAULT_DRAWING_VISION_MAX_RECHECKS_PER_TASK
    )
    drawing_vision_max_provider_calls_per_task: int = (
        DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK
    )
    drawing_direct_kimi: bool = False
    drawing_vision_candidate_label: str = ""
    drawing_vision_promotion_result_path: str = ""
    drawing_vision_promotion_result_sha256: str = ""
    drawing_vision_mapping_path: str = ""
    drawing_vision_mapping_sha256: str = ""
    embedding_device: str | None = None
    trial_event_path: str = "./data/trial-events.jsonl"
    model_usage_path: str = "./data/model-usage.jsonl"
    trial_code_version: str = "development"
    trial_worker_id: str = ""
    trial_orchestrator_mode: OrchestratorMode = OrchestratorMode.CUSTOM
    langgraph_checkpoint_url: str = "sqlite:///./data/langgraph-checkpoints.sqlite3"
    risk_policy: str = "manual-only"
    trial_auto_confirm_requirements: bool = False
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
            drawing_vision_api_key=values.get("FACTORY_DRAWING_VISION_API_KEY", ""),
            drawing_vision_base_url=values.get(
                "FACTORY_DRAWING_VISION_BASE_URL",
                "https://dashscope.aliyuncs.com/compatible-mode/v1",
            ),
            drawing_vision_model=values.get(
                "FACTORY_DRAWING_VISION_MODEL",
                "",
            ),
            drawing_vision_model_revision=values.get(
                "FACTORY_DRAWING_VISION_MODEL_REVISION",
                "",
            ),
            drawing_vision_api_profile=_parse_drawing_vision_api_profile(
                values.get("FACTORY_DRAWING_VISION_API_PROFILE", "generic")
            ),
            drawing_vision_max_pages_per_task=int(
                values.get(
                    "FACTORY_DRAWING_VISION_MAX_PAGES_PER_TASK",
                    str(DEFAULT_DRAWING_VISION_MAX_PAGES_PER_TASK),
                )
            ),
            drawing_vision_max_rechecks_per_task=int(
                values.get(
                    "FACTORY_DRAWING_VISION_MAX_RECHECKS_PER_TASK",
                    str(DEFAULT_DRAWING_VISION_MAX_RECHECKS_PER_TASK),
                )
            ),
            drawing_vision_max_provider_calls_per_task=int(
                values.get(
                    "FACTORY_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK",
                    str(DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK),
                )
            ),
            drawing_direct_kimi=_parse_bool(
                values.get("FACTORY_DRAWING_DIRECT_KIMI", "false")
            ),
            drawing_vision_candidate_label=values.get(
                "FACTORY_DRAWING_VISION_CANDIDATE_LABEL",
                "",
            ),
            drawing_vision_promotion_result_path=values.get(
                "FACTORY_DRAWING_VISION_PROMOTION_RESULT_PATH",
                "",
            ),
            drawing_vision_promotion_result_sha256=values.get(
                "FACTORY_DRAWING_VISION_PROMOTION_RESULT_SHA256",
                "",
            ),
            drawing_vision_mapping_path=values.get(
                "FACTORY_DRAWING_VISION_MAPPING_PATH",
                "",
            ),
            drawing_vision_mapping_sha256=values.get(
                "FACTORY_DRAWING_VISION_MAPPING_SHA256",
                "",
            ),
            embedding_device=values.get("FACTORY_EMBEDDING_DEVICE") or None,
            trial_event_path=values.get(
                "FACTORY_TRIAL_EVENT_PATH",
                "./data/trial-events.jsonl",
            ),
            model_usage_path=values.get(
                "FACTORY_MODEL_USAGE_PATH",
                "./data/model-usage.jsonl",
            ),
            trial_code_version=values.get("FACTORY_TRIAL_CODE_VERSION", "development"),
            trial_worker_id=values.get("FACTORY_TRIAL_WORKER_ID", ""),
            trial_orchestrator_mode=_parse_orchestrator_mode(
                values.get("FACTORY_TRIAL_ORCHESTRATOR_MODE", "custom")
            ),
            langgraph_checkpoint_url=values.get(
                "FACTORY_LANGGRAPH_CHECKPOINT_URL",
                "sqlite:///./data/langgraph-checkpoints.sqlite3",
            ),
            risk_policy=values.get("FACTORY_RISK_POLICY", "manual-only"),
            trial_auto_confirm_requirements=_parse_bool(
                values.get("FACTORY_TRIAL_AUTO_CONFIRM_REQUIREMENTS", "false")
            ),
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
        deepseek_url = urlparse(self.deepseek_base_url)
        if deepseek_url.scheme not in {"https", "http"} or not deepseek_url.netloc:
            raise ConfigurationError("FACTORY_DEEPSEEK_BASE_URL must be HTTP(S).")
        drawing_vision_url = urlparse(self.drawing_vision_base_url)
        if drawing_vision_url.scheme not in {"https", "http"} or not drawing_vision_url.netloc:
            raise ConfigurationError("FACTORY_DRAWING_VISION_BASE_URL must be HTTP(S).")
        if self.drawing_vision_api_key and not self.drawing_vision_model.strip():
            raise ConfigurationError("FACTORY_DRAWING_VISION_MODEL must not be empty.")
        if self.drawing_vision_api_profile is DrawingVisionApiProfile.DEEPSEEK:
            raise ConfigurationError(
                "The DeepSeek profile is text-only and cannot be the drawing vision model."
            )
        if (
            self.drawing_vision_api_key
            and not self.drawing_direct_kimi
            and not self.deepseek_api_key
        ):
            raise ConfigurationError(
                "FACTORY_DEEPSEEK_API_KEY is required for Drawing M3 text review."
            )
        if (
            self.drawing_vision_api_key
            and self.drawing_direct_kimi
            and self.drawing_vision_api_profile
            is not DrawingVisionApiProfile.KIMI_K2
        ):
            raise ConfigurationError(
                "FACTORY_DRAWING_DIRECT_KIMI requires the kimi_k2 API profile."
            )
        if self.drawing_vision_max_pages_per_task < 1:
            raise ConfigurationError(
                "FACTORY_DRAWING_VISION_MAX_PAGES_PER_TASK must be positive."
            )
        if self.drawing_vision_max_rechecks_per_task < 0:
            raise ConfigurationError(
                "FACTORY_DRAWING_VISION_MAX_RECHECKS_PER_TASK cannot be negative."
            )
        if self.drawing_vision_max_provider_calls_per_task < 1:
            raise ConfigurationError(
                "FACTORY_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK must be positive."
            )
        if not self.trial_event_path.strip():
            raise ConfigurationError("FACTORY_TRIAL_EVENT_PATH must not be empty.")
        if not self.trial_code_version.strip():
            raise ConfigurationError("FACTORY_TRIAL_CODE_VERSION must not be empty.")
        if not self.langgraph_checkpoint_url.strip():
            raise ConfigurationError(
                "FACTORY_LANGGRAPH_CHECKPOINT_URL must not be empty."
            )
        if self.risk_policy not in {"manual-only", "conservative"}:
            raise ConfigurationError("FACTORY_RISK_POLICY must be 'manual-only' or 'conservative'.")
        if self.environment.lower() == "production":
            if deepseek_url.scheme != "https":
                raise ConfigurationError(
                    "FACTORY_DEEPSEEK_BASE_URL must use HTTPS in production."
                )
            if drawing_vision_url.scheme != "https":
                raise ConfigurationError(
                    "FACTORY_DRAWING_VISION_BASE_URL must use HTTPS in production."
                )
            missing = [
                name
                for name, value in (
                    ("FACTORY_JWT_KEY", self.jwt_key),
                    ("FACTORY_JWT_ISSUER", self.jwt_issuer),
                    ("FACTORY_JWT_AUDIENCE", self.jwt_audience),
                    ("FACTORY_S3_BUCKET", self.s3_bucket),
                    ("FACTORY_DEEPSEEK_API_KEY", self.deepseek_api_key),
                    (
                        "FACTORY_DRAWING_VISION_API_KEY",
                        self.drawing_vision_api_key,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_MODEL",
                        self.drawing_vision_model,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_MODEL_REVISION",
                        self.drawing_vision_model_revision,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_CANDIDATE_LABEL",
                        self.drawing_vision_candidate_label,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_PROMOTION_RESULT_PATH",
                        self.drawing_vision_promotion_result_path,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_PROMOTION_RESULT_SHA256",
                        self.drawing_vision_promotion_result_sha256,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_MAPPING_PATH",
                        self.drawing_vision_mapping_path,
                    ),
                    (
                        "FACTORY_DRAWING_VISION_MAPPING_SHA256",
                        self.drawing_vision_mapping_sha256,
                    ),
                    (
                        "FACTORY_QUOTE_DELIVERY_ACTOR_ID",
                        self.quote_delivery_actor_id,
                    ),
                )
                if not value.strip()
            ]
            if not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
                missing.append("PostgreSQL FACTORY_DATABASE_URL")
            if (
                self.trial_orchestrator_mode is not OrchestratorMode.CUSTOM
                and not self.langgraph_checkpoint_url.startswith(
                    ("postgresql://", "postgresql+psycopg://")
                )
            ):
                missing.append("PostgreSQL FACTORY_LANGGRAPH_CHECKPOINT_URL")
            if missing:
                raise ConfigurationError(
                    "Production configuration is incomplete: " + ", ".join(missing)
                )
            _validate_drawing_vision_promotion(self)
            _validate_drawing_vision_mapping(self)
        if self.effective_quote_delivery_actor_id == self.owner_actor_id:
            raise ConfigurationError(
                "FACTORY_QUOTE_DELIVERY_ACTOR_ID must identify a dedicated non-owner subject."
            )


def _validate_drawing_vision_promotion(
    settings: AppSettings,
) -> frozenset[tuple[DrawingFactKind, str]]:
    payload = _hash_pinned_json(
        path_value=settings.drawing_vision_promotion_result_path,
        expected_hash=settings.drawing_vision_promotion_result_sha256,
        artifact_name="Drawing vision promotion result",
        max_bytes=1_000_000,
    )
    label = settings.drawing_vision_candidate_label
    if label not in {"A", "B"} or payload.get("recommended_candidate") != label:
        raise ConfigurationError(
            "Configured drawing model does not match the promoted blind candidate."
        )
    if payload.get("mapping_revealed") is not False:
        raise ConfigurationError("Drawing vision promotion result must remain blinded.")
    candidates = payload.get("candidates")
    if not isinstance(candidates, dict):
        raise ConfigurationError("Drawing vision promotion result has no candidate scores.")
    selected = candidates.get(label)
    if not isinstance(selected, dict) or selected.get("eligible") is not True:
        raise ConfigurationError("Configured drawing candidate did not pass promotion.")
    cohorts = selected.get("cohorts")
    if not isinstance(cohorts, list) or not cohorts:
        raise ConfigurationError("Promoted drawing candidate has no scored cohorts.")
    if any(
        not isinstance(cohort, dict)
        or cohort.get("eligible") is not True
        or bool(cohort.get("reason_codes"))
        or not _drawing_promotion_cohort_passes(cohort)
        for cohort in cohorts
    ):
        raise ConfigurationError("A drawing candidate cohort did not pass promotion.")
    approved: set[tuple[DrawingFactKind, str]] = set()
    try:
        for cohort in cast(list[dict[str, Any]], cohorts):
            field = DrawingFactKind(str(cohort["field"]))
            input_type = str(cohort["input_type"]).strip()
            if not input_type:
                raise ValueError("empty input type")
            approved.add((field, input_type))
    except (KeyError, TypeError, ValueError) as error:
        raise ConfigurationError("Drawing promotion cohort identity is invalid.") from error
    if len(approved) != len(cohorts):
        raise ConfigurationError("Drawing promotion cohorts must be unique.")
    return frozenset(approved)


def _validate_drawing_vision_mapping(settings: AppSettings) -> None:
    payload = _hash_pinned_json(
        path_value=settings.drawing_vision_mapping_path,
        expected_hash=settings.drawing_vision_mapping_sha256,
        artifact_name="Drawing vision candidate mapping",
        max_bytes=100_000,
    )
    expected = {
        "schema_version": 2,
        "candidate_label": settings.drawing_vision_candidate_label,
        "model_id": settings.drawing_vision_model,
        "model_revision": settings.drawing_vision_model_revision,
        "api_profile": settings.drawing_vision_api_profile.value,
        "base_url": settings.drawing_vision_base_url.rstrip("/"),
        "promotion_result_sha256": settings.drawing_vision_promotion_result_sha256,
    }
    if any(payload.get(key) != value for key, value in expected.items()):
        raise ConfigurationError(
            "Drawing vision candidate mapping does not match production configuration."
        )


def _hash_pinned_json(
    *,
    path_value: str,
    expected_hash: str,
    artifact_name: str,
    max_bytes: int,
) -> dict[str, Any]:
    if fullmatch(r"[0-9a-f]{64}", expected_hash) is None:
        raise ConfigurationError(f"{artifact_name} SHA-256 must be lowercase hexadecimal.")
    try:
        payload_bytes = Path(path_value).read_bytes()
    except OSError as error:
        raise ConfigurationError(f"{artifact_name} cannot be read.") from error
    if len(payload_bytes) > max_bytes:
        raise ConfigurationError(f"{artifact_name} is unexpectedly large.")
    if sha256(payload_bytes).hexdigest() != expected_hash:
        raise ConfigurationError(f"{artifact_name} SHA-256 does not match.")
    try:
        decoded = json.loads(payload_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigurationError(f"{artifact_name} is not valid JSON.") from error
    if not isinstance(decoded, dict):
        raise ConfigurationError(f"{artifact_name} must be a JSON object.")
    return cast(dict[str, Any], decoded)


def _drawing_promotion_cohort_passes(cohort: dict[str, Any]) -> bool:
    gate = DrawingPromotionGate()
    try:
        return (
            int(cohort["development_case_count"]) >= gate.min_development_cases
            and int(cohort["shadow_case_count"]) >= gate.min_shadow_cases
            and float(cohort["precision"]) >= gate.min_precision
            and float(cohort["recall"]) >= gate.min_recall
            and float(cohort["evidence_rate"]) >= gate.min_evidence_rate
            and float(cohort["unsupported_hallucination_rate"])
            < gate.max_unsupported_hallucination_rate
            and int(cohort["conflict_count"]) == 0
            and int(cohort["recent_critical_false_value_count"]) == 0
        )
    except (KeyError, TypeError, ValueError):
        return False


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
    trial_orchestrator: InquiryOrchestrator
    trial_replay_runner: ConversationReplayRunner
    authenticator: ActorAuthenticator
    owner_sessions: OwnerSessionManager | None
    file_archive: FileArchive | None
    attachment_registry: AttachmentRegistry
    drawing_understanding: DrawingUnderstandingApplication | None
    drawing_analysis: DrawingAnalysisModule
    drawing_worker: DrawingAnalysisWorker | None
    knowledge_documents: KnowledgeDocumentModule
    knowledge_worker: KnowledgeProcessingWorker | None
    knowledge_search: KnowledgeSearchModule | None
    model_usage: TokenUsageModule
    langgraph_checkpoints: CheckpointerHandle | None = None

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
                    "drawing_analysis_tasks",
                    "drawing_analysis_reports",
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
        if self.langgraph_checkpoints is not None:
            self.langgraph_checkpoints.close()
        self.engine.dispose()


def build_runtime(settings: AppSettings | None = None) -> Runtime:
    resolved = settings or AppSettings.from_environment()
    resolved.validate()
    approved_drawing_cohorts = (
        _validate_drawing_vision_promotion(resolved)
        if resolved.environment.lower() == "production"
        else None
    )
    engine_options: dict[str, object] = {"pool_pre_ping": True}
    if resolved.database_url.startswith("sqlite"):
        engine_options["connect_args"] = {"check_same_thread": False}
    engine = create_engine(resolved.database_url, **engine_options)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    persistence = SqlAlchemyPersistence(sessions)

    def clock() -> datetime:
        return datetime.now(UTC)

    model_usage_store = JsonlModelUsageStore(
        Path(resolved.model_usage_path),
        clock=clock,
        id_factory=lambda: str(uuid4()),
    )

    core = InquiryModule(
        repository=persistence,
        clock=clock,
        id_factory=lambda: str(uuid4()),
        owner_actor_id=resolved.owner_actor_id,
        quote_delivery_actor_id=resolved.effective_quote_delivery_actor_id,
        remember_command_results=False,
        risk_policy=_build_risk_policy(resolved),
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
        drawing_handoff_response=drawing_handoff_response,
        allow_manufacturing_questions=not resolved.drawing_direct_kimi,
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
    drawing_repository = SqlAlchemyDrawingAnalysisRepository(sessions)
    drawing_model_version = (
            (
                f"{resolved.drawing_vision_model}@{resolved.drawing_vision_model_revision}"
                f":profile:{resolved.drawing_vision_api_profile.value}"
                f":promotion:{resolved.drawing_vision_promotion_result_sha256}"
                f":mapping:{resolved.drawing_vision_mapping_sha256}"
                + (
                    ":direct-fact-extraction"
                    if resolved.drawing_direct_kimi
                    else f":m3:{resolved.deepseek_model}"
                )
            )
            if resolved.drawing_vision_api_key
            else "external-vision-not-configured"
        )
    drawing_policy_prefix = (
        "drawing-review-policy-v6:kimi-single-pass:vision-budget-"
        if resolved.drawing_direct_kimi
        else "drawing-review-policy-v5:scan-fallback:vision-budget-"
    )
    drawing_recheck_budget = (
        0
        if resolved.drawing_direct_kimi
        else resolved.drawing_vision_max_rechecks_per_task
    )
    drawing_call_budget = (
        resolved.drawing_vision_max_pages_per_task
        if resolved.drawing_direct_kimi
        else resolved.drawing_vision_max_provider_calls_per_task
    )
    drawing_analysis_lane = (
        "m1-m3-paused:"
        if resolved.drawing_direct_kimi
        else f"m3-text-{resolved.deepseek_model}-direct-v2:"
    )
    drawing_policy_version = (
        f"{drawing_policy_prefix}"
        f"{resolved.drawing_vision_max_pages_per_task}-"
        f"{drawing_recheck_budget}-"
        f"{drawing_call_budget}:"
        f"input-{DEFAULT_DRAWING_VISION_MAX_INPUT_TOKENS}:"
        f"output-{DEFAULT_DRAWING_VISION_MAX_OUTPUT_TOKENS}:"
        f"kimi-pixels-{DEFAULT_DRAWING_VISION_MAX_IMAGE_PIXELS}:"
        f"{drawing_analysis_lane}"
        f"coordination-{FACT_COORDINATION_POLICY_VERSION}"
    )
    drawing_revision_versions = DrawingAnalysisRevisionVersions(
        analyzer="package-analysis-v2",
        model=drawing_model_version,
        prompt=(
            "drawing-kimi-direct-facts-v1"
            if resolved.drawing_direct_kimi
            else "drawing-vision-v10:m3-deepseek-direct-v2"
        ),
        verifier=(
            "drawing-direct-merge-v1"
            if resolved.drawing_direct_kimi
            else "drawing-verifier-v4"
        ),
        policy=drawing_policy_version,
    )
    drawing_analysis = DrawingAnalysisModule(
        repository=drawing_repository,
        clock=clock,
        id_factory=lambda: str(uuid4()),
        analyzer_version=drawing_revision_versions.analyzer,
        model_version=drawing_revision_versions.model,
        prompt_version=drawing_revision_versions.prompt,
        verifier_version=drawing_revision_versions.verifier,
        policy_version=drawing_revision_versions.policy,
    )
    drawing_worker: DrawingAnalysisWorker | None = None
    if drawing_understanding is not None and file_archive is not None:
        drawing_processor: DrawingPackageProcessor = CadEnrichedDrawingPackageProcessor(
            deterministic=LegacyDrawingPackageProcessor(drawing_understanding),
            cad=OcpStepAdapter(files=file_archive),
        )
        if resolved.drawing_vision_api_key:
            drawing_model = OpenAICompatibleDrawingVisionModel(
                config=DrawingVisionConfig(
                    api_key=resolved.drawing_vision_api_key,
                    base_url=resolved.drawing_vision_base_url,
                    model_id=resolved.drawing_vision_model,
                    api_profile=resolved.drawing_vision_api_profile,
                ),
                usage_recorder=model_usage_store,
            )
            drawing_m3_model = (
                None
                if resolved.drawing_direct_kimi
                else OpenAICompatibleDrawingVisionModel(
                    config=DrawingVisionConfig(
                        api_key=resolved.deepseek_api_key,
                        base_url=resolved.deepseek_base_url,
                        model_id=resolved.deepseek_model,
                        api_profile=DrawingVisionApiProfile.DEEPSEEK,
                    ),
                    usage_recorder=model_usage_store,
                )
            )
            drawing_processor = EvidenceVerifiedDrawingPackageProcessor(
                deterministic=drawing_processor,
                renderer=PdfiumDrawingPageRenderer(files=file_archive),
                vision=drawing_model,
                m3_model=drawing_m3_model,
                approved_cohorts=approved_drawing_cohorts,
                max_pages_per_task=resolved.drawing_vision_max_pages_per_task,
                max_rechecks_per_task=(
                    0
                    if resolved.drawing_direct_kimi
                    else resolved.drawing_vision_max_rechecks_per_task
                ),
                max_provider_calls_per_task=(
                    resolved.drawing_vision_max_pages_per_task
                    if resolved.drawing_direct_kimi
                    else resolved.drawing_vision_max_provider_calls_per_task
                ),
                enable_m3=not resolved.drawing_direct_kimi,
                direct_fact_extraction=resolved.drawing_direct_kimi,
                ir_mode=(
                    DrawingIrMode.LEGACY
                    if resolved.drawing_direct_kimi
                    else None
                ),
            )
        drawing_worker = DrawingAnalysisWorker(
            repository=drawing_repository,
            processor=drawing_processor,
            clock=clock,
            id_factory=lambda: str(uuid4()),
        )
    trial_workspace = TrialWorkspace(
        event_store=JsonlTrialEventStore(Path(resolved.trial_event_path)),
        id_factory=lambda: str(uuid4()),
    )
    model_usage = TokenUsageModule(
        sources=(TrialWorkspaceUsageSource(trial_workspace), model_usage_store),
        clock=clock,
    )
    inbound_policy = InboundMessagePolicy()
    trial_owner_operations = TrialOwnerOperations(
        workspace=trial_workspace,
        inquiries=inquiries,
        clock=clock,
        owner_actor_id=resolved.owner_actor_id,
        quote_delivery_actor_id=resolved.effective_quote_delivery_actor_id,
    )
    manufacturing_analysis = ManufacturingAnalysisModule(clock=clock)
    completed_manufacturing_analysis = (
        KimiManufacturingAnalysisModule(
            clock=clock,
            model=KimiManufacturingModel(
                config=KimiManufacturingConfig(
                    api_key=resolved.drawing_vision_api_key,
                    base_url=resolved.drawing_vision_base_url,
                    model_id=resolved.drawing_vision_model,
                ),
                usage_recorder=model_usage_store,
            ),
        )
        if resolved.drawing_direct_kimi
        else manufacturing_analysis
    )
    langgraph_checkpoints: CheckpointerHandle | None = None
    shadow_execution: LangGraphShadowExecution | None = None
    primary_execution: LangGraphPrimaryExecution | None = None
    if resolved.trial_orchestrator_mode in {
        OrchestratorMode.SHADOW,
        OrchestratorMode.LANGGRAPH,
    }:
        try:
            langgraph_checkpoints = open_checkpointer(
                resolved.langgraph_checkpoint_url
            )
        except (OSError, ValueError) as error:
            raise ConfigurationError(
                "FACTORY_LANGGRAPH_CHECKPOINT_URL could not be initialized."
            ) from error
    context_assembler = ContextAssembler(clock=clock)
    if resolved.trial_orchestrator_mode is OrchestratorMode.SHADOW:
        assert langgraph_checkpoints is not None
        shadow_execution = LangGraphShadowExecution(
            checkpointer=langgraph_checkpoints.saver,
            manufacturing=manufacturing_analysis,
            agent=conversation_agent,
            context_assembler=context_assembler,
        )
    elif resolved.trial_orchestrator_mode is OrchestratorMode.LANGGRAPH:
        assert langgraph_checkpoints is not None
        primary_execution = LangGraphPrimaryExecution(
            checkpointer=langgraph_checkpoints.saver,
            manufacturing=manufacturing_analysis,
            agent=conversation_agent,
            context_assembler=context_assembler,
        )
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
            knowledge="published-factory-knowledge-v1",
        ),
        worker_id=resolved.trial_worker_id.strip() or f"trial-worker-pid-{os.getpid()}",
        inbound_policy=inbound_policy,
        drawing_understanding=drawing_understanding,
        drawing_analysis=drawing_analysis,
        routine_auto_confirmer=(
            trial_owner_operations.auto_confirm_ready_candidates
            if resolved.trial_auto_confirm_requirements or resolved.drawing_direct_kimi
            else None
        ),
        manufacturing_analysis=manufacturing_analysis,
        completed_manufacturing_analysis=completed_manufacturing_analysis,
        primary_execution=primary_execution,
        shadow_execution=shadow_execution,
    )
    current_orchestrator = CurrentOrchestratorAdapter(trial_worker)
    shadow_orchestrator = (
        ShadowOrchestratorAdapter(trial_worker)
        if shadow_execution is not None
        else None
    )
    langgraph_orchestrator = (
        LangGraphPrimaryOrchestratorAdapter(trial_worker)
        if primary_execution is not None
        else None
    )
    try:
        trial_orchestrator = select_orchestrator(
            mode=resolved.trial_orchestrator_mode,
            current=current_orchestrator,
            shadow=shadow_orchestrator,
            langgraph=langgraph_orchestrator,
        )
    except OrchestratorUnavailableError as error:
        raise ConfigurationError(
            "FACTORY_TRIAL_ORCHESTRATOR_MODE requested an unavailable runtime: "
            f"{resolved.trial_orchestrator_mode.value}"
        ) from error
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
        trial_orchestrator=trial_orchestrator,
        trial_replay_runner=trial_replay_runner,
        authenticator=authenticator,
        owner_sessions=owner_sessions,
        file_archive=file_archive,
        attachment_registry=attachment_registry,
        drawing_understanding=drawing_understanding,
        drawing_analysis=drawing_analysis,
        drawing_worker=drawing_worker,
        knowledge_documents=knowledge_documents,
        knowledge_worker=knowledge_worker,
        knowledge_search=knowledge_search,
        model_usage=model_usage,
        langgraph_checkpoints=langgraph_checkpoints,
    )


def _build_risk_policy(settings: AppSettings) -> ManualOnlyRiskPolicy | ConservativeRiskPolicy:
    if settings.risk_policy == "conservative":
        return ConservativeRiskPolicy()
    return ManualOnlyRiskPolicy()


def _parse_orchestrator_mode(value: str) -> OrchestratorMode:
    try:
        return OrchestratorMode(value.strip().lower())
    except ValueError as error:
        allowed = ", ".join(item.value for item in OrchestratorMode)
        raise ConfigurationError(
            "FACTORY_TRIAL_ORCHESTRATOR_MODE must be one of: " + allowed
        ) from error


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


def _parse_drawing_vision_api_profile(value: str) -> DrawingVisionApiProfile:
    try:
        return DrawingVisionApiProfile(value.strip().casefold())
    except ValueError as error:
        supported = ", ".join(profile.value for profile in DrawingVisionApiProfile)
        raise ConfigurationError(
            "FACTORY_DRAWING_VISION_API_PROFILE must be one of: " + supported
        ) from error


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

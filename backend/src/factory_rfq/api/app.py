from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Literal, Protocol

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from factory_rfq.api.trial_presenter import TrialPresenter
from factory_rfq.application.inquiry_module import InquiryModule, InquiryNotFound
from factory_rfq.bootstrap import RejectingAuthenticator, Runtime, build_runtime
from factory_rfq.domain.commands import (
    AssessRisk,
    ConfirmRequirements,
    CreateQuoteDraft,
    DecideProductionReview,
    DecideQuoteReview,
    InquiryCommand,
    MarkFormalQuoteSent,
    ReceiveInquiry,
    RecordCustomerAcceptance,
    RevokeProductionRelease,
    SubmitQuoteDraft,
)
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    InquiryView,
    QuoteMode,
    Rejected,
    RequirementSet,
    ReviewDecision,
)
from factory_rfq.drawing import DrawingAnalysisRequest, DrawingAnalysisResult
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisNotReady,
    DrawingAnalysisReportNotFound,
    DrawingAnalysisTaskNotFound,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
)
from factory_rfq.drawing.evidence_images import (
    DrawingEvidenceImageError,
    DrawingEvidenceImageIntegrityError,
    DrawingEvidenceImageLimitExceeded,
    DrawingEvidenceImageMode,
    DrawingEvidenceImageRegion,
    DrawingEvidenceImageRenderer,
    DrawingEvidenceImageUnavailable,
    PdfiumDrawingEvidenceImageRenderer,
)
from factory_rfq.drawing.part_summary_ai import (
    PartSummaryComposer,
)
from factory_rfq.files import (
    ArchiveSizeLimitExceeded,
    ArchiveStatus,
    AttachmentForbidden,
    AttachmentNotAccepted,
    AttachmentNotFound,
    AttachmentRegistrationConflict,
    AttachmentRegistry,
    AttachmentTargetRequired,
    FileArchive,
    InvalidArchiveRequest,
    ScannerUnavailable,
    resolve_upload_customer_ref,
)
from factory_rfq.knowledge import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    CandidateDecisionAction,
    DuplicateKnowledgeFile,
    IncompleteKnowledgeReview,
    InvalidKnowledgeTransition,
    KnowledgeCategory,
    KnowledgeChunkDecision,
    KnowledgeChunkDecisionAction,
    KnowledgeDocumentModule,
    KnowledgeDocumentNotFound,
    KnowledgeProcessingWorker,
    KnowledgeSearchModule,
    UnresolvedStructuredConflict,
)
from factory_rfq.security import ActorAuthenticator, AuthenticationError
from factory_rfq.trial.application import (
    TrialCommandService,
    TrialConversationConflict,
    TrialFeatureUnavailable,
    TrialReplayRequiresEvaluation,
)
from factory_rfq.trial.contracts import (
    MAX_ACCEPTED_DRAWING_REVIEW_CANDIDATES,
    AcceptedDrawingReviewCandidate,
    DrawingReviewDecisionAction,
    EvaluationVerdict,
    ReplayRunner,
    TrialAgentAction,
)
from factory_rfq.trial.flow import (
    InboundMessagePolicy,
    TrialCommandRejected,
    TrialFlowError,
    TrialOwnerOperations,
)
from factory_rfq.trial.workspace import (
    TrialDrawingAnalysisRevisionStale,
    TrialIdempotencyConflict,
    TrialWorkspace,
)
from factory_rfq.usage import TokenUsageModule

LOGGER = logging.getLogger(__name__)


class InquiryApplication(Protocol):
    def execute(
        self,
        command: InquiryCommand,
        *,
        actor: Actor,
        command_id: str,
        expected_version: int | None = None,
    ) -> Applied | Rejected: ...

    def get(self, inquiry_id: str) -> InquiryView: ...


class OwnerSessionIssuer(Protocol):
    def create(self, password: str) -> str: ...


class DrawingUnderstanding(Protocol):
    def analyze(self, request: DrawingAnalysisRequest) -> DrawingAnalysisResult: ...


class TrialShadowResumer(Protocol):
    def resume_shadow_owner_review(
        self,
        *,
        conversation_id: str,
        decision_reference: str,
        approved_by: str,
    ) -> object | None: ...


class CommandContext(BaseModel):
    actor: Actor
    command_id: str


class VersionedCommandContext(CommandContext):
    expected_version: int


class ReceiveInquiryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_ref: str = Field(min_length=1)
    source_ref: str = Field(min_length=1)
    message: str = ""
    attachment_ids: list[str] = Field(default_factory=list)


class RequirementSetPayload(BaseModel):
    part_name_or_use: str | None = None
    material: str | None = None
    quantity: int | None = None
    process: str | None = None
    tolerance: str | None = None
    surface_treatment: str | None = None
    requested_delivery_date: str | None = None
    drawing_unit: str | None = None
    weight_unit: str | None = None
    thread_spec: str | None = None


class ConfirmRequirementsPayload(BaseModel):
    requirements: RequirementSetPayload
    missing_fields: list[str] = Field(default_factory=list)


class CreateQuoteDraftPayload(BaseModel):
    total_minor: int
    currency: str
    mode: QuoteMode
    pricing_rule_version: str


class QuoteVersionPayload(BaseModel):
    quote_version: int = Field(ge=1)


class ReviewPayload(QuoteVersionPayload):
    decision: ReviewDecision
    note: str = ""


class QuoteDeliveryPayload(QuoteVersionPayload):
    delivery_ref: str = Field(min_length=1)


class CustomerAcceptancePayload(QuoteVersionPayload):
    evidence_ref: str = Field(min_length=1)


class ProductionReleaseRevocationPayload(BaseModel):
    reason_code: str = Field(min_length=1)
    evidence_ref: str = Field(min_length=1)


class KnowledgeDecisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=1)
    action: CandidateDecisionAction
    payload: dict[str, object] | None = None
    conflict_record_id: str | None = None


class KnowledgeChunkDecisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1)
    action: KnowledgeChunkDecisionAction
    content: str | None = None


class KnowledgePublishPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[KnowledgeDecisionPayload]
    chunk_decisions: list[KnowledgeChunkDecisionPayload]
    factory_generic_confirmed: bool


class KnowledgeQuestionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)


class OwnerSessionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=512)


class TrialMessagePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = None
    body: str = Field(min_length=1, max_length=20_000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)


class TrialOwnerReplyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manufacturing_analysis_id: str = Field(min_length=1, max_length=200)
    expected_case_fingerprint: str = Field(min_length=1, max_length=128)
    body: str = Field(min_length=1, max_length=4_000)
    owner_confirmed: Literal[True]
    manufacturing_question_keys: list[str] = Field(
        default_factory=list,
        max_length=100,
    )


class TrialManufacturingWorkResolutionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_case_fingerprint: str = Field(min_length=1, max_length=128)
    work_item_keys: list[str] = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=4_000)


class DrawingAnalysisPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1)
    customer_ref: str = Field(min_length=1)
    inquiry_id: str | None = Field(default=None, min_length=1)
    inquiry_version: int | None = Field(default=None, ge=1)
    cloud_processing_allowed: bool = False


class DrawingPackageAttachmentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1)
    role: DrawingAttachmentRole


class DrawingAnalysisTaskPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_id: str = Field(min_length=1)
    package_version: int = Field(ge=1)
    customer_ref: str = Field(min_length=1)
    inquiry_id: str = Field(min_length=1)
    inquiry_version: int = Field(ge=1)
    declared_part_ref: str | None = Field(default=None, min_length=1)
    declared_revision: str | None = Field(default=None, min_length=1)
    cloud_processing_allowed: bool = True
    attachments: list[DrawingPackageAttachmentPayload] = Field(
        min_length=1,
        max_length=20,
    )


class TrialInquiryMutationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inquiry_id: str = Field(min_length=1)
    expected_version: int = Field(ge=1)


class TrialAcceptedDrawingReviewCandidatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=1, max_length=500)
    subject_ref: str | None = Field(default=None, min_length=1, max_length=200)
    subject_label: str | None = Field(default=None, min_length=1, max_length=200)


class TrialDrawingReviewDecisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1)
    expected_analysis_revision_id: str = Field(min_length=1)
    action: DrawingReviewDecisionAction
    candidate_id: str | None = Field(default=None, min_length=1)
    manual_value: str | None = Field(default=None, min_length=1, max_length=500)
    subject_ref: str | None = Field(default=None, min_length=1, max_length=200)
    accepted_candidates: list[TrialAcceptedDrawingReviewCandidatePayload] = Field(
        default_factory=list,
        max_length=MAX_ACCEPTED_DRAWING_REVIEW_CANDIDATES,
    )
    note: str = Field(default="", max_length=4000)


class TrialEvaluationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    verdict: EvaluationVerdict
    expected_action: TrialAgentAction | None = None
    expected_fields: tuple[str, ...] = ()
    expected_candidates: tuple[tuple[str, str], ...] = ()
    issue_tags: tuple[str, ...] = ()
    note: str = Field(default="", max_length=4000)


class TrialReplayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    mode: Literal["dry-run"] = "dry-run"
    target_version: Literal["current"] = "current"


class TrialManualQuotePayload(TrialInquiryMutationPayload):
    amount: str = Field(min_length=1, max_length=32)
    currency: str = Field(default="CNY", min_length=3, max_length=3)
    valid_days: int = Field(default=7, ge=1, le=365)
    note: str = Field(default="", max_length=4000)


class TrialOwnerDecisionPayload(TrialInquiryMutationPayload):
    note: str = Field(default="", max_length=4000)


class TrialDrawingReanalysisPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_analysis_revision_id: str = Field(min_length=1, max_length=200)


def create_app(
    module: InquiryModule | InquiryApplication | None = None,
    *,
    authenticator: ActorAuthenticator | None = None,
    file_archive: FileArchive | None = None,
    attachment_registry: AttachmentRegistry | None = None,
    drawing_understanding: DrawingUnderstanding | None = None,
    drawing_analysis_module: DrawingAnalysisModule | None = None,
    drawing_evidence_image_renderer: DrawingEvidenceImageRenderer | None = None,
    knowledge_module: KnowledgeDocumentModule | None = None,
    knowledge_worker: KnowledgeProcessingWorker | None = None,
    knowledge_search: KnowledgeSearchModule | None = None,
    owner_sessions: OwnerSessionIssuer | None = None,
    model_usage: TokenUsageModule | None = None,
    trial_workspace: TrialWorkspace | None = None,
    trial_owner_operations: TrialOwnerOperations | None = None,
    trial_shadow_resumer: TrialShadowResumer | None = None,
    trial_replay_runner: ReplayRunner | None = None,
    trial_inbound_policy: InboundMessagePolicy | None = None,
    trial_clock: Callable[[], datetime] | None = None,
    owner_actor_id: str | None = None,
    trial_owner_actor_id: str | None = None,
    cors_origins: tuple[str, ...] | None = None,
    readiness: Callable[[], bool] | None = None,
    part_summary_composer: PartSummaryComposer | None = None,
) -> FastAPI:
    owned_runtime: Runtime | None = None
    inquiry_module: InquiryApplication
    registry: AttachmentRegistry | None
    knowledge_documents: KnowledgeDocumentModule | None
    document_worker: KnowledgeProcessingWorker | None
    search: KnowledgeSearchModule | None
    required_owner_id: str | None
    usage_query: TokenUsageModule | None
    trial_space: TrialWorkspace | None
    owner_operations: TrialOwnerOperations | None
    shadow_resumer: TrialShadowResumer | None
    replay_runner: ReplayRunner | None
    trial_commands: TrialCommandService | None
    drawing_analyzer: DrawingUnderstanding | None
    package_analyzer: DrawingAnalysisModule | None
    evidence_image_renderer: DrawingEvidenceImageRenderer | None
    if (
        owner_actor_id is not None
        and trial_owner_actor_id is not None
        and owner_actor_id != trial_owner_actor_id
    ):
        raise ValueError("owner_actor_id and trial_owner_actor_id must match")
    configured_owner_id = owner_actor_id or trial_owner_actor_id
    if module is None:
        owned_runtime = build_runtime()
        inquiry_module = owned_runtime.inquiries
        actor_authenticator = authenticator or owned_runtime.authenticator
        archive = file_archive or owned_runtime.file_archive
        registry = attachment_registry or owned_runtime.attachment_registry
        drawing_analyzer = drawing_understanding or owned_runtime.drawing_understanding
        package_analyzer = drawing_analysis_module or owned_runtime.drawing_analysis
        knowledge_documents = knowledge_module or owned_runtime.knowledge_documents
        document_worker = knowledge_worker or owned_runtime.knowledge_worker
        search = knowledge_search or owned_runtime.knowledge_search
        session_issuer = owner_sessions or owned_runtime.owner_sessions
        usage_query = model_usage or owned_runtime.model_usage
        trial_space = trial_workspace or owned_runtime.trial_workspace
        owner_operations = (
            trial_owner_operations or owned_runtime.trial_owner_operations
        )
        shadow_resumer = trial_shadow_resumer or owned_runtime.trial_worker
        replay_runner = trial_replay_runner or owned_runtime.trial_replay_runner
        allowed_origins = (
            owned_runtime.settings.cors_origins if cors_origins is None else cors_origins
        )
        required_owner_id = configured_owner_id or owned_runtime.settings.owner_actor_id
        readiness_check = readiness or owned_runtime.readiness
    else:
        inquiry_module = module
        actor_authenticator = authenticator or RejectingAuthenticator()
        archive = file_archive
        registry = attachment_registry
        drawing_analyzer = drawing_understanding
        package_analyzer = drawing_analysis_module
        knowledge_documents = knowledge_module
        document_worker = knowledge_worker
        search = knowledge_search
        session_issuer = owner_sessions
        usage_query = model_usage
        trial_space = trial_workspace
        owner_operations = trial_owner_operations
        shadow_resumer = trial_shadow_resumer
        replay_runner = trial_replay_runner
        allowed_origins = () if cors_origins is None else cors_origins
        required_owner_id = configured_owner_id
        readiness_check = readiness or (lambda: True)
    evidence_image_renderer = drawing_evidence_image_renderer or (
        PdfiumDrawingEvidenceImageRenderer(files=archive)
        if archive is not None
        else None
    )
    inbound_policy = trial_inbound_policy or InboundMessagePolicy()
    command_clock = trial_clock or (lambda: datetime.now(UTC))
    trial_commands = (
        TrialCommandService(
            workspace=trial_space,
            inbound_policy=inbound_policy,
            clock=command_clock,
            attachment_registry=registry,
            owner_operations=owner_operations,
            replay_runner=replay_runner,
            drawing_analysis=package_analyzer,
            inquiries=inquiry_module,
        )
        if trial_space is not None
        else None
    )
    trial_presenter = (
        TrialPresenter(
            workspace=trial_space,
            inquiries=inquiry_module,
            clock=trial_clock,
            part_summary_composer=part_summary_composer,
        )
        if trial_space is not None
        else None
    )

    def resume_shadow_review(
        *,
        conversation_id: str,
        decision_reference: str,
        actor: Actor,
    ) -> None:
        if shadow_resumer is None:
            return
        try:
            shadow_resumer.resume_shadow_owner_review(
                conversation_id=conversation_id,
                decision_reference=decision_reference,
                approved_by=actor.id,
            )
        except Exception:
            LOGGER.warning(
                "Owner command succeeded but LangGraph shadow resume failed.",
                exc_info=True,
            )
    api = FastAPI(
        title="Factory RFQ API",
        version="0.1.0",
        description="Authoritative inquiry, quotation and review core.",
    )
    api.state.runtime = owned_runtime
    api.state.knowledge_worker = document_worker
    if allowed_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_origins),
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "If-Match",
                "X-Content-SHA256",
                "X-Customer-Ref",
            ],
            max_age=600,
        )

    def authenticated_actor(
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> Actor:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise _authentication_error()
        try:
            return actor_authenticator.authenticate(token)
        except (AuthenticationError, KeyError, LookupError, ValueError) as error:
            raise _authentication_error() from error

    def authenticated_command(
        command_id: Annotated[str, Header(alias="Idempotency-Key")],
        actor: Actor = Depends(authenticated_actor),
    ) -> CommandContext:
        if not command_id.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Idempotency-Key must not be empty.",
            )
        return CommandContext(actor=actor, command_id=command_id)

    def authenticated_owner_command(
        context: CommandContext = Depends(authenticated_command),
    ) -> CommandContext:
        if context.actor.role is not ActorRole.OWNER or (
            required_owner_id is not None
            and context.actor.id != required_owner_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Only the configured owner can use owner APIs.",
            )
        return context

    def authenticated_owner(
        actor: Actor = Depends(authenticated_actor),
    ) -> Actor:
        if actor.role is not ActorRole.OWNER or (
            required_owner_id is not None and actor.id != required_owner_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Only the configured owner can use owner APIs.",
            )
        return actor

    def versioned_command(
        if_match: Annotated[str, Header(alias="If-Match")],
        context: CommandContext = Depends(authenticated_command),
    ) -> VersionedCommandContext:
        normalized = if_match.strip().removeprefix("W/").strip('"')
        try:
            expected_version = int(normalized)
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="If-Match must contain an inquiry version.",
            ) from error
        if expected_version < 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="If-Match must contain a positive inquiry version.",
            )
        return VersionedCommandContext(
            actor=context.actor,
            command_id=context.command_id,
            expected_version=expected_version,
        )

    def execute_versioned(command: InquiryCommand, context: VersionedCommandContext) -> object:
        if isinstance(
            command,
            (
                ConfirmRequirements,
                CreateQuoteDraft,
                SubmitQuoteDraft,
                DecideQuoteReview,
                MarkFormalQuoteSent,
                RecordCustomerAcceptance,
                DecideProductionReview,
                RevokeProductionRelease,
            ),
        ):
            try:
                command_inquiry = inquiry_module.get(command.inquiry_id)
            except InquiryNotFound:
                command_inquiry = None
            if command_inquiry is not None and command_inquiry.source_ref.startswith("trial:"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "trial_inquiry_requires_trial_workflow",
                        "message": (
                            "Trial-managed inquiries must use the owner trial workflow "
                            "so drawing review and quote gates cannot be bypassed."
                        ),
                    },
                )
        result = inquiry_module.execute(
            command,
            actor=context.actor,
            command_id=context.command_id,
            expected_version=context.expected_version,
        )
        if isinstance(result, Rejected):
            raise _http_error(result)
        return jsonable_encoder(result.inquiry)

    @api.post(
        "/api/v1/attachments",
        status_code=status.HTTP_201_CREATED,
        tags=["attachments"],
    )
    def archive_attachment(
        declared_sha256: Annotated[str, Header(alias="X-Content-SHA256")],
        file: UploadFile = File(...),
        actor: Actor = Depends(authenticated_actor),
        declared_customer_ref: Annotated[str | None, Header(alias="X-Customer-Ref")] = None,
    ) -> object:
        if actor.role == ActorRole.AI:
            raise HTTPException(status_code=403, detail="AI cannot archive authoritative files.")
        if archive is None or registry is None:
            raise HTTPException(
                status_code=503,
                detail="File archive and attachment registry must both be configured.",
            )
        customer_ref = _attachment_target_customer(actor, declared_customer_ref)
        try:
            result = archive.archive(
                file.file,
                declared_sha256=declared_sha256,
                filename=file.filename or "unnamed",
                media_type=file.content_type or "application/octet-stream",
            )
        except ArchiveSizeLimitExceeded as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except InvalidArchiveRequest as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        except ScannerUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        registry.register(result, uploaded_by=actor, customer_ref=customer_ref)
        if result.status == ArchiveStatus.REJECTED:
            raise HTTPException(status_code=422, detail=jsonable_encoder(result))
        return jsonable_encoder(result)

    @api.post("/api/v1/drawing-analyses", tags=["drawings"])
    def analyze_drawing(
        payload: DrawingAnalysisPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if drawing_analyzer is None or registry is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing understanding and attachment registry must be configured.",
            )
        try:
            attachment = registry.resolve_accepted(
                (payload.attachment_id,),
                actor=context.actor,
                customer_ref=payload.customer_ref,
            )[0]
        except AttachmentForbidden as error:
            raise _attachment_error(error, status.HTTP_403_FORBIDDEN) from error
        except (AttachmentNotFound, AttachmentNotAccepted) as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        except AttachmentRegistrationConflict as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        result = drawing_analyzer.analyze(
            DrawingAnalysisRequest(
                attachment_id=attachment.id,
                filename=attachment.filename,
                media_type=attachment.media_type,
                size_bytes=attachment.size_bytes,
                sha256=attachment.sha256,
                storage_key=attachment.storage_key,
                inquiry_id=payload.inquiry_id,
                inquiry_version=payload.inquiry_version,
                cloud_processing_allowed=payload.cloud_processing_allowed,
            )
        )
        if (
            result.attachment_id != attachment.id
            or result.attachment_sha256 != attachment.sha256
        ):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Drawing analyzer returned a mismatched attachment identity.",
            )
        encoded = jsonable_encoder(result)
        encoded["requires_owner_review"] = result.requires_owner_review
        return encoded

    @api.post(
        "/api/v1/drawing-analysis-tasks",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["drawings"],
    )
    def create_drawing_analysis_task(
        payload: DrawingAnalysisTaskPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if package_analyzer is None or registry is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing analysis module and attachment registry must be configured.",
            )
        attachment_ids = tuple(item.attachment_id for item in payload.attachments)
        try:
            resolved = registry.resolve_accepted(
                attachment_ids,
                actor=context.actor,
                customer_ref=payload.customer_ref,
            )
        except AttachmentForbidden as error:
            raise _attachment_error(error, status.HTTP_403_FORBIDDEN) from error
        except (AttachmentNotFound, AttachmentNotAccepted) as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        except AttachmentRegistrationConflict as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        try:
            package = DrawingPackage(
                package_id=payload.package_id,
                package_version=payload.package_version,
                customer_ref=payload.customer_ref,
                inquiry_id=payload.inquiry_id,
                inquiry_version=payload.inquiry_version,
                declared_part_ref=payload.declared_part_ref,
                declared_revision=payload.declared_revision,
                cloud_processing_allowed=payload.cloud_processing_allowed,
                attachments=tuple(
                    DrawingPackageAttachment(
                        attachment_id=attachment.id,
                        role=manifest.role,
                        filename=attachment.filename,
                        media_type=attachment.media_type,
                        size_bytes=attachment.size_bytes,
                        sha256=attachment.sha256,
                        storage_key=attachment.storage_key,
                    )
                    for manifest, attachment in zip(
                        payload.attachments,
                        resolved,
                        strict=True,
                    )
                ),
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(package_analyzer.submit(package))

    @api.get("/api/v1/drawing-analysis-tasks/{task_id}", tags=["drawings"])
    def get_drawing_analysis_task(
        task_id: str,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if package_analyzer is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing analysis module is not configured.",
            )
        try:
            return jsonable_encoder(package_analyzer.get_receipt(task_id))
        except DrawingAnalysisTaskNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get(
        "/api/v1/drawing-analysis-tasks/{task_id}/summary",
        tags=["drawings"],
    )
    def get_drawing_analysis_summary(
        task_id: str,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if package_analyzer is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing analysis module is not configured.",
            )
        try:
            return jsonable_encoder(package_analyzer.get_summary(task_id))
        except DrawingAnalysisNotReady as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        except DrawingAnalysisTaskNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get("/api/v1/drawing-analysis-reports/{report_id}", tags=["drawings"])
    def get_drawing_analysis_report(
        report_id: str,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if package_analyzer is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing analysis module is not configured.",
            )
        try:
            return jsonable_encoder(package_analyzer.get_report_by_id(report_id))
        except DrawingAnalysisReportNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get("/health", tags=["system"])
    def health() -> object:
        if not readiness_check():
            raise HTTPException(status_code=503, detail="Service dependencies are not ready.")
        return {"status": "ok"}

    @api.post(
        "/api/v1/owner-sessions",
        status_code=status.HTTP_201_CREATED,
        tags=["sessions"],
    )
    def create_owner_session(payload: OwnerSessionPayload) -> object:
        if session_issuer is None:
            raise HTTPException(status_code=503, detail="Owner login is not configured.")
        try:
            token = session_issuer.create(payload.password)
        except AuthenticationError as error:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Owner credentials are invalid.",
            ) from error
        return {"access_token": token, "token_type": "bearer"}

    @api.post(
        "/api/v1/trial/messages",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["trial"],
    )
    def receive_trial_message(
        payload: TrialMessagePayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_commands is None or trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            conversation_id = trial_commands.receive_message(
                command_id=context.command_id,
                actor=context.actor,
                conversation_id=payload.conversation_id,
                body=payload.body,
                attachment_ids=tuple(payload.attachment_ids),
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Trial conversation not found.") from error
        except TrialConversationConflict as error:
            raise HTTPException(
                status_code=409,
                detail={"code": "conversation_conflict", "message": str(error)},
            ) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except AttachmentForbidden as error:
            raise _attachment_error(error, status.HTTP_403_FORBIDDEN) from error
        except (AttachmentNotFound, AttachmentNotAccepted) as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        except AttachmentRegistrationConflict as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post(
        "/api/v1/trial/conversations/{conversation_id}/owner-replies",
        tags=["trial"],
    )
    def send_trial_owner_reply(
        conversation_id: str,
        payload: TrialOwnerReplyPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_commands is None or trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            selected_conversation_id = trial_commands.send_owner_reply(
                command_id=context.command_id,
                actor=context.actor,
                conversation_id=conversation_id,
                manufacturing_analysis_id=payload.manufacturing_analysis_id,
                expected_case_fingerprint=payload.expected_case_fingerprint,
                body=payload.body,
                owner_confirmed=payload.owner_confirmed,
                manufacturing_question_keys=tuple(
                    payload.manufacturing_question_keys
                ),
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Trial conversation not found.") from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=selected_conversation_id)
        )

    @api.post(
        (
            "/api/v1/trial/manufacturing-analyses/{manufacturing_analysis_id}"
            "/work-items/resolve"
        ),
        tags=["trial"],
    )
    def resolve_trial_manufacturing_work(
        manufacturing_analysis_id: str,
        payload: TrialManufacturingWorkResolutionPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_commands is None or trial_presenter is None:
            raise HTTPException(
                status_code=503,
                detail="Trial workspace is not configured.",
            )
        try:
            conversation_id = trial_commands.resolve_manufacturing_work(
                command_id=context.command_id,
                actor=context.actor,
                manufacturing_analysis_id=manufacturing_analysis_id,
                expected_case_fingerprint=payload.expected_case_fingerprint,
                work_item_keys=tuple(payload.work_item_keys),
                note=payload.note,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Manufacturing analysis not found.",
            ) from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.get("/api/v1/trial/workspace", tags=["trial"])
    def get_trial_workspace(
        conversation_id: Annotated[str | None, Query()] = None,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            return jsonable_encoder(trial_presenter.snapshot(conversation_id=conversation_id))
        except KeyError as error:
            raise HTTPException(
                status_code=404, detail="Trial conversation not found."
            ) from error

    @api.post("/api/v1/trial/candidates/{candidate_id}/confirm", tags=["trial"])
    def confirm_trial_candidate(
        candidate_id: str,
        payload: TrialInquiryMutationPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(
                status_code=503,
                detail="Trial owner operations are not configured.",
            )
        try:
            conversation_id = trial_commands.confirm_candidate(
                inquiry_id=payload.inquiry_id,
                candidate_id=candidate_id,
                expected_version=payload.expected_version,
                command_id=context.command_id,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Trial candidate not found.") from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialCommandRejected as error:
            raise _trial_command_error(error) from error
        except (TrialFlowError, ValueError) as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post(
        "/api/v1/trial/drawing-reviews/{review_item_id}/decisions",
        tags=["trial"],
    )
    def decide_trial_drawing_review(
        review_item_id: str,
        payload: TrialDrawingReviewDecisionPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            conversation_id = trial_commands.decide_drawing_review(
                command_id=context.command_id,
                actor=context.actor,
                message_id=payload.message_id,
                expected_analysis_revision_id=(
                    payload.expected_analysis_revision_id
                ),
                review_item_id=review_item_id,
                action=payload.action,
                candidate_id=payload.candidate_id,
                manual_value=payload.manual_value,
                subject_ref=payload.subject_ref,
                accepted_candidates=tuple(
                    AcceptedDrawingReviewCandidate(
                        candidate_id=item.candidate_id,
                        subject_ref=item.subject_ref,
                        subject_label=item.subject_label,
                    )
                    for item in payload.accepted_candidates
                ),
                note=payload.note,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Drawing review item or message not found.",
            ) from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except TrialDrawingAnalysisRevisionStale as error:
            raise HTTPException(
                status_code=409,
                detail="图纸分析结果已更新，请刷新页面后重新确认。",
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        resume_shadow_review(
            conversation_id=conversation_id,
            decision_reference=f"drawing-review-command:{context.command_id}",
            actor=context.actor,
        )
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.get(
        "/api/v1/trial/drawing-messages/{message_id}/revisions/{revision_id}",
        tags=["trial"],
    )
    def get_trial_drawing_revision(
        message_id: str,
        revision_id: str,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            revision = trial_presenter.drawing_revision(
                message_id=message_id,
                revision_id=revision_id,
            )
        except (KeyError, StopIteration, ValueError) as error:
            raise HTTPException(
                status_code=404,
                detail="Drawing analysis revision was not found.",
            ) from error
        return jsonable_encoder(revision)

    @api.get(
        (
            "/api/v1/trial/drawing-messages/{message_id}/revisions/"
            "{revision_id}/evidence-image"
        ),
        tags=["trial"],
    )
    def get_trial_drawing_evidence_image(
        message_id: str,
        revision_id: str,
        evidence_ref: Annotated[str, Query(min_length=1, max_length=1000)],
        mode: Annotated[DrawingEvidenceImageMode, Query()] = (
            DrawingEvidenceImageMode.CROP
        ),
        actor: Actor = Depends(authenticated_owner),
    ) -> Response:
        del actor
        if trial_space is None or evidence_image_renderer is None:
            raise HTTPException(
                status_code=503,
                detail="Drawing evidence image rendering is not configured.",
            )
        try:
            source = trial_space.drawing_evidence_source(
                message_id,
                revision_id,
                evidence_ref,
            )
        except (KeyError, ValueError) as error:
            raise HTTPException(
                status_code=404,
                detail="Drawing evidence was not found on the requested revision.",
            ) from error
        try:
            rendered = evidence_image_renderer.render(
                source.attachment,
                DrawingEvidenceImageRegion(
                    attachment_id=source.evidence.attachment_id,
                    attachment_sha256=source.evidence.attachment_sha256,
                    page=source.evidence.page,
                    normalized_bbox=source.evidence.normalized_bbox,
                ),
                mode=mode,
            )
        except DrawingEvidenceImageLimitExceeded as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except DrawingEvidenceImageUnavailable as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
        except DrawingEvidenceImageIntegrityError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        except DrawingEvidenceImageError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return Response(
            content=rendered,
            media_type="image/png",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @api.post(
        "/api/v1/trial/drawing-messages/{message_id}/reanalysis",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["trial"],
    )
    def request_trial_drawing_reanalysis(
        message_id: str,
        payload: TrialDrawingReanalysisPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            conversation_id = trial_commands.request_drawing_reanalysis(
                command_id=context.command_id,
                message_id=message_id,
                expected_analysis_revision_id=(
                    payload.expected_analysis_revision_id
                ),
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Drawing message not found.",
            ) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except TrialDrawingAnalysisRevisionStale as error:
            raise HTTPException(
                status_code=409,
                detail="图纸分析版本已更新，请刷新后重试。",
            ) from error
        except (TrialConversationConflict, TrialFlowError) as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post("/api/v1/trial/evaluations", tags=["trial"])
    def evaluate_trial_response(
        payload: TrialEvaluationPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_commands is None or trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial workspace is not configured.")
        try:
            conversation_id = trial_commands.evaluate_response(
                run_id=payload.run_id,
                command_id=context.command_id,
                verdict=payload.verdict,
                expected_action=payload.expected_action,
                expected_fields=payload.expected_fields,
                expected_candidates=payload.expected_candidates,
                issue_tags=payload.issue_tags,
                note=payload.note,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Completed Agent response not found.",
            ) from error
        except TrialIdempotencyConflict as error:
            raise _trial_idempotency_conflict() from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post("/api/v1/trial/replays", tags=["trial"])
    def replay_trial_response(
        payload: TrialReplayPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        del context
        if trial_commands is None or trial_presenter is None:
            raise HTTPException(status_code=503, detail="Trial replay is not configured.")
        try:
            result = trial_commands.replay_response(
                run_id=payload.run_id,
                target_version=payload.target_version,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Completed Agent response not found.",
            ) from error
        except TrialReplayRequiresEvaluation as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            {
                "snapshot": trial_presenter.snapshot(
                    conversation_id=result.conversation_id
                ),
                "comparison": result.comparison,
            }
        )

    @api.post("/api/v1/trial/quotes/manual", tags=["trial"])
    def submit_trial_manual_quote(
        payload: TrialManualQuotePayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(
                status_code=503,
                detail="Trial owner operations are not configured.",
            )
        try:
            conversation_id = trial_commands.submit_manual_quote(
                inquiry_id=payload.inquiry_id,
                amount=payload.amount,
                currency=payload.currency,
                valid_days=payload.valid_days,
                note=payload.note,
                expected_version=payload.expected_version,
                command_id=context.command_id,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Trial inquiry not found.") from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialCommandRejected as error:
            raise _trial_command_error(error) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
        except TrialFlowError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        resume_shadow_review(
            conversation_id=conversation_id,
            decision_reference=f"manual-quote-command:{context.command_id}",
            actor=context.actor,
        )
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post("/api/v1/trial/quote-reviews/{task_id}/approve", tags=["trial"])
    def approve_trial_quote(
        task_id: str,
        payload: TrialOwnerDecisionPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(
                status_code=503,
                detail="Trial owner operations are not configured.",
            )
        try:
            conversation_id = trial_commands.approve_quote(
                inquiry_id=payload.inquiry_id,
                task_id=task_id,
                expected_version=payload.expected_version,
                command_id=context.command_id,
                note=payload.note,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Open quote review task not found.",
            ) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialCommandRejected as error:
            raise _trial_command_error(error) from error
        except TrialFlowError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        resume_shadow_review(
            conversation_id=conversation_id,
            decision_reference=f"quote-review-command:{context.command_id}",
            actor=context.actor,
        )
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post(
        "/api/v1/trial/customer-acceptances/{task_id}/confirm",
        tags=["trial"],
    )
    def confirm_trial_customer_acceptance(
        task_id: str,
        payload: TrialInquiryMutationPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(
                status_code=503,
                detail="Trial owner operations are not configured.",
            )
        try:
            conversation_id = trial_commands.confirm_customer_acceptance(
                inquiry_id=payload.inquiry_id,
                task_id=task_id,
                expected_version=payload.expected_version,
                command_id=context.command_id,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Open customer acceptance task not found.",
            ) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialCommandRejected as error:
            raise _trial_command_error(error) from error
        except TrialFlowError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.post(
        "/api/v1/trial/production-reviews/{task_id}/approve",
        tags=["trial"],
    )
    def approve_trial_production(
        task_id: str,
        payload: TrialOwnerDecisionPayload,
        context: CommandContext = Depends(authenticated_owner_command),
    ) -> object:
        if trial_presenter is None or trial_commands is None:
            raise HTTPException(
                status_code=503,
                detail="Trial owner operations are not configured.",
            )
        try:
            conversation_id = trial_commands.approve_production(
                inquiry_id=payload.inquiry_id,
                task_id=task_id,
                expected_version=payload.expected_version,
                command_id=context.command_id,
                note=payload.note,
            )
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Open production review task not found.",
            ) from error
        except TrialFeatureUnavailable as error:
            raise _trial_feature_error(error) from error
        except TrialCommandRejected as error:
            raise _trial_command_error(error) from error
        except TrialFlowError as error:
            raise HTTPException(status_code=409, detail=_trial_value_error_detail(error)) from error
        return jsonable_encoder(
            trial_presenter.snapshot(conversation_id=conversation_id)
        )

    @api.get("/api/v1/owner/model-usage", tags=["owner"])
    def get_owner_model_usage(
        days: Annotated[int, Query(ge=1, le=90)] = 7,
        actor: Actor = Depends(authenticated_owner),
    ) -> object:
        del actor
        if usage_query is None:
            raise HTTPException(status_code=503, detail="Model usage accounting is not configured.")
        return jsonable_encoder(usage_query.summary(days=days))

    @api.get("/api/v1/knowledge/documents", tags=["knowledge"])
    def list_knowledge_documents() -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        return jsonable_encoder(knowledge_documents.list_documents())

    @api.post(
        "/api/v1/knowledge/documents",
        status_code=status.HTTP_201_CREATED,
        tags=["knowledge"],
    )
    def upload_knowledge_document(
        category: Annotated[KnowledgeCategory, Form()],
        title: Annotated[str, Form(min_length=1, max_length=512)],
        file: UploadFile = File(...),
        notes: Annotated[str, Form(max_length=4000)] = "",
        cloud_ai_allowed: Annotated[bool, Form()] = True,
    ) -> object:
        if archive is None or knowledge_documents is None:
            raise HTTPException(
                status_code=503,
                detail="Knowledge file archive and document module must be configured.",
            )
        archived = _archive_knowledge_upload(archive, file)
        try:
            document = knowledge_documents.submit(
                file=archived,
                category=category,
                title=title,
                notes=notes,
                cloud_ai_allowed=cloud_ai_allowed,
            )
        except DuplicateKnowledgeFile as error:
            raise _knowledge_error(error, status.HTTP_409_CONFLICT) from error
        return jsonable_encoder(document)

    @api.post(
        "/api/v1/knowledge/documents/{document_id}/versions",
        status_code=status.HTTP_201_CREATED,
        tags=["knowledge"],
    )
    def upload_knowledge_version(
        document_id: str,
        file: UploadFile = File(...),
        notes: Annotated[str | None, Form(max_length=4000)] = None,
        cloud_ai_allowed: Annotated[bool, Form()] = True,
    ) -> object:
        if archive is None or knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        archived = _archive_knowledge_upload(archive, file)
        try:
            document = knowledge_documents.add_version(
                document_id,
                file=archived,
                notes=notes,
                cloud_ai_allowed=cloud_ai_allowed,
            )
        except DuplicateKnowledgeFile as error:
            raise _knowledge_error(error, status.HTTP_409_CONFLICT) from error
        except InvalidKnowledgeTransition as error:
            raise _knowledge_error(error, status.HTTP_404_NOT_FOUND) from error
        return jsonable_encoder(document)

    @api.get("/api/v1/knowledge/documents/{document_id}", tags=["knowledge"])
    def get_knowledge_document(document_id: str) -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        try:
            return jsonable_encoder(knowledge_documents.get(document_id))
        except KnowledgeDocumentNotFound as error:
            raise _knowledge_error(error, status.HTTP_404_NOT_FOUND) from error

    @api.get("/api/v1/knowledge/documents/{document_id}/review", tags=["knowledge"])
    def review_knowledge_document(document_id: str) -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        try:
            return jsonable_encoder(knowledge_documents.review(document_id))
        except KnowledgeDocumentNotFound as error:
            raise _knowledge_error(error, status.HTTP_404_NOT_FOUND) from error

    @api.post("/api/v1/knowledge/documents/{document_id}/publish", tags=["knowledge"])
    def publish_knowledge_document(
        document_id: str,
        payload: KnowledgePublishPayload,
    ) -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        decisions = tuple(
            CandidateDecision(
                candidate_id=item.candidate_id,
                action=item.action,
                payload=item.payload,
                conflict_record_id=item.conflict_record_id,
            )
            for item in payload.decisions
        )
        chunk_decisions = tuple(
            KnowledgeChunkDecision(
                chunk_id=item.chunk_id,
                action=item.action,
                content=item.content,
            )
            for item in payload.chunk_decisions
        )
        try:
            return jsonable_encoder(
                knowledge_documents.publish(
                    document_id,
                    decisions=decisions,
                    chunk_decisions=chunk_decisions,
                    factory_generic_confirmed=payload.factory_generic_confirmed,
                )
            )
        except (
            IncompleteKnowledgeReview,
            InvalidKnowledgeTransition,
            UnresolvedStructuredConflict,
            ValueError,
        ) as error:
            raise _knowledge_error(error, status.HTTP_409_CONFLICT) from error

    @api.post("/api/v1/knowledge/documents/{document_id}/retry", tags=["knowledge"])
    def retry_knowledge_document(document_id: str) -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        try:
            return jsonable_encoder(knowledge_documents.retry(document_id))
        except InvalidKnowledgeTransition as error:
            raise _knowledge_error(error, status.HTTP_409_CONFLICT) from error

    @api.post("/api/v1/knowledge/documents/{document_id}/deactivate", tags=["knowledge"])
    def deactivate_knowledge_document(document_id: str) -> object:
        if knowledge_documents is None:
            raise HTTPException(status_code=503, detail="Knowledge service is not configured.")
        try:
            return jsonable_encoder(knowledge_documents.deactivate(document_id))
        except InvalidKnowledgeTransition as error:
            raise _knowledge_error(error, status.HTTP_409_CONFLICT) from error

    @api.post("/api/v1/knowledge/answers/preview", tags=["knowledge"])
    def preview_knowledge_answer(payload: KnowledgeQuestionPayload) -> object:
        if search is None:
            raise HTTPException(
                status_code=503,
                detail="Knowledge answer preview is not configured.",
            )
        return jsonable_encoder(search.answer(payload.question))

    @api.post("/api/v1/inquiries", status_code=status.HTTP_201_CREATED, tags=["inquiries"])
    def receive_inquiry(
        payload: ReceiveInquiryPayload,
        context: CommandContext = Depends(authenticated_command),
    ) -> object:
        if payload.attachment_ids and registry is None:
            raise HTTPException(status_code=503, detail="Attachment registry is not configured.")
        try:
            attachments = (
                registry.resolve_accepted(
                    tuple(payload.attachment_ids),
                    actor=context.actor,
                    customer_ref=payload.customer_ref,
                )
                if registry is not None
                else ()
            )
        except AttachmentForbidden as error:
            raise _attachment_error(error, status.HTTP_403_FORBIDDEN) from error
        except (AttachmentNotFound, AttachmentNotAccepted) as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        except AttachmentRegistrationConflict as error:
            raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error
        result = inquiry_module.execute(
            ReceiveInquiry(
                customer_ref=payload.customer_ref,
                source_ref=payload.source_ref,
                message=payload.message,
                attachments=attachments,
            ),
            actor=context.actor,
            command_id=context.command_id,
        )
        if isinstance(result, Rejected):
            raise _http_error(result)
        return jsonable_encoder(result.inquiry)

    @api.get("/api/v1/inquiries/{inquiry_id}", tags=["inquiries"])
    def get_inquiry(
        inquiry_id: str,
        actor: Actor = Depends(authenticated_actor),
    ) -> object:
        try:
            inquiry = inquiry_module.get(inquiry_id)
        except InquiryNotFound as error:
            raise HTTPException(status_code=404, detail="Inquiry not found.") from error
        if actor.role == ActorRole.CUSTOMER and actor.id != inquiry.customer_ref:
            raise HTTPException(status_code=403, detail="Actor cannot read this inquiry.")
        if actor.role == ActorRole.AI:
            raise HTTPException(
                status_code=403,
                detail="Actor cannot read authoritative inquiries.",
            )
        return jsonable_encoder(inquiry)

    @api.post("/api/v1/inquiries/{inquiry_id}/requirements", tags=["inquiries"])
    def confirm_requirements(
        inquiry_id: str,
        payload: ConfirmRequirementsPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            ConfirmRequirements(
                inquiry_id=inquiry_id,
                requirements=RequirementSet(**payload.requirements.model_dump()),
                missing_fields=tuple(payload.missing_fields),
            ),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/risk-assessments", tags=["inquiries"])
    def assess_risk(
        inquiry_id: str,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(AssessRisk(inquiry_id=inquiry_id), context)

    @api.post("/api/v1/inquiries/{inquiry_id}/quote-drafts", tags=["quotes"])
    def create_quote_draft(
        inquiry_id: str,
        payload: CreateQuoteDraftPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            CreateQuoteDraft(
                inquiry_id=inquiry_id,
                total_minor=payload.total_minor,
                currency=payload.currency,
                mode=payload.mode,
                pricing_rule_version=payload.pricing_rule_version,
            ),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/quote-submissions", tags=["quotes"])
    def submit_quote_draft(
        inquiry_id: str,
        payload: QuoteVersionPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            SubmitQuoteDraft(inquiry_id=inquiry_id, quote_version=payload.quote_version),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/quote-reviews", tags=["reviews"])
    def decide_quote_review(
        inquiry_id: str,
        payload: ReviewPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            DecideQuoteReview(
                inquiry_id=inquiry_id,
                quote_version=payload.quote_version,
                decision=payload.decision,
                note=payload.note,
            ),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/quote-deliveries", tags=["quotes"])
    def mark_formal_quote_sent(
        inquiry_id: str,
        payload: QuoteDeliveryPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            MarkFormalQuoteSent(
                inquiry_id=inquiry_id,
                quote_version=payload.quote_version,
                delivery_ref=payload.delivery_ref,
            ),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/customer-acceptances", tags=["quotes"])
    def record_customer_acceptance(
        inquiry_id: str,
        payload: CustomerAcceptancePayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            RecordCustomerAcceptance(
                inquiry_id=inquiry_id,
                quote_version=payload.quote_version,
                evidence_ref=payload.evidence_ref,
            ),
            context,
        )

    @api.post("/api/v1/inquiries/{inquiry_id}/production-reviews", tags=["reviews"])
    def decide_production_review(
        inquiry_id: str,
        payload: ReviewPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            DecideProductionReview(
                inquiry_id=inquiry_id,
                quote_version=payload.quote_version,
                decision=payload.decision,
                note=payload.note,
            ),
            context,
        )

    @api.post(
        "/api/v1/inquiries/{inquiry_id}/production-release-revocations",
        tags=["reviews"],
    )
    def revoke_production_release(
        inquiry_id: str,
        payload: ProductionReleaseRevocationPayload,
        context: VersionedCommandContext = Depends(versioned_command),
    ) -> object:
        return execute_versioned(
            RevokeProductionRelease(
                inquiry_id=inquiry_id,
                reason_code=payload.reason_code,
                evidence_ref=payload.evidence_ref,
            ),
            context,
        )

    return api


def _authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="A valid bearer token is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _attachment_target_customer(actor: Actor, declared_customer_ref: str | None) -> str:
    try:
        return resolve_upload_customer_ref(actor, declared_customer_ref)
    except AttachmentForbidden as error:
        raise _attachment_error(error, status.HTTP_403_FORBIDDEN) from error
    except AttachmentTargetRequired as error:
        raise _attachment_error(error, status.HTTP_422_UNPROCESSABLE_CONTENT) from error


def _attachment_error(error: Exception, status_code: int) -> HTTPException:
    code = getattr(error, "code", "attachment_registry_error")
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": str(error)},
    )


def _http_error(result: Rejected) -> HTTPException:
    status_by_code = {
        "actor_forbidden": status.HTTP_403_FORBIDDEN,
        "inquiry_not_found": status.HTTP_404_NOT_FOUND,
        "stale_version": status.HTTP_409_CONFLICT,
        "command_id_conflict": status.HTTP_409_CONFLICT,
        "invalid_transition": status.HTTP_409_CONFLICT,
    }
    return HTTPException(
        status_code=status_by_code.get(result.error.code, status.HTTP_422_UNPROCESSABLE_CONTENT),
        detail={"code": result.error.code, "message": result.error.message},
    )


_TRIAL_VALUE_ERROR_DETAILS = {
    "manufacturing analysis is stale; refresh before quoting": (
        "报价信息已过期，系统正在重新核算，请稍后刷新重试。"
    ),
    "manufacturing analysis inquiry inputs are stale; refresh before quoting": (
        "询单信息已更新，系统正在重新核算，请稍后刷新重试。"
    ),
    "manufacturing analysis inquiry version is stale; refresh before quoting": (
        "询单信息已更新，系统正在重新核算，请稍后刷新重试。"
    ),
    "manufacturing analysis is recomputing; wait before quoting": (
        "报价信息正在重新核算，请稍候片刻再试。"
    ),
    "drawing analysis is pending; wait before quoting": (
        "图纸解析尚未完成，请等待解析结束后再报价。"
    ),
    "manufacturing refresh requires a customer message": (
        "还没有可核算的客户询盘，请先发送询盘。"
    ),
}


def _trial_value_error_detail(error: Exception) -> str:
    return _TRIAL_VALUE_ERROR_DETAILS.get(str(error), str(error))


def _trial_command_error(error: TrialCommandRejected) -> HTTPException:
    status_by_code = {
        "inquiry_not_found": status.HTTP_404_NOT_FOUND,
        "stale_version": status.HTTP_409_CONFLICT,
        "command_id_conflict": status.HTTP_409_CONFLICT,
        "invalid_transition": status.HTTP_409_CONFLICT,
        "actor_forbidden": status.HTTP_403_FORBIDDEN,
    }
    return HTTPException(
        status_code=status_by_code.get(error.code, status.HTTP_422_UNPROCESSABLE_CONTENT),
        detail={"code": error.code, "message": "Trial command was rejected."},
    )


def _trial_idempotency_conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "idempotency_conflict",
            "message": "Idempotency-Key was already used with a different message.",
        },
    )


def _trial_feature_error(error: TrialFeatureUnavailable) -> HTTPException:
    detail_by_feature = {
        "attachments": "Attachment registry is required for trial drawing messages.",
        "owner_operations": "Trial owner operations are not configured.",
        "replay": "Trial replay is not configured.",
    }
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail_by_feature.get(error.feature, "Trial service is not configured."),
    )


def _archive_knowledge_upload(archive: FileArchive, file: UploadFile) -> ArchivedKnowledgeFile:
    digest = sha256()
    while chunk := file.file.read(1024 * 1024):
        digest.update(chunk)
    file.file.seek(0)
    try:
        result = archive.archive(
            file.file,
            declared_sha256=digest.hexdigest(),
            filename=file.filename or "unnamed",
            media_type=file.content_type or "application/octet-stream",
        )
    except ArchiveSizeLimitExceeded as error:
        raise HTTPException(status_code=413, detail=str(error)) from error
    except InvalidArchiveRequest as error:
        raise HTTPException(status_code=422, detail=_trial_value_error_detail(error)) from error
    except ScannerUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if result.status is ArchiveStatus.REJECTED:
        raise HTTPException(status_code=422, detail=jsonable_encoder(result))
    return ArchivedKnowledgeFile(
        filename=result.filename,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        sha256=result.sha256,
        storage_key=result.storage_key,
    )


def _knowledge_error(error: Exception, status_code: int) -> HTTPException:
    detail: dict[str, object] = {
        "code": type(error).__name__,
        "message": str(error),
    }
    current_conflict_record_id = getattr(error, "current_conflict_record_id", None)
    if current_conflict_record_id is not None:
        detail["current_conflict_record_id"] = current_conflict_record_id
    candidate_id = getattr(error, "candidate_id", None)
    if candidate_id is not None:
        detail["candidate_id"] = candidate_id
    return HTTPException(
        status_code=status_code,
        detail=detail,
    )


app = create_app()

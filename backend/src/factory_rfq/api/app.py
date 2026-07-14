from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import Annotated, Protocol

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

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
    material: str | None = None
    quantity: int | None = None
    process: str | None = None
    tolerance: str | None = None
    requested_delivery_date: str | None = None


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


def create_app(
    module: InquiryModule | InquiryApplication | None = None,
    *,
    authenticator: ActorAuthenticator | None = None,
    file_archive: FileArchive | None = None,
    attachment_registry: AttachmentRegistry | None = None,
    knowledge_module: KnowledgeDocumentModule | None = None,
    knowledge_worker: KnowledgeProcessingWorker | None = None,
    knowledge_search: KnowledgeSearchModule | None = None,
    readiness: Callable[[], bool] | None = None,
) -> FastAPI:
    owned_runtime: Runtime | None = None
    inquiry_module: InquiryApplication
    registry: AttachmentRegistry | None
    knowledge_documents: KnowledgeDocumentModule | None
    document_worker: KnowledgeProcessingWorker | None
    search: KnowledgeSearchModule | None
    if module is None:
        owned_runtime = build_runtime()
        inquiry_module = owned_runtime.inquiries
        actor_authenticator = authenticator or owned_runtime.authenticator
        archive = file_archive or owned_runtime.file_archive
        registry = attachment_registry or owned_runtime.attachment_registry
        knowledge_documents = knowledge_module or owned_runtime.knowledge_documents
        document_worker = knowledge_worker or owned_runtime.knowledge_worker
        search = knowledge_search or owned_runtime.knowledge_search
        readiness_check = readiness or owned_runtime.readiness
    else:
        inquiry_module = module
        actor_authenticator = authenticator or RejectingAuthenticator()
        archive = file_archive
        registry = attachment_registry
        knowledge_documents = knowledge_module
        document_worker = knowledge_worker
        search = knowledge_search
        readiness_check = readiness or (lambda: True)
    api = FastAPI(
        title="Factory RFQ API",
        version="0.1.0",
        description="Authoritative inquiry, quotation and review core.",
    )
    api.state.runtime = owned_runtime
    api.state.knowledge_worker = document_worker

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
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ScannerUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        registry.register(result, uploaded_by=actor, customer_ref=customer_ref)
        if result.status == ArchiveStatus.REJECTED:
            raise HTTPException(status_code=422, detail=jsonable_encoder(result))
        return jsonable_encoder(result)

    @api.get("/health", tags=["system"])
    def health() -> object:
        if not readiness_check():
            raise HTTPException(status_code=503, detail="Service dependencies are not ready.")
        return {"status": "ok"}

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
        raise HTTPException(status_code=422, detail=str(error)) from error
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
    return HTTPException(
        status_code=status_code,
        detail=detail,
    )


app = create_app()

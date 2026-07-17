from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field

from factory_rfq.agent.contracts import ConversationApplication
from factory_rfq.bootstrap import ConfigurationError, Runtime, build_runtime
from factory_rfq.drawing.analysis_module import DrawingAttachmentRole
from factory_rfq.files import ClamAVScanner, Scanner, WindowsDefenderScanner

from .drawing import DemoDrawingAnalyzer, DemoUploadError
from .service import (
    DemoConversationService,
    DemoLimitExceeded,
    DemoLimits,
    DemoSessionError,
    DemoSessionUnauthorized,
)
from .trial_channel import DemoChannelConflict, DemoChannelError, WorkspaceDemoChannel


class DemoMessagePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=20_000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=3)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=200)
    drawing_analysis_id: str | None = Field(default=None, min_length=1, max_length=200)


class DemoDrawingAttachmentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1, max_length=200)
    role: DrawingAttachmentRole


class DemoDrawingAnalysisPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_analysis_id: str = Field(min_length=1, max_length=200)
    attachments: list[DemoDrawingAttachmentPayload] = Field(
        min_length=1,
        max_length=3,
    )


class DemoFeedbackPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    verdict: Literal["correct", "partial", "incorrect"]
    note: str = Field(default="", max_length=1_000)


def create_demo_app(
    *,
    agent: ConversationApplication | None = None,
    trial_channel: WorkspaceDemoChannel | None = None,
    data_dir: Path | None = None,
    clock: Callable[[], datetime] | None = None,
    limits: DemoLimits | None = None,
    drawing_analyzer: DemoDrawingAnalyzer | None = None,
    scanner: Scanner | None = None,
    trust_proxy_headers: bool = False,
) -> FastAPI:
    runtime: Runtime | None = None
    if agent is None and trial_channel is None:
        runtime = build_runtime()
        if not (
            runtime.settings.drawing_vision_api_key.strip()
            and runtime.settings.drawing_vision_model.strip()
        ):
            runtime.close()
            raise ConfigurationError(
                "The standalone demo requires an external drawing vision API."
            )
        provider_call_cap = (
            runtime.settings.drawing_vision_max_provider_calls_per_task
        )
        if limits is None:
            limits = DemoLimits(
                max_drawing_vision_provider_calls_per_task=provider_call_cap,
                max_drawing_vision_provider_calls_per_day=max(
                    1_000,
                    provider_call_cap,
                ),
            )
        elif limits.max_drawing_vision_provider_calls_per_task < provider_call_cap:
            runtime.close()
            raise ConfigurationError(
                "Demo vision cost reservation cannot be lower than the processor call cap."
            )
        trial_channel = WorkspaceDemoChannel(
            workspace=runtime.trial_workspace,
            clock=clock or (lambda: datetime.now(UTC)),
            file_archive=runtime.file_archive,
            attachment_registry=runtime.attachment_registry,
            drawing_analysis=runtime.drawing_analysis,
        )
    service = DemoConversationService(
        agent=agent,
        trial_channel=trial_channel,
        clock=clock,
        limits=limits,
        data_dir=data_dir,
        drawing_analyzer=drawing_analyzer,
        scanner=scanner or _default_scanner(),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop_cleanup = asyncio.Event()

        async def cleanup_loop() -> None:
            while not stop_cleanup.is_set():
                try:
                    await asyncio.wait_for(stop_cleanup.wait(), timeout=1)
                except TimeoutError:
                    service.cleanup_expired()

        cleanup_task = asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            stop_cleanup.set()
            await cleanup_task
            if runtime is not None:
                runtime.close()

    app = FastAPI(
        title="Factory RFQ Customer Demo API",
        version="0.1.0",
        description="Anonymous test inquiries queued into the shared observable RFQ worker.",
        lifespan=lifespan,
    )
    app.state.demo_service = service
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Content-SHA256"],
        max_age=600,
    )

    def session_token(
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> str:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="Demo session is required.")
        return token

    @app.post(
        "/api/v1/demo/sessions",
        status_code=status.HTTP_201_CREATED,
        tags=["demo"],
    )
    def create_session(request: Request) -> object:
        return _call(
            lambda: service.create_session(
                source_key=_source_key(request, trust_proxy_headers=trust_proxy_headers)
            )
        )

    @app.get("/api/v1/demo/session", tags=["demo"])
    def get_session(token: str = Depends(session_token)) -> object:
        return _call(lambda: service.snapshot(token))

    @app.delete("/api/v1/demo/session", status_code=204, tags=["demo"])
    def delete_session(token: str = Depends(session_token)) -> None:
        _call(lambda: service.delete_session(token))

    @app.post("/api/v1/demo/messages", tags=["demo"])
    def send_message(
        payload: DemoMessagePayload,
        request: Request,
        response: Response,
        token: str = Depends(session_token),
    ) -> object:
        snapshot = _call(
            lambda: service.send_message(
                token,
                body=payload.body,
                attachment_ids=tuple(payload.attachment_ids),
                source_key=_source_key(request, trust_proxy_headers=trust_proxy_headers),
                client_message_id=payload.client_message_id,
                drawing_analysis_id=payload.drawing_analysis_id,
            )
        )
        if isinstance(snapshot, dict) and snapshot.get("processing_status") in {
            "pending",
            "running",
        }:
            response.status_code = status.HTTP_202_ACCEPTED
        return snapshot

    @app.post(
        "/api/v1/demo/attachments",
        status_code=status.HTTP_201_CREATED,
        tags=["demo"],
    )
    async def upload_attachment(
        file: Annotated[UploadFile, File()],
        declared_sha256: Annotated[str, Header(alias="X-Content-SHA256")],
        token: str = Depends(session_token),
    ) -> object:
        content = await file.read(service.max_file_bytes + 1)
        return _call(
            lambda: service.upload_attachment(
                token,
                filename=file.filename or "drawing.bin",
                media_type=file.content_type or "application/octet-stream",
                content=content,
                declared_sha256=declared_sha256,
            )
        )

    @app.delete(
        "/api/v1/demo/attachments/{attachment_id}",
        status_code=204,
        tags=["demo"],
    )
    def delete_attachment(
        attachment_id: str,
        token: str = Depends(session_token),
    ) -> None:
        _call(lambda: service.delete_attachment(token, attachment_id=attachment_id))

    @app.post(
        "/api/v1/demo/drawing-analyses",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["demo"],
    )
    def start_drawing_analysis(
        payload: DemoDrawingAnalysisPayload,
        request: Request,
        response: Response,
        token: str = Depends(session_token),
    ) -> object:
        result = _call(
            lambda: service.start_drawing_analysis(
                token,
                client_analysis_id=payload.client_analysis_id,
                attachments=tuple(
                    (item.attachment_id, item.role) for item in payload.attachments
                ),
                source_key=_source_key(
                    request,
                    trust_proxy_headers=trust_proxy_headers,
                ),
            )
        )
        if isinstance(result, dict) and result.get("status") in {"succeeded", "failed"}:
            response.status_code = status.HTTP_200_OK
        return result

    @app.get("/api/v1/demo/drawing-analyses/{analysis_id}", tags=["demo"])
    def get_drawing_analysis(
        analysis_id: str,
        response: Response,
        token: str = Depends(session_token),
    ) -> object:
        result = _call(
            lambda: service.drawing_analysis(token, analysis_id=analysis_id)
        )
        if isinstance(result, dict) and result.get("status") in {"queued", "running"}:
            response.status_code = status.HTTP_202_ACCEPTED
        return result

    @app.post("/api/v1/demo/feedback", tags=["demo"])
    def evaluate_response(
        payload: DemoFeedbackPayload,
        token: str = Depends(session_token),
    ) -> object:
        return _call(
            lambda: service.evaluate_response(
                token,
                run_id=payload.run_id,
                verdict=payload.verdict,
                note=payload.note,
            )
        )

    @app.get("/health", tags=["system"])
    def health() -> object:
        return {"status": "ok"}

    return app


def _call(operation: Callable[[], object]) -> object:
    try:
        return operation()
    except DemoSessionUnauthorized as error:
        raise HTTPException(status_code=401, detail=str(error)) from error
    except DemoLimitExceeded as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    except DemoChannelConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except DemoChannelError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DemoSessionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except DemoUploadError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _source_key(request: Request, *, trust_proxy_headers: bool) -> str:
    if trust_proxy_headers:
        forwarded = request.headers.get("cf-connecting-ip") or request.headers.get(
            "x-forwarded-for"
        )
        if forwarded:
            return forwarded.partition(",")[0].strip()[:128]
    if request.client is not None and request.client.host:
        return request.client.host[:128]
    return "unknown"


def _default_scanner() -> Scanner:
    if os.name == "nt":
        return WindowsDefenderScanner(max_bytes=20 * 1024 * 1024)
    return ClamAVScanner(
        host=os.getenv("FACTORY_CLAMAV_HOST", "127.0.0.1"),
        port=int(os.getenv("FACTORY_CLAMAV_PORT", "3310")),
    )

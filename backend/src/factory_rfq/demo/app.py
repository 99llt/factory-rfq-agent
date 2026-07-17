from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI

from factory_rfq.drawing.vision import (
    DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK,
)

from .api import create_demo_app
from .service import DemoLimits


def create_environment_app() -> FastAPI:
    return create_demo_app(
        data_dir=Path(os.environ.get("FACTORY_DEMO_DATA_DIR", "./data/demo")),
        limits=DemoLimits(
            max_agent_runs_per_minute=int(
                os.environ.get("FACTORY_DEMO_RUNS_PER_MINUTE", "6")
            ),
            max_agent_runs_per_source_per_minute=int(
                os.environ.get("FACTORY_DEMO_SOURCE_RUNS_PER_MINUTE", "12")
            ),
            max_session_creations_per_source_per_minute=int(
                os.environ.get("FACTORY_DEMO_SOURCE_SESSIONS_PER_MINUTE", "10")
            ),
            max_agent_runs_per_day=int(
                os.environ.get("FACTORY_DEMO_DAILY_AGENT_BUDGET", "500")
            ),
            max_drawing_vision_provider_calls_per_task=int(
                os.environ.get(
                    "FACTORY_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK",
                    str(DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK),
                )
            ),
            max_drawing_vision_provider_calls_per_day=int(
                os.environ.get("FACTORY_DEMO_DAILY_VISION_CALL_BUDGET", "1000")
            ),
            max_active_sessions=int(
                os.environ.get("FACTORY_DEMO_MAX_ACTIVE_SESSIONS", "1000")
            ),
        ),
        trust_proxy_headers=os.environ.get("FACTORY_DEMO_TRUST_PROXY_HEADERS") == "1",
    )


app = create_environment_app()

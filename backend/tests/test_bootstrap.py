from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from factory_rfq.agent.contracts import AgentAction, AgentTrigger, AgentTriggerKind
from factory_rfq.bootstrap import AppSettings, ConfigurationError, build_runtime
from factory_rfq.domain.commands import AssessRisk, ConfirmRequirements, ReceiveInquiry
from factory_rfq.domain.model import Actor, ActorRole, Applied, InquiryStatus, RequirementSet
from factory_rfq.drawing.ir import DrawingIrMode
from factory_rfq.drawing.vision import DrawingVisionApiProfile
from factory_rfq.manufacturing import KimiManufacturingAnalysisModule
from factory_rfq.orchestration import (
    CurrentOrchestratorAdapter,
    LangGraphPrimaryOrchestratorAdapter,
    OrchestratorMode,
    ShadowOrchestratorAdapter,
)
from factory_rfq.persistence import Base


class BootstrapTests(unittest.TestCase):
    def test_orchestrator_mode_is_loaded_from_environment(self) -> None:
        settings = AppSettings.from_mapping(
            {"FACTORY_TRIAL_ORCHESTRATOR_MODE": "shadow"}
        )

        self.assertIs(settings.trial_orchestrator_mode, OrchestratorMode.SHADOW)

    def test_unknown_orchestrator_mode_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "FACTORY_TRIAL_ORCHESTRATOR_MODE",
        ):
            AppSettings.from_mapping(
                {"FACTORY_TRIAL_ORCHESTRATOR_MODE": "automatic"}
            )

    def test_default_runtime_exposes_the_current_orchestrator_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "orchestrator-runtime.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                local_archive_path=str(Path(directory) / "attachments"),
            )

            runtime = build_runtime(settings)
            try:
                self.assertIs(
                    runtime.settings.trial_orchestrator_mode,
                    OrchestratorMode.CUSTOM,
                )
                self.assertIsInstance(
                    runtime.trial_orchestrator,
                    CurrentOrchestratorAdapter,
                )
                self.assertIs(runtime.trial_orchestrator.worker, runtime.trial_worker)
            finally:
                runtime.close()

    def test_runtime_configures_shadow_without_replacing_the_primary_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "unavailable-orchestrator.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                local_archive_path=str(Path(directory) / "attachments"),
                trial_orchestrator_mode=OrchestratorMode.SHADOW,
                langgraph_checkpoint_url=(
                    f"sqlite:///{(Path(directory) / 'langgraph.db').as_posix()}"
                ),
            )

            runtime = build_runtime(settings)
            try:
                self.assertIsInstance(
                    runtime.trial_orchestrator,
                    ShadowOrchestratorAdapter,
                )
                self.assertIsNotNone(runtime.langgraph_checkpoints)
            finally:
                runtime.close()

    def test_runtime_configures_the_formal_langgraph_primary_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "langgraph-primary.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                local_archive_path=str(Path(directory) / "attachments"),
                trial_orchestrator_mode=OrchestratorMode.LANGGRAPH,
                langgraph_checkpoint_url=(
                    f"sqlite:///{(Path(directory) / 'langgraph.db').as_posix()}"
                ),
            )

            runtime = build_runtime(settings)
            try:
                self.assertIsInstance(
                    runtime.trial_orchestrator,
                    LangGraphPrimaryOrchestratorAdapter,
                )
                self.assertIsNotNone(runtime.langgraph_checkpoints)
            finally:
                runtime.close()

    def test_drawing_vision_api_profile_is_loaded_from_environment(self) -> None:
        settings = AppSettings.from_mapping(
            {"FACTORY_DRAWING_VISION_API_PROFILE": "kimi_k2"}
        )

        self.assertIs(
            settings.drawing_vision_api_profile,
            DrawingVisionApiProfile.KIMI_K2,
        )

    def test_unknown_drawing_vision_api_profile_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            ConfigurationError,
            "FACTORY_DRAWING_VISION_API_PROFILE",
        ):
            AppSettings.from_mapping(
                {"FACTORY_DRAWING_VISION_API_PROFILE": "unknown-provider"}
            )

    def test_drawing_ir_defaults_to_active_m2_and_loads_from_environment(self) -> None:
        self.assertIs(
            AppSettings.from_mapping({}).drawing_ir_mode,
            DrawingIrMode.ACTIVE,
        )
        self.assertIs(
            AppSettings.from_mapping(
                {"FACTORY_DRAWING_IR_MODE": "shadow"}
            ).drawing_ir_mode,
            DrawingIrMode.SHADOW,
        )

        with self.assertRaisesRegex(ConfigurationError, "FACTORY_DRAWING_IR_MODE"):
            AppSettings.from_mapping({"FACTORY_DRAWING_IR_MODE": "unknown"})

    def test_drawing_vision_does_not_require_a_separate_m3_model(self) -> None:
        settings = AppSettings(
            drawing_vision_api_key="vision-secret",
            drawing_vision_model="kimi-k2.6",
        )

        settings.validate()

    def test_direct_kimi_facts_do_not_require_the_paused_m3_model(self) -> None:
        settings = AppSettings(
            drawing_vision_api_key="vision-secret",
            drawing_vision_model="kimi-k2.6",
            drawing_vision_api_profile=DrawingVisionApiProfile.KIMI_K2,
            drawing_direct_kimi=True,
        )

        settings.validate()

    def test_direct_kimi_facts_require_the_kimi_profile(self) -> None:
        settings = AppSettings(
            drawing_vision_api_key="vision-secret",
            drawing_vision_model="generic-vision",
            drawing_vision_api_profile=DrawingVisionApiProfile.GENERIC,
            drawing_direct_kimi=True,
        )

        with self.assertRaisesRegex(ConfigurationError, "FACTORY_DRAWING_DIRECT_KIMI"):
            settings.validate()

    def test_direct_kimi_runtime_uses_a_separate_final_manufacturing_call(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "direct-kimi-manufacturing.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                local_archive_path=str(Path(directory) / "attachments"),
                drawing_vision_api_key="vision-secret",
                drawing_vision_base_url="https://api.moonshot.cn/v1",
                drawing_vision_model="kimi-k2.6",
                drawing_vision_api_profile=DrawingVisionApiProfile.KIMI_K2,
                drawing_direct_kimi=True,
            )

            runtime = build_runtime(settings)
            try:
                self.assertIsInstance(
                    runtime.trial_worker._completed_manufacturing_analysis,
                    KimiManufacturingAnalysisModule,
                )
                self.assertIsNot(
                    runtime.trial_worker._completed_manufacturing_analysis,
                    runtime.trial_worker._manufacturing_analysis,
                )
                self.assertIsNotNone(runtime.trial_worker._routine_auto_confirmer)
            finally:
                runtime.close()

    def test_deepseek_cannot_be_configured_as_the_image_model(self) -> None:
        settings = AppSettings(
            deepseek_api_key="deepseek-secret",
            drawing_vision_api_key="deepseek-secret",
            drawing_vision_model="deepseek-v4-pro",
            drawing_vision_api_profile=DrawingVisionApiProfile.DEEPSEEK,
        )

        with self.assertRaisesRegex(ConfigurationError, "text-only"):
            settings.validate()

    def test_runtime_composes_the_agent_from_separate_skill_and_tool_layers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "agent-runtime.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
            )
            self._upgrade_database(settings.database_url)
            runtime = build_runtime(settings)
            try:
                created = runtime.inquiries.execute(
                    ReceiveInquiry(
                        customer_ref="customer-001",
                        source_ref="channel:message-agent-001",
                        message="请按附件报价",
                    ),
                    actor=Actor("customer-001", ActorRole.CUSTOMER),
                    command_id="channel:message-agent-001",
                )
                incomplete = runtime.inquiries.execute(
                    ConfirmRequirements(
                        inquiry_id=created.inquiry.id,
                        requirements=RequirementSet(quantity=20),
                        missing_fields=("material", "tolerance"),
                    ),
                    actor=Actor("staff-001", ActorRole.STAFF),
                    command_id="requirements-agent-001",
                    expected_version=created.inquiry.version,
                )

                for kind in AgentTriggerKind:
                    outcome = runtime.agent.handle(
                        AgentTrigger(
                            trigger_id=f"outbox-agent-{kind.value}",
                            kind=kind,
                            inquiry_id=incomplete.inquiry.id,
                            inquiry_version=incomplete.inquiry.version,
                        )
                    )

                    self.assertEqual(outcome.action, AgentAction.REQUEST_INFORMATION)
                    self.assertEqual(outcome.skill_id, "requirement-intake-v1")
                    self.assertEqual(outcome.required_fields, ("material", "tolerance"))
            finally:
                runtime.close()

    def test_production_requires_a_dedicated_quote_delivery_actor(self) -> None:
        settings = AppSettings(
            environment="production",
            database_url="postgresql+psycopg://factory:secret@db/factory_rfq",
            owner_actor_id="owner-001",
            jwt_key="public-key",
            jwt_algorithms=("RS256",),
            jwt_issuer="https://identity.factory.example",
            jwt_audience="factory-rfq",
            s3_bucket="factory-rfq",
        )

        with self.assertRaisesRegex(ConfigurationError, "FACTORY_QUOTE_DELIVERY_ACTOR_ID"):
            settings.validate()

    def test_nonproduction_uses_an_explicit_safe_quote_delivery_default(self) -> None:
        settings = AppSettings(environment="test", owner_actor_id="owner-001")

        settings.validate()

        self.assertEqual(
            settings.effective_quote_delivery_actor_id,
            "quote-delivery-adapter",
        )

    def test_nonproduction_runtime_has_a_local_drawing_archive_without_s3(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "local-archive-runtime.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                local_archive_path=str(Path(directory) / "attachments"),
            )

            runtime = build_runtime(settings)
            try:
                self.assertIsNotNone(runtime.file_archive)
                self.assertIsNotNone(runtime.drawing_understanding)
            finally:
                runtime.close()

    def test_production_configuration_requires_postgresql_and_identity_settings(self) -> None:
        settings = AppSettings(
            environment="production",
            database_url="sqlite+pysqlite:///factory.db",
            owner_actor_id="owner-001",
            jwt_key="",
            jwt_algorithms=("RS256",),
            jwt_issuer="",
            jwt_audience="",
        )

        with self.assertRaises(ConfigurationError):
            settings.validate()

    def test_production_rejects_plain_http_for_the_external_drawing_model(self) -> None:
        settings = AppSettings(
            environment="production",
            database_url="postgresql+psycopg://factory:secret@db/factory_rfq",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-001",
            jwt_key="public-key",
            jwt_algorithms=("RS256",),
            jwt_issuer="https://identity.factory.example",
            jwt_audience="factory-rfq",
            s3_bucket="factory-rfq",
            deepseek_api_key="deepseek-secret",
            drawing_vision_api_key="secret-key",
            drawing_vision_base_url="http://vision.example/v1",
            drawing_vision_model="fixed-model-snapshot",
        )

        with self.assertRaisesRegex(ConfigurationError, "HTTPS"):
            settings.validate()

    def test_production_accepts_only_a_hash_pinned_promoted_drawing_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = Path(directory) / "drawing-promotion.json"
            result.write_text(
                json.dumps(
                    {
                        "candidates": {
                            "A": {
                                "eligible": True,
                                "cohorts": [
                                    {
                                        "field": "revision",
                                        "input_type": "pdf_vector",
                                        "eligible": True,
                                        "development_case_count": 150,
                                        "shadow_case_count": 300,
                                        "precision": 1.0,
                                        "recall": 1.0,
                                        "evidence_rate": 1.0,
                                        "unsupported_hallucination_rate": 0.0,
                                        "conflict_count": 0,
                                        "recent_critical_false_value_count": 0,
                                        "reason_codes": [],
                                    }
                                ],
                            },
                            "B": {"eligible": False, "cohorts": []},
                        },
                        "recommended_candidate": "A",
                        "mapping_revealed": False,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            digest = sha256(result.read_bytes()).hexdigest()
            mapping = Path(directory) / "drawing-model-mapping.json"
            mapping.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "candidate_label": "A",
                        "model_id": "qwen-fixed-snapshot",
                        "model_revision": "provider-build-2026-07-01",
                        "api_profile": "generic",
                        "base_url": "https://vision.example/v1",
                        "promotion_result_sha256": digest,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            mapping_digest = sha256(mapping.read_bytes()).hexdigest()
            settings = AppSettings(
                environment="production",
                database_url="postgresql+psycopg://factory:secret@db/factory_rfq",
                owner_actor_id="owner-001",
                quote_delivery_actor_id="quote-delivery-001",
                jwt_key="public-key",
                jwt_algorithms=("RS256",),
                jwt_issuer="https://identity.factory.example",
                jwt_audience="factory-rfq",
                s3_bucket="factory-rfq",
                deepseek_api_key="deepseek-secret",
                drawing_vision_api_key="secret-key",
                drawing_vision_base_url="https://vision.example/v1",
                drawing_vision_model="qwen-fixed-snapshot",
                drawing_vision_model_revision="provider-build-2026-07-01",
                drawing_vision_candidate_label="A",
                drawing_vision_promotion_result_path=str(result),
                drawing_vision_promotion_result_sha256=digest,
                drawing_vision_mapping_path=str(mapping),
                drawing_vision_mapping_sha256=mapping_digest,
            )

            settings.validate()

            altered = replace(
                settings,
                drawing_vision_promotion_result_sha256="0" * 64,
            )
            with self.assertRaisesRegex(ConfigurationError, "SHA-256"):
                altered.validate()

            wrong_model = replace(settings, drawing_vision_model="another-model")
            with self.assertRaisesRegex(ConfigurationError, "mapping"):
                wrong_model.validate()

            wrong_profile = replace(
                settings,
                drawing_vision_api_profile=DrawingVisionApiProfile.KIMI_K2,
            )
            with self.assertRaisesRegex(ConfigurationError, "mapping"):
                wrong_profile.validate()

    def test_two_runtime_instances_share_the_same_durable_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "factory-rfq.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
                jwt_key="test-secret",
                jwt_algorithms=("HS256",),
                jwt_issuer="https://identity.factory.test",
                jwt_audience="factory-rfq",
            )
            first = build_runtime(settings)
            second = build_runtime(settings)
            try:
                self.assertFalse(first.readiness())
                self._upgrade_database(settings.database_url)
                self.assertTrue(first.readiness())
                self.assertTrue(second.readiness())
                created = first.inquiries.execute(
                    ReceiveInquiry(
                        customer_ref="customer-001",
                        source_ref="api:message-001",
                        message="请按图报价",
                    ),
                    actor=Actor("customer-001", ActorRole.CUSTOMER),
                    command_id="api:message-001",
                )
                self.assertIsInstance(created, Applied)
                self.assertEqual(second.inquiries.get(created.inquiry.id), created.inquiry)
                completed = first.inquiries.execute(
                    ConfirmRequirements(
                        inquiry_id=created.inquiry.id,
                        requirements=RequirementSet(
                            material="6061-T6",
                            quantity=100,
                            process="3-axis-milling",
                            tolerance="±0.05mm",
                            requested_delivery_date="2026-08-01",
                        ),
                    ),
                    actor=Actor("staff-001", ActorRole.STAFF),
                    command_id="requirements-001",
                    expected_version=created.inquiry.version,
                )
                assessed = first.inquiries.execute(
                    AssessRisk(inquiry_id=created.inquiry.id),
                    actor=Actor("risk-system", ActorRole.SYSTEM),
                    command_id="risk-001",
                    expected_version=completed.inquiry.version,
                )
                self.assertEqual(assessed.inquiry.status, InquiryStatus.MANUAL_HANDLING)
                self.assertIn(
                    "factory_catalog_not_configured",
                    assessed.inquiry.risk_assessment.reasons,
                )
            finally:
                first.close()
                second.close()

    def test_create_all_without_migration_guards_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "unsafe-create-all.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
            )
            runtime = build_runtime(settings)
            try:
                Base.metadata.create_all(runtime.engine)

                self.assertFalse(runtime.readiness())
            finally:
                runtime.close()

    def test_trigger_with_expected_name_on_wrong_table_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "misplaced-trigger.db"
            settings = AppSettings(
                environment="test",
                database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                owner_actor_id="owner-001",
            )
            self._upgrade_database(settings.database_url)
            runtime = build_runtime(settings)
            try:
                self.assertTrue(runtime.readiness())
                with runtime.engine.begin() as connection:
                    connection.execute(text("DROP TRIGGER audit_events_no_update"))
                    connection.execute(
                        text(
                            """
                            CREATE TRIGGER audit_events_no_update
                            BEFORE UPDATE ON inquiries
                            BEGIN
                                SELECT RAISE(ABORT, 'misplaced guard');
                            END
                            """
                        )
                    )

                self.assertFalse(runtime.readiness())
            finally:
                runtime.close()

    @staticmethod
    def _upgrade_database(database_url: str) -> None:
        backend_dir = Path(__file__).resolve().parents[1]
        config = Config(str(backend_dir / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, "head")


if __name__ == "__main__":
    unittest.main()

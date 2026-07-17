from __future__ import annotations

import importlib.util
import unittest
from datetime import UTC, datetime
from hashlib import sha256
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.drawing import DrawingUnderstandingApplication, UniversalDrawingParser
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisWorker,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    InMemoryDrawingAnalysisRepository,
    LegacyDrawingPackageProcessor,
)
from factory_rfq.drawing.cad import CadEnrichedDrawingPackageProcessor, OcpStepAdapter

ROOT = Path(__file__).resolve().parents[2]
NIST_PDF = ROOT / "data" / "drawing-evaluation" / "public" / "nist" / "nist-ftc-06.pdf"
NOW = datetime(2026, 7, 17, 9, 0, tzinfo=UTC)


class FixtureFileSource:
    def __init__(self, files: dict[str, Path]) -> None:
        self._files = files

    def open_read(self, storage_key: str):  # type: ignore[no-untyped-def]
        return self._files[storage_key].open("rb")


@unittest.skipUnless(importlib.util.find_spec("OCP"), "cadquery-ocp is not installed")
class DrawingCadTests(unittest.TestCase):
    def test_step_properties_and_fixed_views_are_reported_without_process_inference(
        self,
    ) -> None:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

        with TemporaryDirectory() as directory:
            step_path = Path(directory) / "box.step"
            writer = STEPControl_Writer()
            self.assertEqual(
                writer.Transfer(
                    BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape(),
                    STEPControl_AsIs,
                ),
                IFSelect_RetDone,
            )
            self.assertEqual(writer.Write(str(step_path)), IFSelect_RetDone)
            step_bytes = step_path.read_bytes()
            pdf_bytes = NIST_PDF.read_bytes()
            source = FixtureFileSource(
                {
                    "accepted/nist-ftc-06": NIST_PDF,
                    "accepted/box-step": step_path,
                }
            )
            package = DrawingPackage(
                package_id="cad-package-001",
                package_version=1,
                customer_ref="customer-001",
                inquiry_id="inquiry-001",
                inquiry_version=3,
                attachments=(
                    DrawingPackageAttachment(
                        attachment_id="attachment-nist",
                        role=DrawingAttachmentRole.PRIMARY_DRAWING,
                        filename=NIST_PDF.name,
                        media_type="application/pdf",
                        size_bytes=len(pdf_bytes),
                        sha256=sha256(pdf_bytes).hexdigest(),
                        storage_key="accepted/nist-ftc-06",
                    ),
                    DrawingPackageAttachment(
                        attachment_id="attachment-step",
                        role=DrawingAttachmentRole.COMPANION_MODEL,
                        filename=step_path.name,
                        media_type="model/step",
                        size_bytes=len(step_bytes),
                        sha256=sha256(step_bytes).hexdigest(),
                        storage_key="accepted/box-step",
                    ),
                ),
            )
            ids = count(1)
            repository = InMemoryDrawingAnalysisRepository()
            module = DrawingAnalysisModule(
                repository=repository,
                clock=lambda: NOW,
                id_factory=lambda: f"drawing-{next(ids):03d}",
                analyzer_version="package-analysis-v2",
                model_version="none",
                prompt_version="none",
                verifier_version="drawing-verifier-v2",
                policy_version="drawing-review-policy-v1",
            )
            worker = DrawingAnalysisWorker(
                repository=repository,
                processor=CadEnrichedDrawingPackageProcessor(
                    deterministic=LegacyDrawingPackageProcessor(
                        DrawingUnderstandingApplication(
                            files=source,
                            parser=UniversalDrawingParser(),
                        )
                    ),
                    cad=OcpStepAdapter(files=source),
                ),
                clock=lambda: NOW,
                id_factory=lambda: f"report-{next(ids):03d}",
            )

            module.submit(package)
            report = worker.run_once()

        assert report is not None
        step_analysis = next(
            item for item in report.attachments if item.attachment_id == "attachment-step"
        )
        self.assertEqual(step_analysis.disposition.value, "analyzed")
        self.assertEqual(step_analysis.technical_status.value, "verified")
        self.assertEqual(
            step_analysis.generated_views,
            ("front", "top", "right", "isometric"),
        )
        facts = {fact.kind.value: fact.value for fact in report.facts}
        self.assertEqual(facts["cad_unit"], "mm")
        self.assertEqual(facts["cad_body_count"], "1")
        self.assertEqual(facts["cad_bounding_box"], "10 x 20 x 30 mm")
        self.assertEqual(facts["cad_volume"], "6000 mm^3")
        self.assertEqual(facts["cad_surface_area"], "2200 mm^2")
        self.assertEqual(facts["cad_basic_feature"], "plane_faces=6")
        self.assertFalse(
            any(issue.code == "native_cad_adapter_unavailable" for issue in report.issues)
        )
        self.assertFalse(any("process" in fact.kind.value for fact in report.facts))


if __name__ == "__main__":
    unittest.main()

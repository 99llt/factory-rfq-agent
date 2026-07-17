"""Deterministic STEP adapter; it never infers machining decisions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Protocol

from .analysis_module import (
    DrawingAnalysisIssue,
    DrawingAnalysisReport,
    DrawingAnalysisTask,
    DrawingAttachmentAnalysis,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingPackageAttachment,
    DrawingPackageProcessor,
    DrawingTechnicalStatus,
    PackageDrawingFact,
    drawing_report_status,
)
from .application import DrawingFileSource
from .model import DrawingDisposition, DrawingEvidence, DrawingEvidenceKind, DrawingFactKind


class DrawingCadError(RuntimeError):
    """Known, attachment-scoped CAD read failure."""


@dataclass(frozen=True, slots=True)
class CadRenderedView:
    name: str
    png_bytes: bytes = field(repr=False)
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class DrawingCadResult:
    adapter_version: str
    unit: str
    body_count: int
    bounding_box: tuple[float, float, float]
    volume: float
    surface_area: float
    basic_features: tuple[str, ...]
    explicit_pmi: tuple[str, ...]
    views: tuple[CadRenderedView, ...]
    warning_codes: tuple[str, ...] = ()


class DrawingCadAdapter(Protocol):
    def analyze(self, attachment: DrawingPackageAttachment) -> DrawingCadResult: ...


class OcpStepAdapter:
    """Read STEP geometry and AP242 PMI with the headless OCCT kernel."""

    adapter_version = "ocp-step-v1"

    def __init__(
        self,
        *,
        files: DrawingFileSource,
        max_bytes: int = 100 * 1024 * 1024,
        render_size: int = 512,
    ) -> None:
        if max_bytes < 1 or render_size < 64:
            raise ValueError("CAD adapter limits are invalid.")
        self._files = files
        self._max_bytes = max_bytes
        self._render_size = render_size

    def analyze(self, attachment: DrawingPackageAttachment) -> DrawingCadResult:
        if attachment.role is not DrawingAttachmentRole.COMPANION_MODEL:
            raise DrawingCadError("CAD adapter accepts companion models only.")
        if Path(attachment.filename).suffix.casefold() not in {".step", ".stp"}:
            raise DrawingCadError("Only STEP companion models are supported.")
        with self._files.open_read(attachment.storage_key) as stream:
            data = stream.read(self._max_bytes + 1)
        if len(data) > self._max_bytes:
            raise DrawingCadError("STEP model exceeds the adapter byte limit.")
        if sha256(data).hexdigest() != attachment.sha256:
            raise DrawingCadError("STEP model changed after package creation.")
        path: Path | None = None
        try:
            with NamedTemporaryFile(suffix=".step", delete=False) as temporary:
                temporary.write(data)
                path = Path(temporary.name)
            return self._analyze_path(path)
        except DrawingCadError:
            raise
        except Exception as error:
            raise DrawingCadError("STEP analysis failed.") from error
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    def _analyze_path(self, path: Path) -> DrawingCadResult:
        try:
            from OCP.Bnd import Bnd_Box  # type: ignore[import-untyped]
            from OCP.BRepAdaptor import BRepAdaptor_Surface  # type: ignore[import-untyped]
            from OCP.BRepBndLib import BRepBndLib  # type: ignore[import-untyped]
            from OCP.BRepGProp import BRepGProp  # type: ignore[import-untyped]
            from OCP.GProp import GProp_GProps  # type: ignore[import-untyped]
            from OCP.IFSelect import IFSelect_RetDone  # type: ignore[import-untyped]
            from OCP.STEPControl import STEPControl_Reader  # type: ignore[import-untyped]
            from OCP.TColStd import (  # type: ignore[import-untyped]
                TColStd_SequenceOfAsciiString,
            )
            from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # type: ignore[import-untyped]
            from OCP.TopExp import TopExp_Explorer  # type: ignore[import-untyped]
            from OCP.TopoDS import TopoDS  # type: ignore[import-untyped]
        except ImportError as error:
            raise DrawingCadError("CAD adapter dependency is unavailable.") from error

        reader = STEPControl_Reader()
        if reader.ReadFile(str(path)) != IFSelect_RetDone:
            raise DrawingCadError("STEP reader rejected the model.")
        length_units = TColStd_SequenceOfAsciiString()
        angle_units = TColStd_SequenceOfAsciiString()
        solid_angle_units = TColStd_SequenceOfAsciiString()
        reader.FileUnits(length_units, angle_units, solid_angle_units)
        unit = _unit_name(length_units)
        if reader.TransferRoots() < 1:
            raise DrawingCadError("STEP model contains no transferable roots.")
        shape = reader.OneShape()
        body_count = _shape_count(shape, TopAbs_SOLID, TopExp_Explorer)

        bounds = Bnd_Box()
        BRepBndLib.Add_s(shape, bounds)
        x_min, y_min, z_min, x_max, y_max, z_max = bounds.Get()
        bounding_box = tuple(
            _rounded(value)
            for value in (x_max - x_min, y_max - y_min, z_max - z_min)
        )

        volume_properties = GProp_GProps()
        BRepGProp.VolumeProperties_s(shape, volume_properties)
        surface_properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(shape, surface_properties)

        surface_types: Counter[str] = Counter()
        explorer = TopExp_Explorer(shape, TopAbs_FACE)
        while explorer.More():
            face = TopoDS.Face_s(explorer.Current())
            surface_name = BRepAdaptor_Surface(face).GetType().name
            surface_types[_surface_name(surface_name)] += 1
            explorer.Next()
        basic_features = tuple(
            f"{name}_faces={count}" for name, count in sorted(surface_types.items())
        )

        explicit_pmi, pmi_ok = _read_explicit_pmi(path)
        warnings: tuple[str, ...] = () if pmi_ok else ("cad_pmi_extraction_failed",)
        views, views_ok = _render_fixed_views(shape, path, self._render_size)
        if not views_ok:
            warnings = (*warnings, "cad_fixed_view_render_failed")
        return DrawingCadResult(
            adapter_version=self.adapter_version,
            unit=unit,
            body_count=body_count,
            bounding_box=(bounding_box[0], bounding_box[1], bounding_box[2]),
            volume=_rounded(volume_properties.Mass()),
            surface_area=_rounded(surface_properties.Mass()),
            basic_features=basic_features,
            explicit_pmi=explicit_pmi,
            views=views,
            warning_codes=warnings,
        )


class CadEnrichedDrawingPackageProcessor:
    def __init__(
        self,
        *,
        deterministic: DrawingPackageProcessor,
        cad: DrawingCadAdapter,
    ) -> None:
        self._deterministic = deterministic
        self._cad = cad

    def process(
        self,
        task: DrawingAnalysisTask,
        *,
        report_id: str,
        completed_at: datetime,
        heartbeat: Callable[[], None] | None = None,
    ) -> DrawingAnalysisReport:
        report = self._deterministic.process(
            task,
            report_id=report_id,
            completed_at=completed_at,
            heartbeat=heartbeat,
        )
        facts = list(report.facts)
        issues = list(report.issues)
        attachments = list(report.attachments)
        for attachment in task.package.attachments:
            if attachment.role is not DrawingAttachmentRole.COMPANION_MODEL:
                continue
            if heartbeat is not None:
                heartbeat()
            try:
                result = self._cad.analyze(attachment)
            except DrawingCadError:
                issues = [
                    issue
                    for issue in issues
                    if issue.attachment_id != attachment.attachment_id
                ]
                issues.append(
                    DrawingAnalysisIssue(
                        code="cad_analysis_failed",
                        technical_status=DrawingTechnicalStatus.UNSUPPORTED,
                        severity=DrawingIssueSeverity.BLOCKER,
                        attachment_id=attachment.attachment_id,
                    )
                )
                continue
            issues = [
                issue
                for issue in issues
                if not (
                    issue.attachment_id == attachment.attachment_id
                    and issue.code == "native_cad_adapter_unavailable"
                )
            ]
            facts.extend(_cad_facts(attachment, result))
            issues.extend(
                DrawingAnalysisIssue(
                    code=code,
                    technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    severity=DrawingIssueSeverity.WARNING,
                    attachment_id=attachment.attachment_id,
                )
                for code in result.warning_codes
            )
            _replace_attachment_analysis(attachments, attachment, result)
        _verify_comparable_units(facts, issues)
        return replace(
            report,
            technical_status=drawing_report_status(
                tuple(facts),
                tuple(issues),
                tuple(attachments),
            ),
            facts=tuple(facts),
            issues=tuple(issues),
            attachments=tuple(attachments),
        )


def _cad_facts(
    attachment: DrawingPackageAttachment,
    result: DrawingCadResult,
) -> tuple[PackageDrawingFact, ...]:
    values = (
        (DrawingFactKind.CAD_UNIT, result.unit, "unit"),
        (DrawingFactKind.CAD_BODY_COUNT, str(result.body_count), "body_count"),
        (
            DrawingFactKind.CAD_BOUNDING_BOX,
            " x ".join(_format_number(value) for value in result.bounding_box)
            + f" {result.unit}",
            "bounding_box",
        ),
        (
            DrawingFactKind.CAD_VOLUME,
            f"{_format_number(result.volume)} {result.unit}^3",
            "volume",
        ),
        (
            DrawingFactKind.CAD_SURFACE_AREA,
            f"{_format_number(result.surface_area)} {result.unit}^2",
            "surface_area",
        ),
        *(
            (DrawingFactKind.CAD_BASIC_FEATURE, value, "basic_feature")
            for value in result.basic_features
        ),
        *(
            (DrawingFactKind.CAD_EXPLICIT_PMI, value, "explicit_pmi")
            for value in result.explicit_pmi
        ),
    )
    return tuple(
        PackageDrawingFact(
            kind=kind,
            value=value,
            confidence=1.0,
            technical_status=DrawingTechnicalStatus.VERIFIED,
            evidence=(
                DrawingEvidence(
                    attachment_id=attachment.attachment_id,
                    attachment_sha256=attachment.sha256,
                    page=1,
                    text=f"STEP {label}: {value}",
                    kind=DrawingEvidenceKind.CAD_PROPERTY,
                ),
            ),
        )
        for kind, value, label in values
    )


def _replace_attachment_analysis(
    attachments: list[DrawingAttachmentAnalysis],
    attachment: DrawingPackageAttachment,
    result: DrawingCadResult,
) -> None:
    for index, current in enumerate(attachments):
        if current.attachment_id != attachment.attachment_id:
            continue
        attachments[index] = DrawingAttachmentAnalysis(
            attachment_id=attachment.attachment_id,
            role=attachment.role,
            disposition=DrawingDisposition.ANALYZED,
            technical_status=(
                DrawingTechnicalStatus.UNCERTAIN
                if result.warning_codes
                else DrawingTechnicalStatus.VERIFIED
            ),
            parser_version=result.adapter_version,
            pages_processed=0,
            issue_codes=result.warning_codes,
            generated_views=tuple(view.name for view in result.views),
        )
        return


def _verify_comparable_units(
    facts: list[PackageDrawingFact],
    issues: list[DrawingAnalysisIssue],
) -> None:
    declared = next((fact for fact in facts if fact.kind is DrawingFactKind.DECLARED_UNIT), None)
    cad = next((fact for fact in facts if fact.kind is DrawingFactKind.CAD_UNIT), None)
    if declared is None or cad is None or _normalized_unit(declared.value) == cad.value:
        return
    facts[facts.index(declared)] = replace(
        declared,
        technical_status=DrawingTechnicalStatus.CONFLICT,
    )
    facts[facts.index(cad)] = replace(cad, technical_status=DrawingTechnicalStatus.CONFLICT)
    issues.append(
        DrawingAnalysisIssue(
            code="drawing_cad_unit_conflict",
            technical_status=DrawingTechnicalStatus.CONFLICT,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.DECLARED_UNIT,
            candidate_values=(declared.value, cad.value),
            evidence_refs=tuple(
                item.ref for fact in (declared, cad) for item in fact.evidence
            ),
        )
    )


def _shape_count(shape: Any, shape_type: Any, explorer_type: Any) -> int:
    explorer = explorer_type(shape, shape_type)
    count = 0
    while explorer.More():
        count += 1
        explorer.Next()
    return count


def _unit_name(sequence: Any) -> str:
    if sequence.Length() < 1:
        return "unknown"
    return _normalized_unit(sequence.Value(1).ToCString())


def _normalized_unit(value: str) -> str:
    normalized = value.casefold().strip()
    if normalized in {"mm", "millimeter", "millimetre", "毫米"}:
        return "mm"
    if normalized in {"in", "inch", "inches", "英寸"}:
        return "inch"
    if normalized in {"m", "meter", "metre", "米"}:
        return "m"
    return normalized


def _surface_name(value: str) -> str:
    return value.removeprefix("GeomAbs_").removesuffix("Surface").casefold()


def _rounded(value: float) -> float:
    return round(float(value), 6)


def _format_number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _read_explicit_pmi(path: Path) -> tuple[tuple[str, ...], bool]:
    try:
        from OCP.STEPCAFControl import (  # type: ignore[import-untyped]
            STEPCAFControl_Reader,
        )
        from OCP.TCollection import (  # type: ignore[import-untyped]
            TCollection_ExtendedString,
        )
        from OCP.TDF import TDF_LabelSequence  # type: ignore[import-untyped]
        from OCP.TDocStd import TDocStd_Document  # type: ignore[import-untyped]
        from OCP.XCAFApp import XCAFApp_Application  # type: ignore[import-untyped]
        from OCP.XCAFDoc import (  # type: ignore[import-untyped]
            XCAFDoc_Datum,
            XCAFDoc_Dimension,
            XCAFDoc_DocumentTool,
            XCAFDoc_GeomTolerance,
        )

        application = XCAFApp_Application.GetApplication_s()
        document = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
        application.InitDocument(document)
        reader = STEPCAFControl_Reader()
        reader.SetGDTMode(True)
        if not reader.Perform(str(path), document):
            return (), False
        tool = XCAFDoc_DocumentTool.DimTolTool_s(document.Main())
        pmi: list[str] = []
        for getter, attribute_type, label in (
            (tool.GetDimensionLabels, XCAFDoc_Dimension, "dimension"),
            (tool.GetGeomToleranceLabels, XCAFDoc_GeomTolerance, "geometric_tolerance"),
            (tool.GetDatumLabels, XCAFDoc_Datum, "datum"),
        ):
            labels = TDF_LabelSequence()
            getter(labels)
            for index in range(1, labels.Length() + 1):
                attribute = attribute_type()
                if not labels.Value(index).FindAttribute(attribute_type.GetID_s(), attribute):
                    continue
                pmi.append(_pmi_text(label, attribute.GetObject()))
        return tuple(pmi), True
    except Exception:
        return (), False


def _pmi_text(label: str, value: Any) -> str:
    semantic = ""
    with suppress(Exception):
        semantic = value.GetSemanticName().ToCString()
    if label == "dimension":
        return (
            f"dimension:{semantic}:value={_format_number(value.GetValue())}:"
            f"lower_tol={_format_number(value.GetLowerTolValue())}:"
            f"upper_tol={_format_number(value.GetUpperTolValue())}"
        )
    if label == "geometric_tolerance":
        return (
            f"geometric_tolerance:{semantic}:type={value.GetType().name}:"
            f"value={_format_number(value.GetValue())}"
        )
    name = value.GetName().ToCString()
    return f"datum:{semantic or name}"


def _render_fixed_views(
    shape: Any,
    step_path: Path,
    size: int,
) -> tuple[tuple[CadRenderedView, ...], bool]:
    stl_path = step_path.with_suffix(".stl")
    try:
        import vtk  # type: ignore[import-untyped]
        from OCP.BRepMesh import BRepMesh_IncrementalMesh  # type: ignore[import-untyped]
        from OCP.StlAPI import StlAPI_Writer  # type: ignore[import-untyped]

        mesh = BRepMesh_IncrementalMesh(shape, 0.1)
        mesh.Perform()
        if not mesh.IsDone() or not StlAPI_Writer().Write(shape, str(stl_path)):
            return (), False
        reader = vtk.vtkSTLReader()
        reader.SetFileName(str(stl_path))
        reader.Update()
        if reader.GetOutput().GetNumberOfPoints() < 1:
            return (), False
        bounds = reader.GetOutput().GetBounds()
        center = (
            (bounds[0] + bounds[1]) / 2,
            (bounds[2] + bounds[3]) / 2,
            (bounds[4] + bounds[5]) / 2,
        )
        distance = max(
            bounds[1] - bounds[0],
            bounds[3] - bounds[2],
            bounds[5] - bounds[4],
            1.0,
        ) * 3
        configurations = (
            ("front", (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
            ("top", (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
            ("right", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
            ("isometric", (1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
        )
        views = tuple(
            _vtk_view(
                vtk=vtk,
                reader=reader,
                name=name,
                center=center,
                direction=direction,
                view_up=view_up,
                distance=distance,
                size=size,
            )
            for name, direction, view_up in configurations
        )
        return views, True
    except Exception:
        return (), False
    finally:
        stl_path.unlink(missing_ok=True)


def _vtk_view(
    *,
    vtk: Any,
    reader: Any,
    name: str,
    center: tuple[float, float, float],
    direction: tuple[float, float, float],
    view_up: tuple[float, float, float],
    distance: float,
    size: int,
) -> CadRenderedView:
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputConnection(reader.GetOutputPort())
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(0.76, 0.79, 0.84)
    actor.GetProperty().EdgeVisibilityOn()
    actor.GetProperty().SetEdgeColor(0.12, 0.14, 0.18)
    renderer = vtk.vtkRenderer()
    renderer.SetBackground(1.0, 1.0, 1.0)
    renderer.AddActor(actor)
    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.SetSize(size, size)
    window.AddRenderer(renderer)
    camera = renderer.GetActiveCamera()
    camera.SetFocalPoint(*center)
    camera.SetPosition(
        center[0] + direction[0] * distance,
        center[1] + direction[1] * distance,
        center[2] + direction[2] * distance,
    )
    camera.SetViewUp(*view_up)
    camera.ParallelProjectionOn()
    renderer.ResetCamera()
    window.Render()
    capture = vtk.vtkWindowToImageFilter()
    capture.SetInput(window)
    capture.Update()
    writer = vtk.vtkPNGWriter()
    writer.SetWriteToMemory(True)
    writer.SetInputConnection(capture.GetOutputPort())
    writer.Write()
    png_bytes = memoryview(writer.GetResult()).tobytes()
    window.Finalize()
    return CadRenderedView(name=name, png_bytes=png_bytes, width=size, height=size)

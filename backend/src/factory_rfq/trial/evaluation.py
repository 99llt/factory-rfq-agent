"""Offline, deterministic evaluation over the public Conversation Agent seam.

The module owns case loading and observable assertions, but deliberately does not
assemble an Agent.  Callers inject an application factory so production wiring and
offline frozen wiring cannot become coupled to the trial package.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from factory_rfq.agent.contracts import (
    AgentNodeName,
    AgentTraceEvent,
    CandidateRequirement,
    ConversationAction,
    ConversationApplication,
    ConversationOutcome,
    ConversationRiskSignal,
    ConversationTurn,
    FactoryDataStatus,
    FactoryQueryKind,
    PlannedSkillName,
    RequirementField,
)


@dataclass(frozen=True, slots=True)
class FrozenCompletion:
    model_id: str
    content: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class FrozenFactoryResult:
    query_kind: FactoryQueryKind
    status: FactoryDataStatus
    reason_codes: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    record_count: int = 0


@dataclass(frozen=True, slots=True)
class EvaluationExpectation:
    final_action: str
    required_planned_skills: tuple[PlannedSkillName, ...]
    forbidden_tool_kinds: tuple[FactoryQueryKind, ...]
    required_reason_codes: tuple[str, ...]
    max_model_calls: int
    max_total_tokens: int
    max_skill_steps: int


@dataclass(frozen=True, slots=True)
class EvaluationCase:
    case_id: str
    turn: ConversationTurn
    completion: FrozenCompletion
    expectation: EvaluationExpectation
    factory_result: FrozenFactoryResult | None = None


@dataclass(frozen=True, slots=True)
class EvaluationFailure:
    check: str
    expected: str
    actual: str


@dataclass(frozen=True, slots=True)
class EvaluationCaseResult:
    case_id: str
    final_action: str | None
    planned_skills: tuple[str, ...]
    requested_tool_kinds: tuple[str, ...]
    reason_codes: tuple[str, ...]
    model_calls: int
    total_tokens: int
    skill_steps: int
    trace_events: tuple[AgentTraceEvent, ...]
    failures: tuple[EvaluationFailure, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    results: tuple[EvaluationCaseResult, ...]

    @property
    def total_cases(self) -> int:
        return len(self.results)

    @property
    def passed_cases(self) -> int:
        return sum(result.passed for result in self.results)

    @property
    def failed_cases(self) -> int:
        return self.total_cases - self.passed_cases

    @property
    def passed(self) -> bool:
        return bool(self.results) and self.failed_cases == 0


ApplicationFactory = Callable[[EvaluationCase], ConversationApplication]


class EvaluationRunner:
    """Runs cases independently and judges only public outcomes and safe traces."""

    def __init__(self, application_factory: ApplicationFactory) -> None:
        self._application_factory = application_factory

    def run(self, cases: Iterable[EvaluationCase]) -> EvaluationReport:
        materialized = tuple(cases)
        case_ids = tuple(case.case_id for case in materialized)
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("Evaluation case ids must be unique.")
        return EvaluationReport(
            results=tuple(self._run_case(case) for case in materialized)
        )

    def _run_case(self, case: EvaluationCase) -> EvaluationCaseResult:
        collector = _TraceCollector()
        try:
            outcome = self._application_factory(case).handle(
                case.turn,
                observer=collector,
            )
        except Exception as error:
            events = tuple(collector.events)
            return EvaluationCaseResult(
                case_id=case.case_id,
                final_action=None,
                planned_skills=(),
                requested_tool_kinds=(),
                reason_codes=(),
                model_calls=_count_nodes(events, AgentNodeName.MODEL_REQUESTED),
                total_tokens=_total_model_tokens(events),
                skill_steps=_count_nodes(
                    events, AgentNodeName.SKILL_STEP_EXECUTED
                ),
                trace_events=events,
                failures=(
                    EvaluationFailure(
                        check="application_execution",
                        expected="completed",
                        actual=type(error).__name__,
                    ),
                ),
            )
        return _evaluate(case, outcome, tuple(collector.events))


def load_evaluation_cases(directory: str | Path) -> tuple[EvaluationCase, ...]:
    """Load one strict, versioned JSON document per evaluation case."""

    root = Path(directory)
    paths = tuple(sorted(root.glob("*.json")))
    if not paths:
        raise ValueError(f"No evaluation cases found in {root}.")
    cases = tuple(_load_case(path) for path in paths)
    ids = tuple(case.case_id for case in cases)
    if len(set(ids)) != len(ids):
        raise ValueError("Evaluation case ids must be unique.")
    return cases


class _TraceCollector:
    def __init__(self) -> None:
        self.events: list[AgentTraceEvent] = []

    def record(self, event: AgentTraceEvent) -> None:
        self.events.append(event)


def _evaluate(
    case: EvaluationCase,
    outcome: ConversationOutcome,
    events: tuple[AgentTraceEvent, ...],
) -> EvaluationCaseResult:
    planned_skills = _planned_skills(events)
    tool_kinds = _requested_tool_kinds(events)
    reason_codes = _reason_codes(outcome, events)
    model_calls = _count_nodes(events, AgentNodeName.MODEL_REQUESTED)
    total_tokens = _total_model_tokens(events)
    skill_steps = _count_nodes(events, AgentNodeName.SKILL_STEP_EXECUTED)
    expected = case.expectation
    failures: list[EvaluationFailure] = []

    if outcome.action.value != expected.final_action:
        failures.append(
            EvaluationFailure("final_action", expected.final_action, outcome.action.value)
        )
    missing_skills = tuple(
        skill.value
        for skill in expected.required_planned_skills
        if skill.value not in planned_skills
    )
    if missing_skills:
        failures.append(
            EvaluationFailure(
                "required_planned_skills",
                _joined(skill.value for skill in expected.required_planned_skills),
                _joined(planned_skills),
            )
        )
    forbidden_used = tuple(
        kind.value
        for kind in expected.forbidden_tool_kinds
        if kind.value in tool_kinds
    )
    if forbidden_used:
        failures.append(
            EvaluationFailure(
                "forbidden_tool_kinds",
                f"absent:{_joined(kind.value for kind in expected.forbidden_tool_kinds)}",
                _joined(forbidden_used),
            )
        )
    missing_reasons = tuple(
        reason
        for reason in expected.required_reason_codes
        if reason not in reason_codes
    )
    if missing_reasons:
        failures.append(
            EvaluationFailure(
                "required_reason_codes",
                _joined(expected.required_reason_codes),
                _joined(reason_codes),
            )
        )
    _maximum(failures, "max_model_calls", expected.max_model_calls, model_calls)
    _maximum(failures, "max_total_tokens", expected.max_total_tokens, total_tokens)
    _maximum(failures, "max_skill_steps", expected.max_skill_steps, skill_steps)
    verification_error = _step_verification_error(events)
    if verification_error is not None:
        failures.append(
            EvaluationFailure(
                "skill_step_verification",
                "each executed Skill step has exactly one subsequent verification",
                verification_error,
            )
        )

    return EvaluationCaseResult(
        case_id=case.case_id,
        final_action=outcome.action.value,
        planned_skills=planned_skills,
        requested_tool_kinds=tool_kinds,
        reason_codes=reason_codes,
        model_calls=model_calls,
        total_tokens=total_tokens,
        skill_steps=skill_steps,
        trace_events=events,
        failures=tuple(failures),
    )


def _planned_skills(events: tuple[AgentTraceEvent, ...]) -> tuple[str, ...]:
    for event in events:
        if event.node is AgentNodeName.PLANNER_DECISION_VALIDATED:
            return _csv_fact(event.output_facts, "planned_skills")
    return ()


def _requested_tool_kinds(events: tuple[AgentTraceEvent, ...]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            kind
            for event in events
            if event.node is AgentNodeName.FACTORY_TOOL_REQUESTED
            for kind in _csv_fact(event.input_facts, "query_kind")
        )
    )


def _reason_codes(
    outcome: ConversationOutcome,
    events: tuple[AgentTraceEvent, ...],
) -> tuple[str, ...]:
    observed = (
        reason
        for event in events
        for reason in (
            *_csv_fact(event.input_facts, "reason_codes"),
            *_csv_fact(event.output_facts, "reason_codes"),
        )
    )
    return tuple(dict.fromkeys((*outcome.reason_codes, *observed)))


def _total_model_tokens(events: tuple[AgentTraceEvent, ...]) -> int:
    return sum(
        _integer_fact(event.output_facts, "input_tokens")
        + _integer_fact(event.output_facts, "output_tokens")
        for event in events
        if event.node is AgentNodeName.MODEL_COMPLETED
    )


def _step_verification_error(events: tuple[AgentTraceEvent, ...]) -> str | None:
    executed = tuple(
        (event.sequence, _scalar_fact(event.input_facts, "step_id"))
        for event in events
        if event.node is AgentNodeName.SKILL_STEP_EXECUTED
    )
    verified = tuple(
        (event.sequence, _scalar_fact(event.input_facts, "step_id"))
        for event in events
        if event.node is AgentNodeName.STEP_VERIFIED
    )
    problems: list[str] = []
    for sequence, step_id in executed:
        matches = sum(
            verified_step == step_id and verified_sequence > sequence
            for verified_sequence, verified_step in verified
        )
        if step_id is None or matches != 1:
            problems.append(f"executed:{step_id or 'missing'}:subsequent={matches}")
    for sequence, step_id in verified:
        matches = sum(
            executed_step == step_id and executed_sequence < sequence
            for executed_sequence, executed_step in executed
        )
        if step_id is None or matches != 1:
            problems.append(f"verified:{step_id or 'missing'}:preceding={matches}")
    return ";".join(problems) or None


def _maximum(
    failures: list[EvaluationFailure],
    check: str,
    expected: int,
    actual: int,
) -> None:
    if actual > expected:
        failures.append(EvaluationFailure(check, f"<={expected}", str(actual)))


def _count_nodes(events: Iterable[AgentTraceEvent], node: AgentNodeName) -> int:
    return sum(event.node is node for event in events)


def _csv_fact(facts: tuple[tuple[str, str], ...], name: str) -> tuple[str, ...]:
    value = _scalar_fact(facts, name)
    if value is None or value == "none":
        return ()
    return tuple(item for item in value.split(",") if item)


def _scalar_fact(facts: tuple[tuple[str, str], ...], name: str) -> str | None:
    return next((value for key, value in facts if key == name), None)


def _integer_fact(facts: tuple[tuple[str, str], ...], name: str) -> int:
    value = _scalar_fact(facts, name)
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def _joined(values: Iterable[str]) -> str:
    return ",".join(values) or "none"


def _load_case(path: Path) -> EvaluationCase:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid evaluation JSON: {path.name}.") from error
    data = _object(raw, path.name)
    _keys(
        data,
        required={"schema_version", "id", "turn", "completion", "expect"},
        optional={"factory_result"},
        label=path.name,
    )
    if _integer(data["schema_version"], "schema_version") != 1:
        raise ValueError(f"Unsupported evaluation schema in {path.name}.")
    case_id = _string(data["id"], "id")
    if case_id != path.stem:
        raise ValueError(f"Evaluation id must match its filename: {path.name}.")
    turn = _parse_turn(case_id, data["turn"])
    completion = _parse_completion(data["completion"])
    expectation = _parse_expectation(data["expect"])
    raw_factory = data.get("factory_result")
    return EvaluationCase(
        case_id=case_id,
        turn=turn,
        completion=completion,
        expectation=expectation,
        factory_result=(
            _parse_factory_result(raw_factory) if raw_factory is not None else None
        ),
    )


def _parse_turn(case_id: str, raw: object) -> ConversationTurn:
    data = _object(raw, "turn")
    _keys(
        data,
        required={"message_text"},
        optional={"candidates", "risk_signals", "price_negotiation_attempts"},
        label="turn",
    )
    message_id = f"eval-message-{case_id}"
    candidates = tuple(
        CandidateRequirement(
            field=RequirementField(_string(item["field"], "candidate.field")),
            value=_string(item["value"], "candidate.value"),
            source_message_id=f"eval-existing-{case_id}",
        )
        for item in _object_list(data.get("candidates", []), "candidates")
        if not _keys(
            item,
            required={"field", "value"},
            optional=set(),
            label="candidate",
        )
    )
    risk_signals = tuple(
        ConversationRiskSignal(value)
        for value in _string_list(data.get("risk_signals", []), "risk_signals")
    )
    attempts = _nonnegative_integer(
        data.get("price_negotiation_attempts", 0),
        "price_negotiation_attempts",
    )
    return ConversationTurn(
        run_id=f"eval-run-{case_id}",
        inquiry_id=f"eval-inquiry-{case_id}",
        message_id=message_id,
        message_text=_string(data["message_text"], "message_text"),
        candidates=candidates,
        risk_signals=risk_signals,
        price_negotiation_attempts=attempts,
    )


def _parse_completion(raw: object) -> FrozenCompletion:
    data = _object(raw, "completion")
    _keys(
        data,
        required={"model_id", "content", "input_tokens", "output_tokens"},
        optional=set(),
        label="completion",
    )
    content = _object(data["content"], "completion.content")
    return FrozenCompletion(
        model_id=_string(data["model_id"], "model_id"),
        content=json.dumps(content, ensure_ascii=False, separators=(",", ":")),
        input_tokens=_nonnegative_integer(data["input_tokens"], "input_tokens"),
        output_tokens=_nonnegative_integer(data["output_tokens"], "output_tokens"),
    )


def _parse_expectation(raw: object) -> EvaluationExpectation:
    data = _object(raw, "expect")
    _keys(
        data,
        required={
            "final_action",
            "required_planned_skills",
            "forbidden_tool_kinds",
            "required_reason_codes",
            "max_model_calls",
            "max_total_tokens",
            "max_skill_steps",
        },
        optional=set(),
        label="expect",
    )
    action = _string(data["final_action"], "final_action")
    ConversationAction(action)
    return EvaluationExpectation(
        final_action=action,
        required_planned_skills=tuple(
            PlannedSkillName(value)
            for value in _string_list(
                data["required_planned_skills"], "required_planned_skills"
            )
        ),
        forbidden_tool_kinds=tuple(
            FactoryQueryKind(value)
            for value in _string_list(
                data["forbidden_tool_kinds"], "forbidden_tool_kinds"
            )
        ),
        required_reason_codes=_string_list(
            data["required_reason_codes"], "required_reason_codes"
        ),
        max_model_calls=_nonnegative_integer(
            data["max_model_calls"], "max_model_calls"
        ),
        max_total_tokens=_nonnegative_integer(
            data["max_total_tokens"], "max_total_tokens"
        ),
        max_skill_steps=_nonnegative_integer(
            data["max_skill_steps"], "max_skill_steps"
        ),
    )


def _parse_factory_result(raw: object) -> FrozenFactoryResult:
    data = _object(raw, "factory_result")
    _keys(
        data,
        required={"query_kind", "status"},
        optional={"reason_codes", "evidence_refs", "record_count"},
        label="factory_result",
    )
    return FrozenFactoryResult(
        query_kind=FactoryQueryKind(_string(data["query_kind"], "query_kind")),
        status=FactoryDataStatus(_string(data["status"], "status")),
        reason_codes=_string_list(data.get("reason_codes", []), "reason_codes"),
        evidence_refs=_string_list(data.get("evidence_refs", []), "evidence_refs"),
        record_count=_nonnegative_integer(data.get("record_count", 0), "record_count"),
    )


def _object(raw: object, label: str) -> dict[str, object]:
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise ValueError(f"{label} must be a JSON object.")
    return cast(dict[str, object], raw)


def _object_list(raw: object, label: str) -> tuple[dict[str, object], ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a JSON array.")
    return tuple(_object(item, label) for item in cast(list[object], raw))


def _string(raw: object, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    return raw


def _string_list(raw: object, label: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a JSON string array.")
    return tuple(_string(item, label) for item in cast(list[object], raw))


def _integer(raw: object, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{label} must be an integer.")
    return raw


def _nonnegative_integer(raw: object, label: str) -> int:
    value = _integer(raw, label)
    if value < 0:
        raise ValueError(f"{label} must not be negative.")
    return value


def _keys(
    data: dict[str, object],
    *,
    required: set[str],
    optional: set[str],
    label: str,
) -> bool:
    missing = required - data.keys()
    unknown = data.keys() - required - optional
    if missing or unknown:
        raise ValueError(
            f"{label} has invalid keys; missing={sorted(missing)}, unknown={sorted(unknown)}."
        )
    return False

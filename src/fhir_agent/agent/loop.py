"""The agent's tool-use loop (SRS-012 to SRS-015, SRS-017; architecture.md section 4.3.8).

Every exit path returns a ``FinalAnswer`` (a refusal is a valid outcome, SRS-014) and a
complete ``RunRecord`` (SRS-017). All decision state (retrieved references, bound patient,
call count) lives in one run, so nothing leaks from one run to the next (SRS-013).
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final

import anyio

from fhir_agent import __version__
from fhir_agent.agent.answer import (
    SUBMIT_ANSWER,
    AnswerCheck,
    FinalAnswer,
    RefusalCause,
    check_answer,
    refusal,
)
from fhir_agent.agent.guards import PatientBinding, references_in_result
from fhir_agent.agent.prompts import load_system_prompt
from fhir_agent.agent.record import (
    AnswerCheckRecord,
    ProviderErrorRecord,
    RunRecord,
    ToolCallRecord,
    TurnRecord,
    sha256_text,
    tools_digest,
)
from fhir_agent.agent.session import ToolSession, ToolTransportError
from fhir_agent.interactions.table import TABLE_SHA256
from fhir_agent.llm.types import (
    LLMProvider,
    LLMTurn,
    ProviderError,
    StopKind,
    TokenUsage,
    ToolCall,
    ToolOutcome,
    ToolSpec,
)
from fhir_agent.tools.result import ErrorCause, ToolError, ToolResult, dumps
from fhir_agent.tools.scope import InvalidArgumentError, validate_patient_id

QUESTION_MAX_CHARS: Final = 4000

_STOP_CAUSES: Final = {
    StopKind.REFUSAL: RefusalCause.SAFETY_REFUSAL,
    StopKind.MAX_TOKENS: RefusalCause.MAX_TOKENS,
    StopKind.CONTEXT_WINDOW: RefusalCause.CONTEXT_WINDOW,
    StopKind.OTHER: RefusalCause.UNEXPECTED_STOP,
}


@dataclass(frozen=True)
class RunResult:
    answer: FinalAnswer
    record: RunRecord


def _status_of(text: str) -> str | None:
    try:
        body = json.loads(text)
    except ValueError:
        return None
    status = body.get("status") if isinstance(body, dict) else None
    return status if isinstance(status, str) else None


def _list_counts(text: str) -> tuple[int | None, bool | None]:
    """``total`` and ``complete`` of an ``ok`` envelope, else ``None`` (SRS-023, OP-009)."""
    try:
        body = json.loads(text)
    except ValueError:
        return None, None
    if not isinstance(body, dict) or body.get("status") != "ok":
        return None, None
    total, complete = body.get("total"), body.get("complete")
    return (
        total if isinstance(total, int) and not isinstance(total, bool) else None,
        complete if isinstance(complete, bool) else None,
    )


def _error_envelope(tool: str, patient_id: str | None, cause: ErrorCause, detail: str) -> str:
    """Error envelope built by the agent for a call it did not send (SRS-015)."""
    result = ToolResult(tool, patient_id, {}, (), None, 0, error=ToolError(cause, detail))
    return dumps(result)


class _Done(Exception):
    """Internal: the run ends with this answer."""

    def __init__(self, final: FinalAnswer) -> None:
        super().__init__()
        self.final = final


class Agent:
    """One agent: a provider, a tool session and a prompt. Runs are sequential."""

    def __init__(
        self,
        provider: LLMProvider,
        tools: ToolSession,
        *,
        reference_date: date | None = None,
        system_prompt: str | None = None,
        fhir_base_url: str | None = None,
    ) -> None:
        self._provider = provider
        self._session = tools
        # SRS-023: exactly one of the cohort reference date and a verbatim prompt (tests only).
        if (reference_date is None) == (system_prompt is None):
            raise ValueError("give exactly one of reference_date and system_prompt")
        self._reference_date = reference_date
        if reference_date is not None:
            self._prompt = load_system_prompt(reference_date)
        else:
            assert system_prompt is not None
            self._prompt = system_prompt
        self._fhir_base_url = fhir_base_url
        self._specs: tuple[ToolSpec, ...] | None = None
        self._tools_sha256 = ""
        self._lock = anyio.Lock()

    async def _tool_specs(self) -> tuple[ToolSpec, ...]:
        if self._specs is None:
            specs = (*await self._session.list_tools(), SUBMIT_ANSWER)
            self._tools_sha256 = tools_digest(specs)
            self._specs = specs
        return self._specs

    async def run(self, question: str) -> RunResult:
        """Run one question to a final answer or a refusal."""
        if not question.strip() or len(question.strip()) > QUESTION_MAX_CHARS:
            raise ValueError(f"question must have 1 to {QUESTION_MAX_CHARS} characters")
        async with self._lock:
            return await self._run(question)

    async def _run(self, question: str) -> RunResult:
        specs = await self._tool_specs()
        settings = self._provider.settings
        started_at = datetime.now(UTC).isoformat()
        t0 = time.monotonic()
        turns: list[TurnRecord] = []
        calls: list[ToolCallRecord] = []
        retrieved: set[str] = set()
        binding = PatientBinding()
        usage = TokenUsage()
        raw_answer: Any = None
        check_record: AnswerCheckRecord | None = None
        provider_error: ProviderErrorRecord | None = None
        known = {s.name for s in specs}

        conv = self._provider.start(self._prompt, specs, question)
        try:
            while True:
                try:
                    turn = await conv.next_turn()
                except ProviderError as exc:
                    provider_error = ProviderErrorRecord(
                        exc.error_type, exc.status_code, exc.request_id
                    )
                    raise _Done(refusal(RefusalCause.PROVIDER_ERROR)) from None
                usage = usage + turn.usage
                turns.append(_turn_record(len(turns), turn))
                cause = _STOP_CAUSES.get(turn.stop)
                if cause is not None:
                    raise _Done(refusal(cause))

                submits = [c for c in turn.tool_calls if c.name == SUBMIT_ANSWER.name]
                if submits:
                    raw_answer = submits[0].arguments
                    if len(turn.tool_calls) == 1:
                        check = check_answer(raw_answer, frozenset(retrieved))
                    else:
                        check = AnswerCheck(
                            refusal(RefusalCause.MALFORMED_ANSWER),
                            False,
                            (),
                            "submit_answer must be the only call of its response",
                        )
                    check_record = AnswerCheckRecord(
                        check.accepted, check.ungrounded, check.detail, check.discarded
                    )
                    raise _Done(check.final)
                if not turn.tool_calls:
                    raise _Done(refusal(RefusalCause.NO_FINAL_ANSWER))

                outcomes: list[ToolOutcome] = []
                for call in turn.tool_calls:
                    if len(calls) == settings.max_tool_calls:
                        raise _Done(refusal(RefusalCause.TOOL_CALL_LIMIT))
                    outcome, call_record = await self._execute(
                        call, len(calls), len(turns) - 1, known, binding, retrieved
                    )
                    calls.append(call_record)
                    if outcome is None:
                        raise _Done(refusal(RefusalCause.TOOL_TRANSPORT))
                    outcomes.append(outcome)
                conv.add_tool_outcomes(outcomes)
        except _Done as done:
            final = done.final
        run_record = RunRecord(
            run_id=uuid.uuid4().hex,
            software_version=__version__,
            started_at=started_at,
            duration_s=round(time.monotonic() - t0, 3),
            question=question,
            reference_date=(
                None if self._reference_date is None else self._reference_date.isoformat()
            ),
            provider=self._provider.provider_name,
            settings=settings.to_json(),
            system_prompt_sha256=sha256_text(self._prompt),
            tools_sha256=self._tools_sha256,
            interaction_table_sha256=TABLE_SHA256,
            tool_names=tuple(s.name for s in specs),
            mcp_transport=self._session.transport,
            fhir_base_url=self._fhir_base_url,
            turns=tuple(turns),
            tool_calls=tuple(calls),
            bound_patient_id=binding.bound,
            retrieved_references=tuple(sorted(retrieved)),
            raw_answer=raw_answer,
            answer_check=check_record,
            accepted_answer=final,
            provider_error=provider_error,
            usage_total=usage,
        )
        return RunResult(final, run_record)

    async def _execute(
        self,
        call: ToolCall,
        index: int,
        turn: int,
        known: set[str],
        binding: PatientBinding,
        retrieved: set[str],
    ) -> tuple[ToolOutcome | None, ToolCallRecord]:
        """Run one call; ``None`` outcome means the transport failed (SRS-014)."""
        started = time.monotonic()
        blocked: str | None = None
        text = ""
        is_error = False
        sent = False
        if call.name not in known:
            blocked = "unknown_tool"
            text = _error_envelope(
                call.name, None, ErrorCause.INVALID_ARGUMENT, f"unknown tool {call.name!r}"
            )
            is_error = True
        else:
            detail = binding.check(call.name, call.arguments)
            if detail is not None:
                blocked = "patient_mismatch"
                try:
                    requested: str | None = validate_patient_id(call.arguments.get("patient_id"))
                except InvalidArgumentError:  # unreachable: the guard validated it
                    requested = None
                text = _error_envelope(call.name, requested, ErrorCause.PATIENT_MISMATCH, detail)
                is_error = True
        outcome: ToolOutcome | None
        if blocked is None:
            sent = True
            try:
                text, is_error = await self._session.call_tool(call.name, call.arguments)
            except ToolTransportError:
                outcome = None
                text, is_error = "", True
            else:
                retrieved |= references_in_result(text)
                outcome = ToolOutcome(call.call_id, text, is_error)
        else:
            outcome = ToolOutcome(call.call_id, text, True)
        total, complete = _list_counts(text)
        record = ToolCallRecord(
            index=index,
            turn=turn,
            call_id=call.call_id,
            name=call.name,
            arguments=call.arguments,
            sent=sent,
            blocked=blocked,
            is_error=is_error,
            status=_status_of(text),
            total=total,
            complete=complete,
            result_sha256=sha256_text(text),
            result_chars=len(text),
            references=tuple(sorted(references_in_result(text))) if sent else (),
            duration_s=round(time.monotonic() - started, 3),
        )
        return outcome, record


def _turn_record(index: int, turn: LLMTurn) -> TurnRecord:
    return TurnRecord(
        index,
        turn.raw_stop_reason if turn.raw_stop_reason is not None else str(turn.stop),
        turn.text,
        turn.served_model,
        turn.request_id,
        turn.usage,
    )

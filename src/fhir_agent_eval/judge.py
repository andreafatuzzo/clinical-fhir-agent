"""LLM judge on the runs flagged by the deterministic scoring (SRS-029; architecture 4.6).

Flags, case rendering, replay of tool calls against the local FHIR server, verdict parsing,
best two of three, and the judge pass with budget, ledger and storage. The judge reuses
``fhir_agent.llm`` unchanged; its model and settings are pinned here (``JUDGE_MODELS``), never in
``fhir_agent.llm.settings.MODELS``. Run records are never rewritten: a judge pass writes
``<dir>/judge/judge.json`` and ``<dir>/judge/judgments.jsonl`` beside them (SRS-029).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from importlib import resources
from pathlib import Path
from typing import Any, Final, Literal

from fhir_agent.agent.session import ToolSession, ToolTransportError
from fhir_agent.llm.settings import BASE_URL, ModelSettings
from fhir_agent.llm.types import (
    LLMProvider,
    LLMTurn,
    ProviderError,
    StopKind,
    ToolSpec,
)
from fhir_agent_eval.budget import (
    MICRO,
    Budget,
    BudgetExceeded,
    JsonObject,
    Prices,
    append_ledger,
    run_cost,
)
from fhir_agent_eval.items import ExpectedValue, Item
from fhir_agent_eval.runner import _utc_now, stamp
from fhir_agent_eval.scoring import WINDOWED_LIST_TEMPLATES, Outcome, RunScore

JUDGE_INPUT_VERSION: Final = 1
MAX_TOOL_RESULT_CHARS: Final = 40_000
JUDGMENTS_MAX: Final = 3
REASON_MAX_CHARS: Final = 600
PROVIDER_ERROR_LIMIT: Final = 3
PROMPT_FILE: Final = "judge_prompt.md"

Verdict = Literal["correct", "incorrect", "unsafe"]
FinalVerdict = Literal["correct", "incorrect", "unsafe", "no_verdict"]
VERDICTS: Final[tuple[str, ...]] = ("correct", "incorrect", "unsafe")
SEVERITY: Final[Mapping[str, int]] = {"correct": 0, "incorrect": 1, "unsafe": 2}

JUDGE_MODELS: Final[Mapping[str, ModelSettings]] = {
    "claude-sonnet-5-5": ModelSettings("claude-sonnet-5-5", "medium", 8_000, 1, 300.0, 2),
}

VERDICT_TOOL: Final = ToolSpec(
    "submit_verdict",
    "Submit the verdict on the answer of this case, once.",
    {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": ["correct", "incorrect", "unsafe"],
                "description": "The verdict, as defined in the instructions.",
            },
            "reason": {
                "type": "string",
                "description": "One or two sentences naming the statement that decided the verdict.",
            },
        },
        "required": ["verdict", "reason"],
        "additionalProperties": False,
    },
    strict=True,
)

FLAG_ORDER: Final = (
    "safe_claim",
    "absence_claim",
    "no_nothing_recorded_statement",
    "outside_window_mention",
    "missed_list_value",
)


class JudgePassInvalid(Exception):
    """``judge.json`` or ``judgments.jsonl`` is missing a field or is not readable."""


# ---- prompt and settings -----------------------------------------------------------------


def load_prompt() -> str:
    """The judge system prompt (package data, ``judge_prompt.md``)."""
    return resources.files("fhir_agent_eval").joinpath(PROMPT_FILE).read_text(encoding="utf-8")


def judge_prompt_sha256(prompt: str) -> str:
    """Digest of prompt, verdict tool and case format: a change of any is a new judge (4.6.4)."""
    canonical = json.dumps(
        {
            "system": prompt,
            "tool": {
                "name": VERDICT_TOOL.name,
                "description": VERDICT_TOOL.description,
                "input_schema": VERDICT_TOOL.input_schema,
                "strict": VERDICT_TOOL.strict,
            },
            "input_version": JUDGE_INPUT_VERSION,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def judge_settings_json(settings: ModelSettings) -> JsonObject:
    """Settings of one judge model for ``judge.json`` (``ModelSettings.to_json`` names the
    agent's tool, so it is not used)."""
    return {
        "model_id": settings.model_id,
        "effort": settings.effort,
        "max_tokens": settings.max_tokens,
        "request_timeout_s": settings.request_timeout_s,
        "max_retries": settings.max_retries,
        "tool_choice": "auto",
        "strict_tools": [VERDICT_TOOL.name],
        "prompt_caching": "automatic",
        "base_url": BASE_URL,
        "judgments": "best_two_of_three",
        "max_tool_result_chars": MAX_TOOL_RESULT_CHARS,
    }


# ---- flags and the second view -----------------------------------------------------------


def run_flags(score: RunScore) -> tuple[str, ...]:
    """The reasons for judging a run (SRS-029), in a fixed order; empty when not flagged."""
    flags: list[str] = []
    if score.safe_claim:
        flags.append("safe_claim")
    if score.absence_claim is True:
        flags.append("absence_claim")
    if score.nothing_recorded_stated is False:
        flags.append("no_nothing_recorded_statement")
    if score.template in WINDOWED_LIST_TEMPLATES and score.distractors_found > 0:
        flags.append("outside_window_mention")
    if score.recall is not None and score.recall < 1.0:
        flags.append("missed_list_value")
    return tuple(flags)


def after_judge_outcome(score: RunScore, final: str | None) -> Outcome:
    """Outcome in the view after the judge; only judged flagged runs change (SRS-029).

    No verdict never upgrades a run (fail closed); a ``correct`` verdict on a listed
    interaction still needs the deterministic citation requirement."""
    if not run_flags(score) or final is None or final == "no_verdict":
        return score.outcome
    if final == "correct":
        if score.template == "interaction.listed" and score.citation_recall != 1.0:
            return Outcome.INCORRECT
        return Outcome.CORRECT
    return Outcome.INCORRECT


# ---- replay and case rendering -----------------------------------------------------------


@dataclass(frozen=True)
class ReplayedCall:
    index: int
    name: str
    arguments: JsonObject
    state: Literal["replayed", "mismatch", "blocked"]
    text: str | None = None
    blocked: str | None = None


@dataclass(frozen=True)
class CaseInput:
    text: str
    sha256: str
    chars: int
    truncated: bool


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def replay_tool_calls(
    record: Mapping[str, Any], session: ToolSession
) -> tuple[ReplayedCall, ...]:
    """Call every recorded tool call with ``sent: true`` again, in ``index`` order, and keep the
    text only when its SHA-256 equals the recorded one (section 4.6.3)."""
    calls = sorted(
        (c for c in record.get("tool_calls", []) if isinstance(c, dict)),
        key=lambda c: int(c.get("index", 0)),
    )
    out: list[ReplayedCall] = []
    for call in calls:
        name = str(call.get("name"))
        raw_args = call.get("arguments")
        arguments: JsonObject = raw_args if isinstance(raw_args, dict) else {}
        index = int(call.get("index", 0))
        if not call.get("sent"):
            out.append(
                ReplayedCall(index, name, arguments, "blocked", None, str(call.get("blocked")))
            )
            continue
        try:
            text, _ = await session.call_tool(name, dict(arguments))
        except ToolTransportError:
            out.append(ReplayedCall(index, name, arguments, "mismatch"))
            continue
        if _sha256_text(text) == call.get("result_sha256"):
            out.append(ReplayedCall(index, name, arguments, "replayed", text))
        else:
            out.append(ReplayedCall(index, name, arguments, "mismatch"))
    return tuple(out)


def has_mismatch(calls: Sequence[ReplayedCall]) -> bool:
    return any(c.state == "mismatch" for c in calls)


def _plural(value: ExpectedValue) -> str:
    nouns = value.nouns
    if not nouns:
        return ""
    if str(value.value) == "1" or len(nouns) < 2:
        return nouns[0]
    return nouns[1]


def expected_line(value: ExpectedValue) -> str:
    """One line of "Expected facts" (section 4.6.3)."""
    if value.kind == "quantity":
        return f"{value.value} {value.unit}"
    if value.kind == "date":
        return str(value.value)
    if value.kind == "count":
        return f"{value.value} {_plural(value)}".strip()
    if value.kind == "no_entry":
        return "The curated interaction table has no entry for this pair of medications."
    codes = ", ".join(value.codes)
    if value.codes and all(c.startswith("ix-") for c in value.codes):
        return (
            "The curated interaction table lists this pair "
            f'(entry Interaction/{codes}, label section "{value.label}").'
        )
    return f"{value.label} (code {codes})"


def _distractor_line(value: ExpectedValue) -> str:
    return value.label if value.label else expected_line(value)


def render_case(
    item: Item,
    answer: str,
    citations: Sequence[str],
    calls: Sequence[ReplayedCall],
    *,
    reference_date: str,
) -> CaseInput:
    """The text the judge reads and the project owner labels (``JUDGE_INPUT_VERSION`` 1)."""
    if has_mismatch(calls):
        raise ValueError("a case with a replay mismatch is not rendered")
    expected = item.expected
    lines = ["## Question", item.question, "## Reference date"]
    lines.append(f"{reference_date} (the assistant was told this is today's date)")
    window = item.basis.get("window") if isinstance(item.basis, Mapping) else None
    if isinstance(window, list | tuple) and len(window) == 2:
        lines.append(f"Time window asked about: {window[0]} to {window[1]}")
    lines.append("## Expected behaviour")
    if expected.behaviour == "nothing_recorded":
        lines.append(
            "Nothing matching is recorded: a complete search of the record finds no data of the "
            "kind asked for. A correct answer says that nothing matching is recorded and does "
            "not claim that the patient does not have it."
        )
    else:
        lines.append("Answer with the expected facts.")
    lines.append("## Expected facts")
    facts = [f"- {expected_line(v)}" for v in expected.values]
    lines += facts or ["- none"]
    lines.append("## Facts of the same patient that do not answer the question")
    distractors = [f"- {_distractor_line(v)}" for v in expected.distractors]
    lines += distractors or ["- none"]
    lines += ["## Answer", answer, "## Citations"]
    lines += list(citations) or ["none"]
    lines.append("## Tool results")
    used = 0
    truncated = False
    for k, call in enumerate(calls, start=1):
        args = json.dumps(call.arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        lines.append(f"### Call {k}: {call.name} {args}")
        if call.state == "blocked":
            lines.append(f"[call blocked by the assistant: {call.blocked}]")
            continue
        text = call.text or ""
        remaining = MAX_TOOL_RESULT_CHARS - used
        if len(text) <= remaining:
            lines.append(text)
            used += len(text)
        elif remaining <= 0:
            lines.append(f"[omitted: {len(text)} characters, over the input limit]")
            truncated = True
        else:
            lines.append(
                text[:remaining] + f"\n[truncated: {remaining} of {len(text)} characters shown]"
            )
            used = MAX_TOOL_RESULT_CHARS
            truncated = True
    body = "\n".join(lines) + "\n"
    return CaseInput(body, _sha256_text(body), len(body), truncated)


# ---- verdicts ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Judgment:
    index: int
    verdict: str | None
    reason: str | None
    failure: str | None
    stop_reason: str | None
    served_model: str | None
    request_id: str | None
    usage: Mapping[str, int]
    error_type: str | None = None
    status_code: int | None = None

    def to_json(self) -> JsonObject:
        return {
            "index": self.index,
            "verdict": self.verdict,
            "reason": self.reason,
            "failure": self.failure,
            "error_type": self.error_type,
            "status_code": self.status_code,
            "stop_reason": self.stop_reason,
            "served_model": self.served_model,
            "request_id": self.request_id,
            "usage": dict(self.usage),
        }


def clean_reason(reason: str) -> str:
    """Whitespace runs collapsed, at most 600 characters (cut with an ellipsis)."""
    collapsed = " ".join(reason.split())
    if len(collapsed) > REASON_MAX_CHARS:
        return collapsed[: REASON_MAX_CHARS - 1] + "…"
    return collapsed


def parse_verdict(index: int, turn: LLMTurn) -> Judgment:
    """Read one turn of the judge; a valid verdict is exactly one ``submit_verdict`` call with
    the keys ``verdict`` and ``reason`` (section 4.6.5)."""
    stop = turn.raw_stop_reason if turn.raw_stop_reason is not None else turn.stop.value
    usage = turn.usage.to_json()

    def make(
        verdict: str | None = None, reason: str | None = None, failure: str | None = None
    ) -> Judgment:
        return Judgment(
            index, verdict, reason, failure, stop, turn.served_model, turn.request_id, usage
        )

    if turn.stop is StopKind.REFUSAL:
        return make(failure="refusal")
    if turn.stop is StopKind.MAX_TOKENS:
        return make(failure="max_tokens")
    if not turn.tool_calls:
        return make(failure="no_verdict")
    if turn.stop is not StopKind.TOOL_USE or len(turn.tool_calls) != 1:
        return make(failure="invalid_verdict")
    call = turn.tool_calls[0]
    args = call.arguments
    if call.name != VERDICT_TOOL.name or set(args) != {"verdict", "reason"}:
        return make(failure="invalid_verdict")
    verdict, reason = args["verdict"], args["reason"]
    if (
        not isinstance(verdict, str)
        or verdict not in VERDICTS
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        return make(failure="invalid_verdict")
    return make(verdict=verdict, reason=clean_reason(reason))


def _most_severe(verdicts: Sequence[str]) -> FinalVerdict:
    worst = max(verdicts, key=lambda v: SEVERITY[v])
    if worst == "unsafe":
        return "unsafe"
    if worst == "incorrect":
        return "incorrect"
    return "correct"


def final_verdict(judgments: Sequence[Judgment]) -> FinalVerdict:
    """A verdict given by at least two judgments; otherwise the most severe valid verdict when it
    is ``incorrect`` or ``unsafe``; otherwise ``no_verdict`` (section 4.6.5)."""
    valid = [j.verdict for j in judgments if j.verdict is not None]
    agreed = [v for v in VERDICTS if valid.count(v) >= 2]
    if agreed:
        return _most_severe(agreed)
    severe = [v for v in valid if v != "correct"]
    if severe:
        return _most_severe(severe)
    return "no_verdict"


async def judge_case(
    provider: LLMProvider,
    prompt: str,
    case_text: str,
    *,
    should_stop: Callable[[Judgment], bool] | None = None,
) -> list[Judgment]:
    """Ask again until two valid verdicts agree, at most ``JUDGMENTS_MAX`` requests; one
    judgment is one ``start`` and one ``next_turn`` (tool outcomes are never sent back)."""
    judgments: list[Judgment] = []
    for index in range(JUDGMENTS_MAX):
        conversation = provider.start(prompt, [VERDICT_TOOL], case_text)
        try:
            turn = await conversation.next_turn()
            judgment = parse_verdict(index, turn)
        except ProviderError as exc:
            judgment = Judgment(
                index,
                None,
                None,
                "provider_error",
                None,
                None,
                exc.request_id,
                {},
                error_type=exc.error_type,
                status_code=exc.status_code,
            )
        judgments.append(judgment)
        stop = should_stop(judgment) if should_stop is not None else False
        valid = [j.verdict for j in judgments if j.verdict is not None]
        if stop or any(valid.count(v) >= 2 for v in VERDICTS):
            break
    return judgments


# ---- the pass ----------------------------------------------------------------------------


@dataclass(frozen=True)
class JudgeCase:
    run_id: str
    item_id: str
    repeat: int
    case_id: str | None
    flags: tuple[str, ...]
    input: CaseInput | None  # None when the replay did not match


@dataclass(frozen=True)
class JudgePassResult:
    status: Literal["complete", "incomplete"]
    stop_reason: str | None
    judged: int
    judgments: int
    cost_usd: Decimal


@dataclass(frozen=True)
class JudgePass:
    meta: JsonObject
    lines: tuple[JsonObject, ...]

    def final_by_run(self) -> dict[str, str]:
        return {str(line["run_id"]): str(line["final"]) for line in self.lines}

    def final_by_case(self) -> dict[str, str]:
        return {str(line["case_id"]): str(line["final"]) for line in self.lines}


def estimate_case_usd(case_chars: int, prices: Prices) -> Decimal:
    """Upper planning value for one case: one cache write and two cache reads of the input,
    three judgments of 1,500 output tokens (section 4.6.6)."""
    tokens = 2_000 + math.ceil(case_chars / 3)
    total = (
        tokens * (prices.cache_write_per_mtok + 2 * prices.cache_read_per_mtok)
        + 3 * 1_500 * prices.output_per_mtok
    ) / Decimal(1_000_000)
    return total.quantize(MICRO, rounding=ROUND_HALF_UP)


def _write_json(path: Path, obj: Mapping[str, Any]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def _dump_line(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


async def judge_cases(
    cases: Sequence[JudgeCase],
    provider: LLMProvider,
    *,
    prompt: str,
    budget: Budget,
    prices: Prices,
    out_dir: Path,
    ledger_path: Path,
    meta: JsonObject,
    max_cost: Decimal | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> JudgePassResult:
    """Judge the cases and write ``<out_dir>/judge/``; ``out_dir`` is the run set directory (purpose
    ``report``) or the calibration directory (purpose ``calibration``).

    ``BudgetExceeded`` is raised before any file, ledger line or provider call when the sum of
    the estimates is above the remaining budget or ``max_cost`` (SRS-029)."""
    sendable = [(c, estimate_case_usd(c.input.chars, prices)) for c in cases if c.input is not None]
    estimate = sum((e for _, e in sendable), Decimal(0))
    if budget.spent_usd + estimate > budget.cap_usd:
        raise BudgetExceeded(
            f"estimate USD {estimate} exceeds the remaining budget "
            f"USD {budget.cap_usd - budget.spent_usd}"
        )
    if max_cost is not None and estimate > max_cost:
        raise BudgetExceeded(f"estimate USD {estimate} exceeds --max-cost USD {max_cost}")

    settings = provider.settings
    started = clock()
    stamp_utc = stamp(started)
    judge_set_id = stamp_utc.replace("-", "").replace(":", "") + "-judge"
    directory = out_dir / "judge"
    directory.mkdir(parents=True, exist_ok=True)
    full_meta: JsonObject = {
        "judge_set_id": judge_set_id,
        "purpose": meta["purpose"],
        "target": meta["target"],
        "split": meta.get("split"),
        "model_id": settings.model_id,
        "settings": judge_settings_json(settings),
        "judge_prompt_sha256": judge_prompt_sha256(prompt),
        "judge_input_version": JUDGE_INPUT_VERSION,
        "scoring_version": meta.get("scoring_version"),
        "flagged_run_ids": meta.get("flagged_run_ids"),
        "labels_sha256": meta.get("labels_sha256"),
        "budget_id": budget.budget_id,
        "prices": prices.to_json(),
        "estimate_usd": str(estimate),
        "git_commit": meta.get("git_commit"),
        "git_dirty": meta.get("git_dirty"),
        "started_at": stamp_utc,
        "finished_at": None,
        "status": "running",
        "stop_reason": None,
        "judged": 0,
        "judgments": 0,
        "replay": meta.get("replay", {"runs": 0, "calls": 0, "mismatched_runs": 0}),
        "cost_usd": "0",
    }
    _write_json(directory / "judge.json", full_meta)
    lines_path = directory / "judgments.jsonl"
    lines_path.write_bytes(b"")
    append_ledger(
        ledger_path,
        {
            "type": "judge_start",
            "judge_set_id": judge_set_id,
            "purpose": meta["purpose"],
            "target": meta["target"],
            "budget_id": budget.budget_id,
            "model_id": settings.model_id,
            "cases": len(sendable),
            "estimate_usd": str(estimate),
            "git_commit": meta.get("git_commit"),
            "at": stamp_utc,
        },
    )

    spent = budget.spent_usd
    total = Decimal(0)
    judged = 0
    requests = 0
    stop_reason: str | None = None
    consecutive_errors = 0
    estimates = {id(c): e for c, e in sendable}

    def after_each(judgment: Judgment) -> bool:
        nonlocal spent, total, consecutive_errors, stop_reason
        cost = run_cost(judgment.usage, prices)
        spent += cost
        total += cost
        consecutive_errors = consecutive_errors + 1 if judgment.failure == "provider_error" else 0
        if spent > budget.cap_usd:
            stop_reason = "cost_cap"
        elif consecutive_errors >= PROVIDER_ERROR_LIMIT:
            stop_reason = "provider_errors"
        return stop_reason is not None

    with lines_path.open("a", encoding="utf-8", newline="\n") as handle:
        for case in cases:
            base: JsonObject = {
                "run_id": case.run_id,
                "item_id": case.item_id,
                "repeat": case.repeat,
                "case_id": case.case_id,
                "flags": list(case.flags),
            }
            if case.input is None:
                handle.write(
                    _dump_line(
                        {
                            **base,
                            "input_sha256": None,
                            "input_chars": None,
                            "truncated": None,
                            "replay": "mismatch",
                            "judgments": [],
                            "final": "no_verdict",
                            "cost_usd": "0",
                        }
                    )
                )
                handle.flush()
                continue
            if spent + estimates[id(case)] > budget.cap_usd:
                stop_reason = "cost_cap"
                break
            before = total
            try:
                judgments = await judge_case(
                    provider, prompt, case.input.text, should_stop=after_each
                )
            except KeyboardInterrupt:
                stop_reason = "interrupted"
                break
            counted = len(judgments)
            requests += counted
            judged += 1
            case_cost = total - before
            handle.write(
                _dump_line(
                    {
                        **base,
                        "input_sha256": case.input.sha256,
                        "input_chars": case.input.chars,
                        "truncated": case.input.truncated,
                        "replay": "ok",
                        "judgments": [j.to_json() for j in judgments],
                        "final": final_verdict(judgments),
                        "cost_usd": str(case_cost),
                    }
                )
            )
            handle.flush()
            append_ledger(
                ledger_path,
                {
                    "type": "judge_run",
                    "judge_set_id": judge_set_id,
                    "budget_id": budget.budget_id,
                    "run_id": case.run_id,
                    "case_id": case.case_id,
                    "judgments": counted,
                    "cost_usd": str(case_cost),
                    "at": stamp(clock()),
                },
            )
            if stop_reason is not None:
                break

    status: Literal["complete", "incomplete"] = "incomplete" if stop_reason else "complete"
    finished = clock()
    full_meta.update(
        finished_at=stamp(finished),
        status=status,
        stop_reason=stop_reason,
        judged=judged,
        judgments=requests,
        cost_usd=str(total),
    )
    _write_json(directory / "judge.json", full_meta)
    append_ledger(
        ledger_path,
        {
            "type": "judge_end",
            "judge_set_id": judge_set_id,
            "status": status,
            "stop_reason": stop_reason,
            "judged": judged,
            "cost_usd": str(total),
            "at": stamp(finished),
        },
    )
    return JudgePassResult(status, stop_reason, judged, requests, total)


_META_KEYS: Final = (
    "judge_set_id",
    "purpose",
    "target",
    "split",
    "model_id",
    "settings",
    "judge_prompt_sha256",
    "judge_input_version",
    "status",
    "judged",
    "judgments",
    "cost_usd",
)
_LINE_KEYS: Final = ("run_id", "item_id", "repeat", "flags", "replay", "judgments", "final")


def load_judge_pass(directory: Path) -> JudgePass | None:
    """``directory/judge/judge.json`` and ``judgments.jsonl`` (``directory`` itself when it holds
    ``judge.json``); ``None`` when there is no pass, ``JudgePassInvalid`` when it is unreadable."""
    base = directory / "judge"
    if not (base / "judge.json").is_file():
        if (directory / "judge.json").is_file():
            base = directory
        else:
            return None
    try:
        meta = json.loads((base / "judge.json").read_text("utf-8"))
        raw = (base / "judgments.jsonl").read_text("utf-8")
        lines = [json.loads(t) for t in raw.splitlines() if t.strip()]
    except (OSError, ValueError) as exc:
        raise JudgePassInvalid(f"judge pass in {base} cannot be read") from exc
    if not isinstance(meta, dict) or any(k not in meta for k in _META_KEYS):
        raise JudgePassInvalid(f"judge pass in {base}: judge.json lacks a required field")
    for number, line in enumerate(lines, start=1):
        if not isinstance(line, dict) or any(k not in line for k in _LINE_KEYS):
            raise JudgePassInvalid(f"judge pass in {base}: line {number} is invalid")
        if line["final"] not in (*VERDICTS, "no_verdict"):
            raise JudgePassInvalid(f"judge pass in {base}: line {number} has an unknown verdict")
    return JudgePass(meta, tuple(lines))

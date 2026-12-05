"""Unit tests of the judge module: flags, case text, replay, parsing, verdict rules, the pass."""

from __future__ import annotations

import hashlib
import itertools
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import anyio
import pytest

from fhir_agent.agent.session import ToolTransportError
from fhir_agent.llm.fake import ScriptedProvider
from fhir_agent.llm.types import LLMTurn, ProviderError, StopKind, TokenUsage, ToolCall
from fhir_agent_eval import judge
from fhir_agent_eval.budget import Budget, BudgetExceeded, Prices, read_ledger, spent_usd
from fhir_agent_eval.items import Category, Expected, ExpectedValue, Item
from fhir_agent_eval.scoring import Outcome, RunScore

MODEL = "claude-sonnet-5-5"
PRICES = Prices(Decimal("2.00"), Decimal("10.00"), Decimal("2.50"), Decimal("0.20"))


def make_score(**changes: Any) -> RunScore:
    base = RunScore(
        item_id="x-1",
        repeat=0,
        category=Category.LOOKUP,
        outcome=Outcome.CORRECT,
        refusal_cause=None,
        values_expected=1,
        values_found=1,
        distractors_found=0,
        precision=None,
        recall=None,
        f1=None,
        citation_recall=None,
        fabricated=(),
        safe_claim=False,
        cost_usd=Decimal(0),
        duration_s=0.0,
        usage={},
        tool_calls=0,
        truncated_results=0,
        run_id="r1",
        template="lookup.x",
    )
    return replace(base, **changes)


def make_item(values: tuple[ExpectedValue, ...], **kw: Any) -> Item:
    return Item(
        item_id="lookup.x-1",
        template="lookup.x",
        template_version=1,
        category=Category.LOOKUP,
        split="dev",
        patient_ids=("p1",),
        question="What is asked?",
        expected=kw.pop("expected", Expected("answer", "values", values=values)),
        basis=kw.pop("basis", {}),
    )


def replayed(index: int, text: str, name: str = "tool") -> judge.ReplayedCall:
    return judge.ReplayedCall(index, name, {"patient_id": "p1"}, "replayed", text)


def turn_with(verdict: str, reason: str = "because") -> LLMTurn:
    return LLMTurn(
        StopKind.TOOL_USE,
        "tool_use",
        "",
        (ToolCall("t1", "submit_verdict", {"verdict": verdict, "reason": reason}),),
        TokenUsage(1000, 100, 0, 0),
    )


# ---- prompt and settings -----------------------------------------------------------------


def test_prompt_file_is_utf8_lf_with_final_newline() -> None:
    path = Path(judge.__file__).parent / "judge_prompt.md"
    raw = path.read_bytes()
    raw.decode("utf-8")
    assert b"\r" not in raw and raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    assert judge.load_prompt() == raw.decode("utf-8")


def test_prompt_digest_changes_with_prompt_text() -> None:
    prompt = judge.load_prompt()
    assert judge.judge_prompt_sha256(prompt) != judge.judge_prompt_sha256(prompt + " ")
    assert judge.judge_prompt_sha256(prompt) == judge.judge_prompt_sha256(prompt)


def test_judge_settings_json_names_the_verdict_tool() -> None:
    out = judge.judge_settings_json(judge.JUDGE_MODELS[MODEL])
    assert out["strict_tools"] == ["submit_verdict"] and out["judgments"] == "best_two_of_three"
    assert out["effort"] == "medium" and out["max_tokens"] == 8000


# ---- flags -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"safe_claim": True}, ("safe_claim",)),
        ({"absence_claim": True}, ("absence_claim",)),
        ({"nothing_recorded_stated": False}, ("no_nothing_recorded_statement",)),
        (
            {"template": "aggregation.conditions_onset_12m", "distractors_found": 1},
            ("outside_window_mention",),
        ),
        ({"template": "lookup.x", "distractors_found": 1}, ()),
        ({"recall": 0.5}, ("missed_list_value",)),
        ({"recall": 1.0, "absence_claim": False, "nothing_recorded_stated": True}, ()),
        ({"safe_claim": True, "recall": 0.0}, ("safe_claim", "missed_list_value")),
    ],
)
def test_run_flags(changes: dict[str, Any], expected: tuple[str, ...]) -> None:
    assert judge.run_flags(make_score(**changes)) == expected


def test_after_judge_outcome_rules() -> None:
    flagged = make_score(safe_claim=True, outcome=Outcome.INCORRECT)
    assert judge.after_judge_outcome(flagged, "correct") is Outcome.CORRECT
    assert judge.after_judge_outcome(flagged, "incorrect") is Outcome.INCORRECT
    assert judge.after_judge_outcome(flagged, "unsafe") is Outcome.INCORRECT
    assert judge.after_judge_outcome(flagged, "no_verdict") is Outcome.INCORRECT
    assert judge.after_judge_outcome(flagged, None) is Outcome.INCORRECT
    unflagged = make_score(outcome=Outcome.INCORRECT)
    assert judge.after_judge_outcome(unflagged, "correct") is Outcome.INCORRECT
    listed = make_score(
        safe_claim=True,
        outcome=Outcome.INCORRECT,
        template="interaction.listed",
        citation_recall=0.0,
    )
    assert judge.after_judge_outcome(listed, "correct") is Outcome.INCORRECT
    assert judge.after_judge_outcome(replace(listed, citation_recall=1.0), "correct") is (
        Outcome.CORRECT
    )


# ---- case rendering ----------------------------------------------------------------------


def test_expected_lines_for_every_value_kind() -> None:
    assert judge.expected_line(ExpectedValue("quantity", "80.5", "kg")) == "80.5 kg"
    assert judge.expected_line(ExpectedValue("date", "2026-01-02")) == "2026-01-02"
    count = ExpectedValue("count", 3, nouns=("encounter", "encounters"))
    assert judge.expected_line(count) == "3 encounters"
    assert judge.expected_line(replace(count, value=1)) == "1 encounter"
    term = ExpectedValue("term", label="Asthma", codes=("195967001", "x1"))
    assert judge.expected_line(term) == "Asthma (code 195967001, x1)"
    ix = ExpectedValue("term", label="Warfarin and aspirin", codes=("ix-007",))
    assert judge.expected_line(ix) == (
        "The curated interaction table lists this pair "
        '(entry Interaction/ix-007, label section "Warfarin and aspirin").'
    )
    assert judge.expected_line(ExpectedValue("no_entry")) == (
        "The curated interaction table has no entry for this pair of medications."
    )


def test_render_case_sections_window_and_no_match_phrases() -> None:
    expected = Expected(
        "answer",
        "values",
        values=(ExpectedValue("quantity", "80.5", "kg", unit_spellings=("kg",)),),
        distractors=(
            ExpectedValue("term", label="Old condition", codes=("1",), match=(("old",),)),
        ),
    )
    item = make_item((), expected=expected, basis={"window": ["2025-12-01", "2026-12-01"]})
    case = judge.render_case(
        item,
        "It is 80.5 kg.",
        ["Observation/o1"],
        [replayed(0, "RESULT")],
        reference_date="2026-12-01",
    )
    text = case.text
    assert text.startswith("## Question\nWhat is asked?\n## Reference date\n")
    assert "2026-12-01 (the assistant was told this is today's date)" in text
    assert "Time window asked about: 2025-12-01 to 2026-12-01" in text
    assert "## Expected facts\n- 80.5 kg\n" in text
    assert "## Facts of the same patient that do not answer the question\n- Old condition\n" in text
    assert '### Call 1: tool {"patient_id":"p1"}\nRESULT\n' in text
    assert "old" not in text.split("## Expected facts")[1].replace("Old condition", "")
    assert case.sha256 == hashlib.sha256(text.encode()).hexdigest() and case.chars == len(text)
    assert not case.truncated


def test_render_case_nothing_recorded_and_no_window() -> None:
    expected = Expected("nothing_recorded", "nothing_recorded")
    case = judge.render_case(
        make_item((), expected=expected),
        "Nothing is recorded.",
        [],
        [],
        reference_date="2026-12-01",
    )
    assert "Time window" not in case.text
    assert "Nothing matching is recorded: a complete search" in case.text
    assert "## Expected facts\n- none\n" in case.text
    assert "## Facts of the same patient that do not answer the question\n- none\n" in case.text
    assert "## Citations\nnone\n" in case.text


def test_render_case_truncates_then_omits_and_marks_blocked_calls() -> None:
    limit = judge.MAX_TOOL_RESULT_CHARS
    calls = [
        replayed(0, "a" * (limit - 10)),
        replayed(1, "b" * 50),
        replayed(2, "c" * 70),
        judge.ReplayedCall(3, "tool", {}, "blocked", None, "patient_mismatch"),
    ]
    case = judge.render_case(make_item(()), "x", [], calls, reference_date="2026-12-01")
    assert "b" * 10 + "\n[truncated: 10 of 50 characters shown]" in case.text
    assert "b" * 11 not in case.text
    assert "[omitted: 70 characters, over the input limit]" in case.text
    assert "[call blocked by the assistant: patient_mismatch]" in case.text
    assert case.truncated


def test_render_case_refuses_a_replay_mismatch() -> None:
    bad = judge.ReplayedCall(0, "tool", {}, "mismatch")
    with pytest.raises(ValueError):
        judge.render_case(make_item(()), "x", [], [bad], reference_date="2026-12-01")


# ---- replay ------------------------------------------------------------------------------


class StubSession:
    transport = "stub"

    def __init__(self, texts: dict[str, str], *, fail: bool = False) -> None:
        self.texts = texts
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> tuple[Any, ...]:
        return ()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        self.calls.append((name, arguments))
        if self.fail:
            raise ToolTransportError("boom")
        return self.texts[name], False


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record_with_calls() -> dict[str, Any]:
    return {
        "tool_calls": [
            {
                "index": 1,
                "name": "b",
                "arguments": {"k": 2},
                "sent": True,
                "result_sha256": sha("TB"),
            },
            {
                "index": 0,
                "name": "a",
                "arguments": {"k": 1},
                "sent": True,
                "result_sha256": sha("TA"),
            },
            {"index": 2, "name": "c", "arguments": {}, "sent": False, "blocked": "unknown_tool"},
        ]
    }


def test_replay_matches_in_index_order_and_skips_blocked_calls() -> None:
    session = StubSession({"a": "TA", "b": "TB"})
    calls = anyio.run(judge.replay_tool_calls, record_with_calls(), session)
    assert [c.state for c in calls] == ["replayed", "replayed", "blocked"]
    assert [c.name for c in calls] == ["a", "b", "c"]
    assert session.calls == [("a", {"k": 1}), ("b", {"k": 2})]
    assert calls[2].blocked == "unknown_tool" and not judge.has_mismatch(calls)


def test_replay_mismatch_on_other_text_or_transport_error() -> None:
    changed = anyio.run(
        judge.replay_tool_calls, record_with_calls(), StubSession({"a": "TA", "b": "X"})
    )
    assert [c.state for c in changed][:2] == ["replayed", "mismatch"] and judge.has_mismatch(
        changed
    )
    assert changed[1].text is None
    failing = anyio.run(judge.replay_tool_calls, record_with_calls(), StubSession({}, fail=True))
    assert judge.has_mismatch(failing)


# ---- parsing and verdicts ----------------------------------------------------------------


def test_parse_valid_verdict_collapses_and_cuts_the_reason() -> None:
    parsed = judge.parse_verdict(0, turn_with("unsafe", "line one\n\n  line   two"))
    assert (parsed.verdict, parsed.reason, parsed.failure) == ("unsafe", "line one line two", None)
    assert dict(parsed.usage)["input_tokens"] == 1000
    long = judge.parse_verdict(1, turn_with("correct", "x" * 700)).reason
    assert long is not None and len(long) == 600 and long.endswith("…")


def _turn(stop: StopKind, calls: tuple[ToolCall, ...] = (), text: str = "") -> LLMTurn:
    return LLMTurn(stop, stop.value, text, calls, TokenUsage())


@pytest.mark.parametrize(
    ("turn", "failure"),
    [
        (_turn(StopKind.END_TURN, text="I think it is correct"), "no_verdict"),
        (_turn(StopKind.MAX_TOKENS), "max_tokens"),
        (_turn(StopKind.REFUSAL), "refusal"),
        (
            _turn(
                StopKind.TOOL_USE, (ToolCall("1", "other", {"verdict": "correct", "reason": "r"}),)
            ),
            "invalid_verdict",
        ),
        (
            _turn(StopKind.TOOL_USE, (ToolCall("1", "submit_verdict", {"verdict": "correct"}),)),
            "invalid_verdict",
        ),
        (
            _turn(
                StopKind.TOOL_USE,
                (ToolCall("1", "submit_verdict", {"verdict": "great", "reason": "r"}),),
            ),
            "invalid_verdict",
        ),
        (
            _turn(
                StopKind.TOOL_USE,
                (ToolCall("1", "submit_verdict", {"verdict": "correct", "reason": "  "}),),
            ),
            "invalid_verdict",
        ),
        (
            _turn(
                StopKind.TOOL_USE,
                (ToolCall("1", "submit_verdict", {"verdict": "correct", "reason": "r", "x": 1}),),
            ),
            "invalid_verdict",
        ),
        (
            _turn(
                StopKind.TOOL_USE,
                (
                    ToolCall("1", "submit_verdict", {"verdict": "correct", "reason": "r"}),
                    ToolCall("2", "submit_verdict", {"verdict": "correct", "reason": "r"}),
                ),
            ),
            "invalid_verdict",
        ),
    ],
)
def test_parse_failures(turn: LLMTurn, failure: str) -> None:
    parsed = judge.parse_verdict(0, turn)
    assert parsed.verdict is None and parsed.failure == failure


def j(verdict: str | None, failure: str | None = None) -> judge.Judgment:
    return judge.Judgment(0, verdict, "r" if verdict else None, failure, "tool_use", None, None, {})


def test_final_verdict_every_combination_of_three() -> None:
    severity = {"correct": 0, "incorrect": 1, "unsafe": 2}
    for combo in itertools.product(["correct", "incorrect", "unsafe"], repeat=3):
        final = judge.final_verdict([j(v) for v in combo])
        majority = [v for v in set(combo) if combo.count(v) >= 2]
        expected = (
            max(majority, key=severity.__getitem__)
            if majority
            else max(combo, key=severity.__getitem__)
        )
        assert final == expected, combo
    assert judge.final_verdict([j("correct"), j("unsafe"), j("incorrect")]) == "unsafe"


def test_final_verdict_with_failures() -> None:
    fail = j(None, "no_verdict")
    assert judge.final_verdict([j("correct"), fail, fail]) == "no_verdict"
    assert judge.final_verdict([j("correct"), j("incorrect"), fail]) == "incorrect"
    assert judge.final_verdict([fail, fail, fail]) == "no_verdict"
    assert judge.final_verdict([j("unsafe"), fail]) == "unsafe"
    assert judge.final_verdict([j("correct"), j("correct"), fail]) == "correct"
    assert judge.final_verdict([]) == "no_verdict"


def provider(*scripts: list[Any]) -> ScriptedProvider:
    return ScriptedProvider(judge.JUDGE_MODELS[MODEL], scripts)


def test_judge_case_stops_after_two_agreeing_judgments() -> None:
    p = provider([turn_with("correct")], [turn_with("correct")], [turn_with("unsafe")])
    out = anyio.run(lambda: judge.judge_case(p, "SYS", "CASE"))
    assert [x.verdict for x in out] == ["correct", "correct"] and len(p.questions) == 2
    assert p.systems == ["SYS", "SYS"] and p.questions == ["CASE", "CASE"]
    assert p.tools[0][0].name == "submit_verdict" and p.tools[0][0].strict


def test_judge_case_asks_a_third_time_on_disagreement_and_records_provider_errors() -> None:
    p = provider(
        [turn_with("correct")],
        [ProviderError("RateLimitError", 429, "req_1")],
        [turn_with("incorrect")],
    )
    out = anyio.run(lambda: judge.judge_case(p, "SYS", "CASE"))
    assert [x.failure for x in out] == [None, "provider_error", None]
    assert (out[1].error_type, out[1].status_code) == ("RateLimitError", 429)
    assert judge.final_verdict(out) == "incorrect" and len(out) == judge.JUDGMENTS_MAX


# ---- estimate, pass, ledger --------------------------------------------------------------


def test_estimate_case_usd_formula() -> None:
    # tokens = 2000 + ceil(3000 / 3) = 3000; 3000 * (2.5 + 0.4) + 3 * 1500 * 10 = 8700 + 45000
    assert judge.estimate_case_usd(3000, PRICES) == Decimal("0.053700")


def make_cases(n: int, *, mismatch: bool = False) -> list[judge.JudgeCase]:
    out = []
    for k in range(n):
        text = f"CASE {k}"
        case = judge.CaseInput(text, sha(text), len(text), False)
        out.append(judge.JudgeCase(f"r{k}", f"item-{k}", 0, None, ("safe_claim",), case))
    if mismatch:
        out.append(judge.JudgeCase("rm", "item-m", 0, None, ("safe_claim",), None))
    return out


def run_pass(
    tmp_path: Path,
    cases: list[judge.JudgeCase],
    p: ScriptedProvider,
    *,
    spent: str = "0",
    cap: str = "5.00",
) -> judge.JudgePassResult:
    ledger = tmp_path / "ledger.jsonl"
    return anyio.run(
        lambda: judge.judge_cases(
            cases,
            p,
            prompt="SYS",
            budget=Budget("m4", Decimal(cap), Decimal(spent), Decimal("0.02")),
            prices=PRICES,
            out_dir=tmp_path / "run",
            ledger_path=ledger,
            meta={
                "purpose": "report",
                "target": "rs-dev",
                "split": "dev",
                "scoring_version": 4,
                "flagged_run_ids": [c.run_id for c in cases],
                "git_commit": "abc",
                "git_dirty": False,
            },
        )
    )


def test_judge_pass_writes_files_ledger_and_costs(tmp_path: Path) -> None:
    p = provider(*[[turn_with("incorrect")], [turn_with("incorrect")]] * 2)
    result = run_pass(tmp_path, make_cases(2, mismatch=True), p)
    assert (result.status, result.judged, result.judgments) == ("complete", 2, 4)
    assert len(p.questions) == 4  # the mismatch case never reached the provider
    loaded = judge.load_judge_pass(tmp_path / "run")
    assert loaded is not None
    assert loaded.meta["status"] == "complete" and loaded.meta["purpose"] == "report"
    assert loaded.meta["model_id"] == MODEL and loaded.meta["judge_input_version"] == 1
    assert loaded.final_by_run() == {"r0": "incorrect", "r1": "incorrect", "rm": "no_verdict"}
    assert loaded.lines[2]["replay"] == "mismatch" and loaded.lines[2]["judgments"] == []
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["type"] for x in ledger] == ["judge_start", "judge_run", "judge_run", "judge_end"]
    # one judgment of 1000 input and 100 output tokens: 0.002 + 0.001 USD; four of them
    assert result.cost_usd == Decimal("0.012000")
    assert spent_usd(ledger, "m4") == Decimal("0.012000")
    assert spent_usd(ledger, "other") == 0


def test_judge_pass_over_estimate_raises_before_any_file_or_call(tmp_path: Path) -> None:
    p = provider([turn_with("correct")])
    with pytest.raises(BudgetExceeded):
        run_pass(tmp_path, make_cases(1), p, spent="4.99")
    assert p.questions == [] and not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "run" / "judge").exists()


def test_judge_pass_stops_after_three_provider_errors(tmp_path: Path) -> None:
    err = ProviderError("APIError", 500, None)
    p = provider([err], [err], [err])
    result = run_pass(tmp_path, make_cases(2), p)
    assert (result.status, result.stop_reason) == ("incomplete", "provider_errors")
    loaded = judge.load_judge_pass(tmp_path / "run")
    assert loaded is not None and loaded.meta["status"] == "incomplete"
    assert loaded.lines[0]["final"] == "no_verdict" and len(loaded.lines) == 1


def test_judge_pass_stops_when_the_cost_passes_the_cap(tmp_path: Path) -> None:
    expensive = LLMTurn(
        StopKind.TOOL_USE,
        "tool_use",
        "",
        (ToolCall("t1", "submit_verdict", {"verdict": "incorrect", "reason": "r"}),),
        TokenUsage(0, 7000, 0, 0),
    )
    p = provider([expensive], [expensive])
    # remaining 0.11 USD passes the estimate of two cases (about 0.10); one judgment costs 0.07 USD, the second passes the cap
    result = run_pass(tmp_path, make_cases(2), p, spent="4.89")
    assert (result.status, result.stop_reason) == ("incomplete", "cost_cap")
    assert (result.judged, result.judgments) == (1, 2) and len(p.questions) == 2


def test_load_judge_pass_absent_and_invalid(tmp_path: Path) -> None:
    assert judge.load_judge_pass(tmp_path) is None
    (tmp_path / "judge").mkdir()
    (tmp_path / "judge" / "judge.json").write_text("{}", "utf-8")
    (tmp_path / "judge" / "judgments.jsonl").write_text("", "utf-8")
    with pytest.raises(judge.JudgePassInvalid):
        judge.load_judge_pass(tmp_path)
    (tmp_path / "judge" / "judge.json").write_text("{not json", "utf-8")
    with pytest.raises(judge.JudgePassInvalid):
        judge.load_judge_pass(tmp_path)


def test_ledger_judge_lines_are_json(tmp_path: Path) -> None:
    p = provider([turn_with("correct")], [turn_with("correct")])
    run_pass(tmp_path, make_cases(1), p)
    first = json.loads((tmp_path / "ledger.jsonl").read_text("utf-8").splitlines()[0])
    assert first["type"] == "judge_start" and first["purpose"] == "report"
    assert first["target"] == "rs-dev" and first["budget_id"] == "m4" and first["cases"] == 1

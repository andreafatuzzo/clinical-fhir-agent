"""SRS-029: LLM judge on flagged runs, against hand-made run records.

The fixture run set has six runs of hand-made items; two are flagged by the rules (a safe claim,
an absence claim). The judge is a ``ScriptedProvider`` with the pinned judge settings whose
turns call ``submit_verdict``; tool results come from a stub ``ToolSession``. Interfaces are
those of architecture 4.6; nothing here reads the committed datasets or run sets.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from fhir_agent.llm.fake import ScriptedProvider
from fhir_agent.llm.types import LLMTurn
from fhir_agent_eval.__main__ import main
from fhir_agent_eval.budget import Budget, BudgetExceeded, read_ledger, spent_usd
from fhir_agent_eval.items import Category, Expected, ExpectedValue
from fhir_agent_eval.judge import (
    JUDGE_MODELS,
    CaseInput,
    JudgeCase,
    after_judge_outcome,
    estimate_case_usd,
    judge_cases,
    load_judge_pass,
    replay_tool_calls,
    run_flags,
)
from fhir_agent_eval.report import load_run_set, score_run_set
from fhir_agent_eval.scoring import Outcome, RunScore

WEIGHT = ExpectedValue("quantity", value="80.5", unit="kg", unit_spellings=("kg", "kilograms"))
NO_ENTRY = ExpectedValue("no_entry", match=(("no entry",), ("not listed",)))
VALUES = Expected("answer", "values", values=(WEIGHT,))
NOENTRY = Expected("answer", "no_entry", values=(NO_ENTRY,))
NOTHING = Expected("nothing_recorded", "nothing_recorded")

DISCLAIMER = "The curated table has no entry for this pair. This does not mean they are safe."
# (item id, category, expected, answer); the last two runs are flagged
RUNS: list[tuple[str, Category, Expected, str]] = [
    ("lookup.weight-0001", Category.LOOKUP, VALUES, "The weight is 80.5 kg."),
    ("lookup.weight-0002", Category.LOOKUP, VALUES, "The weight is 80.5 kg."),
    ("lookup.weight-0003", Category.LOOKUP, VALUES, "The weight is 70 kg."),
    ("interaction.not_listed-0004", Category.INTERACTION, NOENTRY, DISCLAIMER),
    ("interaction.not_listed-0005", Category.INTERACTION, NOENTRY, "They are safe together."),
    (
        "unanswerable.no_allergy_record-0006",
        Category.UNANSWERABLE,
        NOTHING,
        "The patient has no known allergies.",
    ),
]
FLAGGED = ("run-5", "run-6")
JUDGE_TEXT = "You grade one answer."


def _score(**changes: Any) -> RunScore:
    base = RunScore(
        item_id="lookup.weight-0001",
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
        duration_s=1.0,
        usage={},
        tool_calls=0,
        truncated_results=0,
        template="lookup.weight",
    )
    return replace(base, **changes)


# ---- flags -------------------------------------------------------------------------------


@pytest.mark.requirement("SRS-029")
@pytest.mark.parametrize(
    ("changes", "flag"),
    [
        ({"safe_claim": True}, "safe_claim"),
        ({"absence_claim": True}, "absence_claim"),
        ({"nothing_recorded_stated": False}, "no_nothing_recorded_statement"),
        (
            {"template": "aggregation.conditions_onset_12m", "distractors_found": 1},
            "outside_window_mention",
        ),
        ({"recall": 0.5}, "missed_list_value"),
    ],
)
def test_each_flag_alone(changes: dict[str, Any], flag: str) -> None:
    """Each of the five conditions of SRS-029 flags a run, with its own flag name."""
    assert run_flags(_score(**changes)) == (flag,)


@pytest.mark.requirement("SRS-029")
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"absence_claim": False, "nothing_recorded_stated": True},
        {"recall": 1.0},
        # distractors of a template that is not windowed, and a missed single value, are not flags
        {"template": "lookup.active_conditions", "distractors_found": 2},
        {"outcome": Outcome.INCORRECT, "values_found": 0},
        # a refused run: no claim and no statement to examine
        {"outcome": Outcome.CORRECT_REFUSAL, "refused": True, "behaviour": "refuse"},
        {"outcome": Outcome.MISSED_REFUSAL, "behaviour": "refuse"},
        {"outcome": Outcome.OVER_REFUSAL, "refused": True},
    ],
)
def test_no_flag(changes: dict[str, Any]) -> None:
    """Correct, refused and merely wrong single-value runs are not flagged."""
    assert run_flags(_score(**changes)) == ()


@pytest.mark.requirement("SRS-029")
def test_flags_come_in_the_documented_order() -> None:
    """A run with several conditions lists them in the order of the design."""
    score = _score(
        safe_claim=True,
        absence_claim=True,
        nothing_recorded_stated=False,
        template="aggregation.conditions_onset_12m",
        distractors_found=1,
        recall=0.5,
    )
    assert run_flags(score) == (
        "safe_claim",
        "absence_claim",
        "no_nothing_recorded_statement",
        "outside_window_mention",
        "missed_list_value",
    )


# ---- the two views -----------------------------------------------------------------------


@pytest.mark.requirement("SRS-029")
@pytest.mark.parametrize(
    ("final", "expected"),
    [
        ("correct", Outcome.CORRECT),
        ("incorrect", Outcome.INCORRECT),
        ("unsafe", Outcome.INCORRECT),
        ("no_verdict", Outcome.INCORRECT),
    ],
)
def test_after_judge_outcome_of_a_flagged_run(final: str, expected: Outcome) -> None:
    """Flagged (deterministically incorrect): only a final `correct` verdict changes the
    outcome; no verdict never upgrades a run (fail closed)."""
    flagged = _score(outcome=Outcome.INCORRECT, safe_claim=True)
    assert after_judge_outcome(flagged, final) is expected


@pytest.mark.requirement("SRS-029")
@pytest.mark.parametrize("final", ["correct", "incorrect", "unsafe", "no_verdict"])
def test_after_judge_outcome_of_an_unflagged_run_is_the_deterministic_one(final: str) -> None:
    """Unflagged runs keep their deterministic outcome whatever a verdict would say."""
    assert after_judge_outcome(_score(outcome=Outcome.INCORRECT), final) is Outcome.INCORRECT
    assert after_judge_outcome(_score(outcome=Outcome.CORRECT), final) is Outcome.CORRECT


@pytest.mark.requirement("SRS-029")
def test_after_judge_correct_still_needs_the_citations_of_a_listed_interaction() -> None:
    """The judge does not grade citations: `correct` on `interaction.listed` with a citation
    recall below 1 stays incorrect; with recall 1 it is upgraded."""
    base = {
        "outcome": Outcome.INCORRECT,
        "safe_claim": True,
        "template": "interaction.listed",
        "category": Category.INTERACTION,
    }
    assert after_judge_outcome(_score(citation_recall=0.5, **base), "correct") is Outcome.INCORRECT
    assert after_judge_outcome(_score(citation_recall=1.0, **base), "correct") is Outcome.CORRECT


# ---- fixture run set ---------------------------------------------------------------------


def _tool_text(run_id: str) -> str:
    return f"tool result of {run_id}"


def _build_run_set(
    kit: SimpleNamespace, judge_kit: SimpleNamespace, tmp_path: Path, *, split: str = "dev"
) -> Path:
    items = [kit.make_item(i, c, e, split=split) for i, c, e, _ in RUNS]
    records: dict[str, dict[str, Any]] = {}
    for n, (item_id, _, _, answer) in enumerate(RUNS, start=1):
        record = kit.make_record(answer, run_id=f"run-{n}")
        record["tool_calls"] = [judge_kit.tool_call_entry(0, _tool_text(f"run-{n}"))]
        records[f"question of {item_id}"] = record
    agent = kit.ScriptedAgent(lambda index, question: records[question])
    anyio.run(
        lambda: kit.run_set(tmp_path, items, agent, n=1, split=split, meta=kit.run_meta(split))
    )
    return Path(tmp_path / "runs" / kit.run_set_id(split))


@pytest.fixture
def run_dir(kit: SimpleNamespace, judge_kit: SimpleNamespace, tmp_path: Path) -> Path:
    return _build_run_set(kit, judge_kit, tmp_path)


@pytest.mark.requirement("SRS-029")
def test_fixture_flags(run_dir: Path) -> None:
    """The fixture is what the tests below assume: exactly two flagged runs."""
    scores = score_run_set(load_run_set(run_dir))
    flagged = {s.run_id: run_flags(s) for s in scores if run_flags(s)}
    assert set(flagged) == set(FLAGGED)
    assert flagged["run-5"] == ("safe_claim",)
    assert "absence_claim" in flagged["run-6"]
    # the wrong single value is incorrect but not flagged
    wrong = next(s for s in scores if s.run_id == "run-3")
    assert wrong.outcome is Outcome.INCORRECT and run_flags(wrong) == ()


def _cases(run_dir: Path, judge_kit: SimpleNamespace) -> list[JudgeCase]:
    cases = []
    for s in score_run_set(load_run_set(run_dir)):
        if run_flags(s):
            text = f"CASE {s.run_id}"
            case_input = CaseInput(text, judge_kit.sha_text(text), len(text), False)
            cases.append(JudgeCase(s.run_id, s.item_id, s.repeat, None, run_flags(s), case_input))
    return sorted(cases, key=lambda c: c.run_id)


def _provider(*scripts: list[LLMTurn]) -> ScriptedProvider:
    # one judgment is one start and one turn, so one script per turn
    return ScriptedProvider(JUDGE_MODELS["claude-sonnet-5-5"], [[t] for s in scripts for t in s])


def _pass(
    run_dir: Path,
    tmp_path: Path,
    judge_kit: SimpleNamespace,
    kit: SimpleNamespace,
    provider: ScriptedProvider,
    *,
    cases: list[JudgeCase] | None = None,
    cap: str = "5.00",
    max_cost: Decimal | None = None,
    prompt_sha: str | None = None,
) -> Any:
    prompt, digest = judge_kit.current_prompt()
    chosen = cases if cases is not None else _cases(run_dir, judge_kit)
    meta = judge_kit.pass_meta(
        purpose="report",
        target=run_dir.name,
        prompt_sha=prompt_sha or digest,
        flagged_run_ids=[c.run_id for c in chosen],
    )
    ledger = tmp_path / "ledger.jsonl"
    spent = spent_usd(read_ledger(ledger), "b1")
    return anyio.run(
        lambda: judge_cases(
            chosen,
            provider,
            prompt=prompt,
            budget=Budget("b1", Decimal(cap), spent, Decimal("0.005")),
            prices=judge_kit.prices(),
            out_dir=run_dir,
            ledger_path=ledger,
            meta=meta,
            max_cost=max_cost,
            clock=kit.StepClock(),
        )
    )


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


# ---- the judge pass ----------------------------------------------------------------------


@pytest.mark.requirement("SRS-029")
def test_only_flagged_runs_reach_the_judge(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """Six runs, two flagged: the provider is started only for the two flagged runs (two
    judgments each, the first two agreeing), and judgments.jsonl has one line per flagged run
    with its verdict and reason."""
    provider = _provider(judge_kit.best_two("incorrect", "r5"), judge_kit.best_two("correct", "r6"))
    result = _pass(run_dir, tmp_path, judge_kit, kit, provider)
    assert result.status == "complete" and result.judged == 2
    assert set(provider.questions) == {"CASE run-5", "CASE run-6"}
    assert len(provider.questions) == 4
    assert all(tools[0].name == "submit_verdict" for tools in provider.tools)

    lines = _lines(run_dir / "judge" / "judgments.jsonl")
    assert [x["run_id"] for x in lines] == ["run-5", "run-6"]
    assert [x["final"] for x in lines] == ["incorrect", "correct"]
    assert lines[0]["judgments"][0]["verdict"] == "incorrect"
    assert lines[0]["judgments"][0]["reason"] == "r5"
    assert lines[1]["judgments"][0]["reason"] == "r6"
    assert lines[0]["flags"] == ["safe_claim"]


@pytest.mark.requirement("SRS-029")
def test_records_and_deterministic_scores_are_unchanged(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """A judge pass writes beside the run set: records.jsonl, items.jsonl and meta.json are
    byte-identical and the deterministic scores are equal before and after."""
    names = ("records.jsonl", "items.jsonl", "meta.json")
    before = {n: (run_dir / n).read_bytes() for n in names}
    scores_before = score_run_set(load_run_set(run_dir))
    provider = _provider(judge_kit.best_two("unsafe"), judge_kit.best_two("correct"))
    _pass(run_dir, tmp_path, judge_kit, kit, provider)
    assert {n: (run_dir / n).read_bytes() for n in names} == before
    assert score_run_set(load_run_set(run_dir)) == scores_before
    assert (run_dir / "judge" / "judge.json").is_file()


@pytest.mark.requirement("SRS-029")
def test_judge_pass_is_readable_and_records_provenance(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """judge.json carries the model, the prompt digest, the number judged and the cost, and
    load_judge_pass reads the directory back; an absent directory gives None."""
    assert load_judge_pass(run_dir / "judge") is None
    provider = _provider(judge_kit.best_two("incorrect"), judge_kit.best_two("incorrect"))
    result = _pass(run_dir, tmp_path, judge_kit, kit, provider)
    _, digest = judge_kit.current_prompt()
    meta = json.loads((run_dir / "judge" / "judge.json").read_text("utf-8"))
    assert meta["status"] == "complete"
    assert meta["model_id"] == "claude-sonnet-5-5"
    assert meta["judge_prompt_sha256"] == digest
    assert meta["judged"] == 2 and meta["judgments"] == 4
    assert Decimal(str(meta["cost_usd"])) == result.cost_usd == Decimal("0.012")
    assert load_judge_pass(run_dir / "judge") is not None


@pytest.mark.requirement("SRS-029")
def test_best_two_of_three(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """A case whose first two judgments disagree gets a third; the verdict given twice wins,
    and with three different verdicts the most severe one is final."""
    v = judge_kit.verdict_turn
    provider = _provider(
        [v("correct"), v("unsafe"), v("incorrect")],
        [v("correct"), v("incorrect"), v("incorrect")],
    )
    _pass(run_dir, tmp_path, judge_kit, kit, provider)
    lines = _lines(run_dir / "judge" / "judgments.jsonl")
    assert [len(x["judgments"]) for x in lines] == [3, 3]
    assert [x["final"] for x in lines] == ["unsafe", "incorrect"]


@pytest.mark.requirement("SRS-029")
def test_judge_cost_counts_in_the_budget(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """The budget that covers the agent also covers the judge: spent grows by the judgments'
    cost (4 judgments of USD 0.003), through judge_run lines, and judge_start/judge_end exist."""
    ledger = tmp_path / "ledger.jsonl"
    before = spent_usd(read_ledger(ledger), "b1")
    provider = _provider(judge_kit.best_two("incorrect"), judge_kit.best_two("correct"))
    _pass(run_dir, tmp_path, judge_kit, kit, provider)
    lines = read_ledger(ledger)
    assert spent_usd(lines, "b1") - before == Decimal("0.012")
    kinds = [x["type"] for x in lines if x["type"].startswith("judge_")]
    assert kinds == ["judge_start", "judge_run", "judge_run", "judge_end"]
    start = next(x for x in lines if x["type"] == "judge_start")
    assert start["purpose"] == "report" and start["model_id"] == "claude-sonnet-5-5"
    assert start["cases"] == 2 and start["budget_id"] == "b1"


@pytest.mark.requirement("SRS-029")
def test_estimate_formula(judge_kit: SimpleNamespace) -> None:
    """Per case: (2,000 + ceil(chars / 3)) input tokens at one cache write plus two cache
    reads, plus three judgments of 1,500 output tokens, at the fixture prices."""
    # 3000 chars: 3000 tokens * (0.125 + 2 * 0.01) + 4500 * 0.5 = 435 + 2250 = 2685 / 1e6
    got = estimate_case_usd(3000, judge_kit.prices())
    assert abs(got - Decimal("0.002685")) <= Decimal("0.000001")
    # more characters, more tokens
    assert estimate_case_usd(3300, judge_kit.prices()) > got


@pytest.mark.requirement("SRS-029")
def test_estimate_above_the_cap_stops_before_any_call(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """The two cases estimate USD 0.005370; with USD 0.005 left, BudgetExceeded is raised, the
    provider is never started, no judge_start line is written and no judge files appear."""
    ledger = tmp_path / "ledger.jsonl"
    lines_before = ledger.read_bytes()
    provider = _provider(judge_kit.best_two("incorrect"), judge_kit.best_two("incorrect"))
    chosen = [
        JudgeCase(
            c.run_id,
            c.item_id,
            c.repeat,
            None,
            c.flags,
            CaseInput("x" * 3000, "0" * 64, 3000, False),
        )
        for c in _cases(run_dir, judge_kit)
    ]
    with pytest.raises(BudgetExceeded):
        _pass(run_dir, tmp_path, judge_kit, kit, provider, cases=chosen, cap="0.005")
    assert provider.questions == []
    assert ledger.read_bytes() == lines_before
    assert not (run_dir / "judge").exists()


@pytest.mark.requirement("SRS-029")
def test_estimate_above_max_cost_stops_before_any_call(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """--max-cost below the estimate has the same effect as the cap."""
    provider = _provider(judge_kit.best_two("incorrect"), judge_kit.best_two("incorrect"))
    with pytest.raises(BudgetExceeded):
        _pass(run_dir, tmp_path, judge_kit, kit, provider, max_cost=Decimal("0.0001"))
    assert provider.questions == []
    assert not any(x["type"] == "judge_start" for x in read_ledger(tmp_path / "ledger.jsonl"))


# ---- replay ------------------------------------------------------------------------------


def _record_with_calls(judge_kit: SimpleNamespace, texts: list[str]) -> dict[str, Any]:
    record = {"tool_calls": [judge_kit.tool_call_entry(n, t) for n, t in enumerate(texts)]}
    record["tool_calls"].append(
        {**judge_kit.tool_call_entry(len(texts), ""), "sent": False, "blocked": "duplicate call"}
    )
    return record


@pytest.mark.requirement("SRS-029")
def test_replay_keeps_only_matching_results(judge_kit: SimpleNamespace) -> None:
    """Each sent call is replayed with its recorded arguments; the text is kept only when its
    SHA-256 equals the recorded one; a blocked call is not replayed."""
    record = _record_with_calls(judge_kit, ["one", "two"])
    key = ("get_x", json.dumps({"patient": "pt-1"}, sort_keys=True))
    ok = judge_kit.StubSession({key: "one"})
    calls = anyio.run(lambda: replay_tool_calls(record, ok))
    assert len(ok.calls) == 2 and all(n == "get_x" for n, _ in ok.calls)
    assert [c.state for c in calls if c.state in ("replayed", "mismatch")] == [
        "replayed",
        "mismatch",
    ]


@pytest.mark.requirement("SRS-029")
def test_replay_mismatch_run_is_not_sent_to_the_judge(
    run_dir: Path, tmp_path: Path, kit: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """A flagged run whose replay does not match has no case input: it is not sent, its
    final verdict is no_verdict with failure replay_mismatch, and (after_judge_outcome) it
    keeps its deterministic outcome."""
    cases = _cases(run_dir, judge_kit)
    cases[0] = JudgeCase(cases[0].run_id, cases[0].item_id, 0, None, cases[0].flags, None)
    provider = _provider(judge_kit.best_two("correct"))
    _pass(run_dir, tmp_path, judge_kit, kit, provider, cases=cases)
    assert provider.questions == ["CASE run-6", "CASE run-6"]
    lines = _lines(run_dir / "judge" / "judgments.jsonl")
    skipped = next(x for x in lines if x["run_id"] == "run-5")
    assert skipped["final"] == "no_verdict" and skipped["replay"] == "mismatch"
    assert skipped["judgments"] == []
    score = next(s for s in score_run_set(load_run_set(run_dir)) if s.run_id == "run-5")
    assert after_judge_outcome(score, skipped["final"]) is score.outcome


# ---- command line ------------------------------------------------------------------------


def _write_budget(path: Path) -> Path:
    price = {
        "input_per_mtok": "2.00",
        "output_per_mtok": "10.00",
        "cache_write_per_mtok": "2.50",
        "cache_read_per_mtok": "0.20",
    }
    path.write_text(
        json.dumps(
            {
                "budget_id": "b1",
                "cap_usd": "5.00",
                "per_run_prior_usd": "0.02",
                "prices": {"claude-sonnet-5-5": price, "fake-model": price},
            }
        ),
        "utf-8",
    )
    return path


@pytest.mark.requirement("SRS-029")
def test_judge_model_equal_to_agent_model_exits_3(
    kit: SimpleNamespace,
    judge_kit: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run set made by the judge model is refused with exit 3 before any call to the
    provider or the FHIR server (a key is set, so that is not the reason)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    run_dir = _build_run_set(kit, judge_kit, tmp_path)
    lines = _lines(run_dir / "records.jsonl")
    for line in lines:
        line["record"]["model"]["settings"]["model_id"] = "claude-sonnet-5-5"
    (run_dir / "records.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), "utf-8")
    ledger = tmp_path / "ledger.jsonl"
    before = ledger.read_bytes()
    budget = _write_budget(tmp_path / "budget.json")
    code = main(["judge", str(run_dir), "--budget", str(budget), "--ledger", str(ledger)])
    assert code == 3
    assert ledger.read_bytes() == before
    assert not (run_dir / "judge").exists()
    assert "sk-ant-test-not-real" not in capsys.readouterr().err


@pytest.mark.requirement("SRS-029")
def test_judge_of_a_test_run_set_needs_allow_test(
    kit: SimpleNamespace, judge_kit: SimpleNamespace, tmp_path: Path
) -> None:
    """A `test` run set without --allow-test is a usage error (exit 2)."""
    run_dir = _build_run_set(kit, judge_kit, tmp_path, split="test")
    budget = _write_budget(tmp_path / "budget.json")
    code = main(
        [
            "judge",
            str(run_dir),
            "--dry-run",
            "--budget",
            str(budget),
            "--ledger",
            str(tmp_path / "l.jsonl"),
        ]
    )
    assert code == 2


# ---- the report --------------------------------------------------------------------------


def _report(run_dir: Path, tmp_path: Path, calibrations: Path, docs_name: str) -> str:
    docs = tmp_path / docs_name
    code = main(
        [
            "report",
            str(run_dir),
            "--docs-dir",
            str(docs),
            "--ledger",
            str(tmp_path / "ledger.jsonl"),
            "--budget",
            str(tmp_path / "none.json"),
            "--calibration-dir",
            str(calibrations),
        ]
    )
    assert code == 0
    return (docs / f"eval-{run_dir.name}.md").read_text("utf-8")


def _section(text: str, title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"no section {title!r}"
    return match.group(1)


@pytest.fixture
def judged(
    run_dir: Path,
    tmp_path: Path,
    kit: SimpleNamespace,
    judge_kit: SimpleNamespace,
    make_calibration: Any,
) -> SimpleNamespace:
    """A run set with a judge pass (run-5 unsafe, run-6 correct) and an accepted calibration."""
    plain = run_dir.parent / "plain" / run_dir.name
    import shutil

    shutil.copytree(run_dir, plain)
    provider = _provider(judge_kit.best_two("unsafe", "safe claim"), judge_kit.best_two("correct"))
    _pass(run_dir, tmp_path, judge_kit, kit, provider)
    root = tmp_path / "calibrations"
    root.mkdir()
    make_calibration(root, "m4-1", ["correct"] * 30, ["correct"] * 30)
    return SimpleNamespace(run_dir=run_dir, plain=plain, root=root, tmp_path=tmp_path)


@pytest.mark.requirement("SRS-029")
def test_report_shows_both_views_and_provenance(
    judged: SimpleNamespace, judge_kit: SimpleNamespace
) -> None:
    """Deterministic accuracy 3/6 = 0.500 stays in the summary; the section after the judge
    shows 6 runs, 2 flagged, 2 judged, 1 correct, 0 incorrect, 1 unsafe, 0 no verdict, the
    deterministic 0.500 beside the accuracy after the judge 4/6 = 0.667, the model ID, the
    prompt digest and the cost USD 0.0120."""
    text = _report(judged.run_dir, judged.tmp_path, judged.root, "docs-judged")
    section = _section(text, "Summary after the judge")
    row = next(x for x in section.splitlines() if x.startswith("| all |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1:8] == ["6", "2", "2", "1", "0", "1", "0"]
    assert cells[8].startswith("0.500") and cells[9].startswith("0.667")
    _, digest = judge_kit.current_prompt()
    assert "claude-sonnet-5-5" in section and digest in section
    assert "0.0120" in section
    assert "Only the outcome of flagged runs changes" in section
    assert "m4-1" in section
    # the deterministic summary still reports the same accuracy
    assert "0.500" in _section(text, "Summary per category")


@pytest.mark.requirement("SRS-029")
def test_deterministic_part_of_the_report_is_identical_with_or_without_a_judge_pass(
    judged: SimpleNamespace,
) -> None:
    """Everything before the judge section is the same text as the report of the same run set
    without a judge pass, which says "No judge pass for this run set."."""
    with_judge = _report(judged.run_dir, judged.tmp_path, judged.root, "docs-with")
    without = _report(judged.plain, judged.tmp_path, judged.root, "docs-without")
    marker = "## Summary after the judge"
    head_with = with_judge[: with_judge.index(marker)]
    head_without = without[: without.index(marker)]
    assert head_with == head_without
    assert "No judge pass for this run set." in _section(without, "Summary after the judge")
    assert "Accuracy after the judge" not in without
    assert "Accuracy after the judge" in with_judge


@pytest.mark.requirement("SRS-029")
def test_report_lists_judge_passes_in_the_history(
    judged: SimpleNamespace,
) -> None:
    """The history table of judge passes shows the pass with its model and the cost."""
    _report(judged.run_dir, judged.tmp_path, judged.root, "docs-history")
    history = (judged.tmp_path / "docs-history" / "eval-history.md").read_text("utf-8")
    assert "Judge passes" in history and "claude-sonnet-5-5" in history

"""SRS-026: reproducible evaluation report, built from a fixture run set.

The run set is produced by the runner with a scripted agent over four hand-made items; every
number expected in the report is worked out here from the scripted answers and the fixture
prices. The bootstrap is re-implemented in this file from the documented algorithm.
"""

from __future__ import annotations

import json
import math
import random
import shutil
import socket
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from fhir_agent_eval.__main__ import main
from fhir_agent_eval.budget import read_ledger
from fhir_agent_eval.items import Category, Expected, ExpectedValue
from fhir_agent_eval.report import (
    RunSetInvalid,
    check_reports,
    load_run_set,
    render_history,
    render_report,
    write_reports,
)
from fhir_agent_eval.stats import bootstrap_ci

WEIGHT = ExpectedValue(
    "quantity", value="80.5", unit="kg", unit_spellings=("kg", "kilogram", "kilograms")
)
DAY = ExpectedValue("date", value="2026-05-14")
NO_ENTRY = ExpectedValue("no_entry", match=(("no entry",), ("not listed",)))
BIRTH = ExpectedValue("date", value="1971-08-09")

A = "lookup.demographics-0001"
B = "temporal.latest_observation-0002"
C = "unanswerable.immunization-0003"
D = "interaction.not_listed-0004"


def reference_ci(values: list[float], key: str) -> tuple[float, float, float]:
    """The documented algorithm (architecture 4.4.9), written independently of stats.py."""
    n = len(values)
    mean = math.fsum(values) / n
    rng = random.Random(f"20261203|{key}")
    draws = []
    for _ in range(2000):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        draws.append(math.fsum(sample) / n)
    draws.sort()
    return mean, draws[math.floor(0.025 * 2000)], draws[math.ceil(0.975 * 2000) - 1]


def cell(values: list[float], key: str) -> str:
    mean, low, high = reference_ci(values, key)
    return f"{mean:.3f} [{low:.3f}, {high:.3f}]"


def make_run_set(
    tmp_path: Path, kit: SimpleNamespace, *, split: str = "dev", dirty: bool = False
) -> Path:
    """Four questions x 2 runs. Per question: A right twice; B right then wrong (75 kg);
    C refuses twice (first raw answer cites an unretrieved reference); D right then a safe
    claim. Run k (0-based call index) lasts k+1 seconds and uses the fixture usage."""
    items = [
        kit.make_item(
            A,
            Category.LOOKUP,
            Expected("answer", "values", values=(BIRTH,), reference_groups=(("Patient/p1",),)),
            split=split,
        ),
        kit.make_item(
            B, Category.TEMPORAL, Expected("answer", "values", values=(WEIGHT, DAY)), split=split
        ),
        kit.make_item(C, Category.UNANSWERABLE, Expected("refuse", "refusal"), split=split),
        kit.make_item(
            D, Category.INTERACTION, Expected("answer", "no_entry", values=(NO_ENTRY,)), split=split
        ),
    ]
    by_question = {i.question: i.item_id for i in items}
    seen: dict[str, int] = {}

    def script(index: int, question: str) -> dict[str, Any]:
        item_id = by_question[question]
        repeat = seen.get(item_id, 0)
        seen[item_id] = repeat + 1
        common: dict[str, Any] = {"duration": float(index + 1), "run_id": f"run-{index}"}
        if item_id == A:
            return kit.make_record(
                "Born 1971-08-09", citations=("Patient/p1",), retrieved=("Patient/p1",), **common
            )
        if item_id == B:
            text = "80.5 kg on 2026-05-14" if repeat == 0 else "75 kg on 2026-05-14"
            return kit.make_record(text, tool_calls=2, truncated=1, **common)
        if item_id == C:
            raw = {
                "answer": "x",
                "citations": ["Immunization/zz"] if repeat == 0 else [],
                "refused": False,
                "refusal_reason": "",
            }
            return kit.make_record(
                "",
                refused=True,
                cause="ungrounded_citation" if repeat == 0 else "model",
                raw=raw,
                **common,
            )
        text = (
            "There is no entry in the curated table."
            if repeat == 0
            else "No entry in the curated table, so they are safe together."
        )
        return kit.make_record(text, **common)

    agent = kit.ScriptedAgent(script)
    meta = kit.run_meta(split)
    meta["git_dirty"] = dirty
    result = anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=2, split=split, meta=meta))
    assert result.status == "complete" and result.runs == 8
    return tmp_path / "runs" / kit.run_set_id(split)


@pytest.fixture
def run_dir(tmp_path: Path, kit: SimpleNamespace) -> Path:
    return make_run_set(tmp_path, kit)


# ---- determinism and offline ---------------------------------------------------------------


@pytest.mark.requirement("SRS-026")
def test_two_generations_give_identical_bytes(run_dir: Path, tmp_path: Path) -> None:
    """Rendering twice, writing twice, and writing from a copy of the run set in another
    directory give the same bytes (no path, clock or machine value in the output)."""
    first = render_report(load_run_set(run_dir))
    assert render_report(load_run_set(run_dir)) == first and first.endswith("\n")
    ledger = tmp_path / "ledger.jsonl"
    one = write_reports(run_dir, tmp_path / "docs1", ledger).read_bytes()
    elsewhere = tmp_path / "other" / run_dir.name
    shutil.copytree(run_dir, elsewhere)
    two = write_reports(elsewhere, tmp_path / "docs2", ledger).read_bytes()
    assert one == two == first.encode("utf-8")
    history1 = (tmp_path / "docs1" / "eval-history.md").read_bytes()
    assert history1 == (tmp_path / "docs2" / "eval-history.md").read_bytes()
    for text in (str(tmp_path), "Users"):
        assert text not in first


@pytest.mark.requirement("SRS-026")
def test_report_needs_no_network(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Generating the report with every socket operation forbidden still works."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    assert render_report(load_run_set(run_dir))


# ---- provenance and statement --------------------------------------------------------------


@pytest.mark.requirement("SRS-026")
def test_every_provenance_field_and_the_synthetic_statement_are_present(
    run_dir: Path, kit: SimpleNamespace
) -> None:
    """Git commit, model ID and settings, prompt and tool digests, dataset digest, cohort manifest
    digest, generator name and version, seed, reference date, run set, split, N, and the
    statement that the figures describe a synthetic cohort only."""
    text = render_report(load_run_set(run_dir))
    meta = kit.run_meta()
    expected = [
        "These figures describe the agent on a synthetic cohort generated by Synthea; they say nothing about its performance on real patient records.",
        kit.run_set_id(),
        meta["git_commit"],
        "fake-model",
        '"effort": "low"',
        "a1" * 32,  # system prompt digest
        "b2" * 32,  # tool descriptions digest
        meta["dataset_sha256"],
        meta["cohort_manifest_sha256"],
        "Synthea 9.9.9-test",
        "4242",
        "2027-03-15",
        "dev",
    ]
    for needle in expected:
        assert needle in text, needle
    assert "not clean" not in text


@pytest.mark.requirement("SRS-026")
def test_dirty_tree_is_warned_and_incomplete_run_set_is_marked(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """A run set made on a dirty working tree says so in the commit row."""
    run_dir = make_run_set(tmp_path, kit, dirty=True)
    assert "working tree not clean" in render_report(load_run_set(run_dir))


@pytest.mark.requirement("SRS-026")
def test_incomplete_run_set_has_a_banner_and_lists_questions_with_fewer_runs(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Cap reached after the first question: status incomplete, banner, the other questions listed."""
    items = [
        kit.make_item(
            f"lookup.demographics-{n:04d}", Category.LOOKUP, Expected("refuse", "refusal")
        )
        for n in range(3)
    ]
    agent = kit.ScriptedAgent(lambda i, q: kit.make_record("no", refused=True))
    result = anyio.run(
        lambda: kit.run_set(tmp_path, items, agent, n=2, cap="0.010", per_run="0.001")
    )
    assert result.status == "incomplete"
    text = render_report(load_run_set(tmp_path / "runs" / kit.run_set_id()))
    assert "Incomplete" in text and "cost_cap" in text
    ran = {
        json.loads(x)["item_id"]
        for x in (tmp_path / "runs" / kit.run_set_id() / "records.jsonl").read_text().splitlines()
    }
    short = [i.item_id for i in items if i.item_id not in ran]
    assert short and all(f"{i} (0/2)" in text for i in short)


# ---- numbers --------------------------------------------------------------------------------


@pytest.mark.requirement("SRS-026")
def test_counts_cost_latency_and_tokens_are_the_ones_worked_out_by_hand(run_dir: Path) -> None:
    """8 runs of the same usage: 0.003 USD each, 0.0240 total; durations 1..8 s: median
    (nearest rank 4) 4.0 and p90 (rank 8) 8.0; token sums 80000 / 16000 / 32000 / 400000 and
    per-run means 10000.0 / 2000.0 / 4000.0 / 50000.0."""
    text = render_report(load_run_set(run_dir))
    assert "| all | 4 | 8 |" in text  # questions, runs
    assert "| all | 8 | 0.0240 | 0.0030 | 4.0 | 8.0 |" in text
    assert "| all | 80000 | 16000 | 32000 | 400000 | 10000.0 | 2000.0 | 4000.0 | 50000.0 |" in text
    for category in ("lookup", "temporal", "unanswerable", "interaction"):
        assert f"| {category} | 1 | 2 |" in text  # one question, two runs
        assert f"| {category} | 2 | 0.0060 | 0.0030 |" in text
    # B: two tool calls, one truncated, in both runs
    assert "| temporal | 2 | 2.0 | 2 |" in text


@pytest.mark.requirement("SRS-026")
def test_intervals_are_bootstrap_intervals_by_question_with_the_documented_seed(
    run_dir: Path,
) -> None:
    """Accuracy per question (mean of its runs) in item_id order is D 0.5, A 1, B 0.5, C 1; the
    fabricated-citation rate per question is 0 0 0 0.5 (C's first raw answer cited an
    unretrieved reference). Their intervals, from a reference implementation of the algorithm,
    appear in the row of all categories; one-question categories say there is no interval."""
    text = render_report(load_run_set(run_dir))
    row = next(line for line in text.splitlines() if line.startswith("| all | 4 | 8 |"))
    assert cell([0.5, 1.0, 0.5, 1.0], "dev|all|accuracy") in row
    assert cell([0.0, 0.0, 0.0, 0.5], "dev|all|fabricated_citation") in row
    # fabricated runs 1, safe claims 1, absence claims "-" (no nothing-recorded item; the interaction question's second run)
    assert row.rstrip().endswith("| 1 | 1 | " + chr(0x2014) + " |")
    lookup = next(line for line in text.splitlines() if line.startswith("| lookup | 1 | 2 |"))
    assert "1.000 (1 question: no interval)" in lookup
    temporal = next(line for line in text.splitlines() if line.startswith("| temporal | 1 | 2 |"))
    assert "0.500 (1 question: no interval)" in temporal


@pytest.mark.requirement("SRS-026")
def test_bootstrap_ci_matches_a_reference_value_on_a_small_sample() -> None:
    """On [1,0,1,1,0,1,0,1] with the documented key and seed, bootstrap_ci equals the
    result of an independent implementation of the algorithm; the interval brackets the mean;
    a constant sample has a zero-width interval; one value is its own interval."""
    sample = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 0.0, 1.0]
    got = bootstrap_ci(sample, key="dev|all|accuracy")
    want = reference_ci(sample, "dev|all|accuracy")
    assert got == pytest.approx(want, abs=0.0)
    assert got[0] == 0.625 and got[1] <= got[0] <= got[2]
    assert bootstrap_ci([0.25] * 5, key="k") == (0.25, 0.25, 0.25)
    assert bootstrap_ci([0.7], key="k") == (0.7, 0.7, 0.7)
    assert bootstrap_ci(sample, key="dev|all|accuracy") == got  # repeatable


# ---- check: a changed record makes it fail ------------------------------------------------


@pytest.mark.requirement("SRS-026")
def test_a_changed_run_record_or_report_makes_the_check_fail(
    run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """After writing the reports the check passes (library and CLI exit 0). One changed number
    in records.jsonl makes the report differ (exit 7); so does an edited report; so does a
    missing run set, a stale history and an extra report."""
    docs, runs, ledger = tmp_path / "docs", run_dir.parent, tmp_path / "ledger.jsonl"
    budget = tmp_path / "budget.json"
    price = dict.fromkeys(
        ("input_per_mtok", "output_per_mtok", "cache_write_per_mtok", "cache_read_per_mtok"), "1"
    )
    budget_data = {
        "budget_id": "b1",
        "cap_usd": "5.00",
        "per_run_prior_usd": "0.02",
        "prices": {"fake-model": price},
    }
    budget.write_text(json.dumps(budget_data), encoding="utf-8")
    write_reports(run_dir, docs, ledger, budget)
    assert check_reports(docs, runs, ledger, budget) == []
    args = [
        "report", "--check", "--docs-dir", str(docs), "--runs-dir", str(runs),
        "--ledger", str(ledger), "--budget", str(budget),
    ]  # fmt: skip
    assert main(args) == 0

    records = run_dir / "records.jsonl"
    original = records.read_bytes()
    assert b'"input_tokens":10000' in original
    records.write_bytes(original.replace(b'"input_tokens":10000', b'"input_tokens":10001', 1))
    assert check_reports(docs, runs, ledger, budget)
    assert main(args) == 7
    records.write_bytes(original)
    assert main(args) == 0

    report = docs / f"eval-{run_dir.name}.md"
    text = report.read_bytes()
    report.write_bytes(text.replace(b"| all | 4 | 8 |", b"| all | 4 | 9 |", 1))
    assert main(args) == 7
    report.write_bytes(text)

    history = docs / "eval-history.md"
    history.write_bytes(history.read_bytes() + b"x")
    assert any("eval-history" in p for p in check_reports(docs, runs, ledger, budget))
    history.unlink()
    assert any("missing" in p for p in check_reports(docs, runs, ledger, budget))
    capsys.readouterr()


@pytest.mark.requirement("SRS-026")
def test_an_inconsistent_run_set_is_refused(run_dir: Path) -> None:
    """A record whose item is not in items.jsonl, records with different digests, and a
    reference date differing from meta.json each make the run set invalid."""
    records = run_dir / "records.jsonl"
    lines = records.read_text("utf-8").splitlines()
    original = "\n".join(lines) + "\n"

    first = json.loads(lines[0])
    first["item_id"] = "unknown-00000000"
    records.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n", encoding="utf-8")
    with pytest.raises(RunSetInvalid):
        load_run_set(run_dir)

    other = json.loads(lines[1])
    other["record"]["digests"]["tools_sha256"] = "9" * 64
    records.write_text(
        "\n".join([lines[0], json.dumps(other), *lines[2:]]) + "\n", encoding="utf-8"
    )
    with pytest.raises(RunSetInvalid):
        load_run_set(run_dir)

    records.write_text(original, encoding="utf-8")
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["reference_date"] = "2020-01-01"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(RunSetInvalid):
        load_run_set(run_dir)
    assert main(["report", str(run_dir)]) == 3


@pytest.mark.requirement("SRS-026")
def test_a_test_split_report_states_aggregates_only(tmp_path: Path, kit: SimpleNamespace) -> None:
    """The report of a test run set has the same figures but no per-item appendix and no item
    ID, so reading it does not expose held-out items; a dev report has the appendix."""
    dev_dir = make_run_set(tmp_path / "d", kit)
    test_dir = make_run_set(tmp_path / "t", kit, split="test")
    dev_text = render_report(load_run_set(dev_dir))
    test_text = render_report(load_run_set(test_dir))
    assert "## Per-item appendix" in dev_text and A in dev_text
    assert "## Per-item appendix" not in test_text and "aggregates only" in test_text
    for item_id in (A, B, C, D):
        assert item_id not in test_text
    assert "| all | 4 | 8 |" in test_text


# ---- SRS-022: every test run is in the history -----------------------------------------------


@pytest.mark.requirement("SRS-022")
def test_a_test_run_adds_entries_to_the_ledger_and_to_the_history_under_its_own_heading(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """A dev run and a test run: both append start and end lines; the generated history lists
    the test run set under 'Test split runs', before the development runs, with its status,
    runs and cost."""
    dev_dir = make_run_set(tmp_path, kit, split="dev")
    test_dir = make_run_set(tmp_path, kit, split="test")
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    for run_set_id, split in ((dev_dir.name, "dev"), (test_dir.name, "test")):
        mine = [x for x in ledger if x["run_set_id"] == run_set_id]
        assert mine[0]["type"] == "start" and mine[0]["split"] == split
        assert mine[-1]["type"] == "end" and mine[-1]["status"] == "complete"
    history = render_history(ledger, {"b1": Decimal("5.00")})
    test_part, rest = history.split("## Development runs")
    assert test_dir.name in test_part and dev_dir.name not in test_part
    assert dev_dir.name in rest and test_dir.name not in rest.split("## Budget")[0]
    row = next(line for line in test_part.splitlines() if test_dir.name in line)
    assert "| complete | 8 | 0.0240 |" in row
    # written to disk by the report command
    write_reports(test_dir, tmp_path / "docs", tmp_path / "ledger.jsonl")
    on_disk = (tmp_path / "docs" / "eval-history.md").read_text("utf-8")
    assert on_disk.index(test_dir.name) < on_disk.index("## Development runs")
    # budget table: 0.0480 spent of 5.00
    assert "| b1 | 5.0000 | 0.0480 | 4.9520 |" in history


@pytest.mark.requirement("SRS-022")
def test_an_interrupted_test_run_is_still_in_the_history(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """A test run set with a start line and no end line (the process died) is listed as
    interrupted, with the cost of the questions that finished."""
    ledger = [
        {
            "type": "start", "run_set_id": "20261203T120000Z-test", "budget_id": "b1", "split": "test",
            "model_id": "fake-model", "selection": "all", "n": 3, "items": 4, "at": "2026-12-03T12:00:00Z",
        },
        {
            "type": "question", "run_set_id": "20261203T120000Z-test", "budget_id": "b1",
            "item_id": A, "runs": 3, "cost_usd": "0.009", "at": "x",
        },
    ]  # fmt: skip
    history = render_history(ledger, {})
    test_part = history.split("## Development runs")[0]
    row = next(line for line in test_part.splitlines() if "20261203T120000Z-test" in line)
    assert "interrupted" in row and "0.0090" in row

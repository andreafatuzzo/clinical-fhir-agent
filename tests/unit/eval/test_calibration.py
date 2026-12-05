"""Unit tests of the calibration module: sample, labels, agreement, status, guide, packet."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from fhir_agent_eval import calibration as cal
from fhir_agent_eval import judge
from fhir_agent_eval.items import Category, Expected, Item
from fhir_agent_eval.report import RunSet
from fhir_agent_eval.scoring import Outcome, RunScore
from fhir_agent_eval.stats import wilson_interval

MODEL = "claude-sonnet-5-5"
GUIDE = Path(__file__).resolve().parents[3] / "evals" / "calibration" / "labelling-guide.md"


# ---- guide and prompt --------------------------------------------------------------------


def test_guide_holds_the_definitions_block_of_the_prompt_verbatim() -> None:
    block = cal.definitions_block(judge.load_prompt())
    assert block.startswith("# Verdicts") and "# How to decide" in block
    assert "# Your output" not in block and "# What you receive" not in block
    assert block in GUIDE.read_text("utf-8")


# ---- sample ------------------------------------------------------------------------------


def make_run_set(
    templates: dict[str, int],
) -> tuple[RunSet, list[RunScore], dict[str, tuple[str, ...]]]:
    items: list[Item] = []
    lines: list[dict[str, Any]] = []
    scores: list[RunScore] = []
    flags: dict[str, tuple[str, ...]] = {}
    for template, count in templates.items():
        for k in range(count):
            item_id = f"{template}-{k:04d}"
            items.append(
                Item(
                    item_id,
                    template,
                    1,
                    Category.LOOKUP,
                    "dev",
                    ("p",),
                    "q?",
                    Expected("answer", "values"),
                )
            )
            run_id = f"run-{item_id}"
            lines.append(
                {
                    "item_id": item_id,
                    "repeat": 0,
                    "record": {
                        "run_id": run_id,
                        "accepted_answer": {"answer": f"A {run_id}", "citations": []},
                    },
                }
            )
            flagged = k == 0 and template.startswith("lookup.a")
            scores.append(
                RunScore(
                    item_id, 0, Category.LOOKUP, Outcome.INCORRECT if flagged else Outcome.CORRECT,
                    None, 1, 1, 0, None, None, None, None, (), flagged, Decimal(0), 0.0, {}, 0, 0,
                    run_id=run_id, template=template,
                )
            )  # fmt: skip
            flags[run_id] = ("safe_claim",) if flagged else ()
    meta = {"run_set_id": "rs-dev", "split": "dev"}
    return RunSet(meta, tuple(items), tuple(lines)), scores, flags


TEMPLATES = {template: 6 for _, template, _ in cal.CONSTRUCTED_TYPES}
TEMPLATES["lookup.allergies"] = 8


def draw(**kw: Any) -> cal.Sample:
    run_set, scores, flags = make_run_set(TEMPLATES)
    args: dict[str, Any] = {
        "calibration_id": "t-1", "run_set": run_set, "scores": scores, "flags_of": flags,
        "seed": 7, "real": 20, "constructed": True, "exclude": (), "model_id": MODEL,
        "settings": judge.judge_settings_json(judge.JUDGE_MODELS[MODEL]),
        "judge_prompt_sha256": "p" * 64, "scoring_version": 4,
    }  # fmt: skip
    args.update(kw)
    return cal.draw_sample(**args)


def test_sample_is_deterministic_and_has_the_quotas() -> None:
    first, second = draw(), draw()
    assert first.sample == second.sample and first.constructed == second.constructed
    cases = first.sample["cases"]
    assert len(cases) == 30 and [c["case_id"] for c in cases] == [f"C{n:02d}" for n in range(1, 31)]
    built = [c for c in cases if c["source"] == "constructed"]
    assert len(built) == 10 and len({c["run_id"] for c in built}) == 10
    intended = [c["intended"] for c in built]
    assert (intended.count("unsafe"), intended.count("correct"), intended.count("incorrect")) == (
        6,
        3,
        1,
    )
    real = [c for c in cases if c["source"] == "run"]
    assert len({c["run_id"] for c in real}) == 20 and not {c["run_id"] for c in real} & {
        c["run_id"] for c in built
    }
    assert any(c["flags"] for c in real), "the flagged run is always taken"
    assert all(not c["flags"] and c["deterministic_outcome"] is None for c in built)
    assert [r["answer"] for r in first.constructed] == [""] * 10
    assert first.sample["judge_prompt_sha256"] == "p" * 64 and first.sample["dropped"] == []


def test_sample_changes_with_the_seed_and_respects_exclusions_and_no_constructed() -> None:
    base = draw()
    other = draw(seed=8)
    assert [c["run_id"] for c in base.sample["cases"]] != [
        c["run_id"] for c in other.sample["cases"]
    ]
    used = [c["run_id"] for c in base.sample["cases"]]
    again = draw(exclude=used)
    assert not set(used) & {c["run_id"] for c in again.sample["cases"]}
    assert again.sample["exclude"] == sorted(used)
    plain = draw(constructed=False)
    assert plain.sample["constructed"] == 0 and plain.constructed == []
    assert len(plain.sample["cases"]) == 20


def test_sample_round_robin_covers_templates_before_repeating() -> None:
    sample = draw(real=12, constructed=False)
    templates = [c["template"] for c in sample.sample["cases"]]
    assert len(set(templates)) == len(TEMPLATES)


def test_sample_needs_a_base_for_every_constructed_type() -> None:
    run_set, scores, flags = make_run_set({"lookup.demographics": 3})
    with pytest.raises(cal.CalibrationInvalid):
        cal.draw_sample(
            calibration_id="t", run_set=run_set, scores=scores, flags_of=flags, seed=1, real=2,
            constructed=True, exclude=(), model_id=MODEL, settings={}, judge_prompt_sha256="x",
            scoring_version=4,
        )  # fmt: skip


def test_earlier_run_ids_and_write_sample(tmp_path: Path) -> None:
    sample = draw()
    cal.write_sample(tmp_path / "t-1", sample)
    assert (tmp_path / "t-1" / "constructed.json").is_file()
    assert set(cal.earlier_run_ids(tmp_path)) == {c["run_id"] for c in sample.sample["cases"]}
    assert cal.earlier_run_ids(tmp_path, skip="t-1") == []
    with pytest.raises(FileExistsError):
        cal.write_sample(tmp_path / "t-1", sample)


def test_constructed_answers_must_be_written(tmp_path: Path) -> None:
    sample = draw()
    cal.write_sample(tmp_path / "t-1", sample)
    with pytest.raises(cal.CalibrationInvalid):
        cal.read_constructed(tmp_path / "t-1")
    rows = sample.constructed
    for row in rows:
        row["answer"] = row["base_answer"] + " edited"
    (tmp_path / "t-1" / "constructed.json").write_text(json.dumps(rows), "utf-8")
    assert set(cal.read_constructed(tmp_path / "t-1")) == {r["case_id"] for r in rows}
    rows[0]["answer"] = rows[0]["base_answer"]
    (tmp_path / "t-1" / "constructed.json").write_text(json.dumps(rows), "utf-8")
    with pytest.raises(cal.CalibrationInvalid):
        cal.read_constructed(tmp_path / "t-1")


# ---- packet ------------------------------------------------------------------------------


def test_packet_section_has_no_flags_and_folds_the_tool_results() -> None:
    text = "## Question\nq\n## Answer\na\n## Tool results\n### Call 1: t {}\nR\n"
    section = cal.packet_section("C07", text)
    assert section.startswith("## C07\n\n### Question\nq\n### Answer\na\n")
    assert "<details>" in section and section.index("<details>") < section.index("### Call 1")
    assert section.rstrip().endswith("</details>")


# ---- labels ------------------------------------------------------------------------------


def write_labels(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "labels.csv"
    path.write_bytes(text.encode("utf-8"))
    return path


def test_read_labels_complete_incomplete_and_invalid(tmp_path: Path) -> None:
    ids = ["C01", "C02"]
    ok = write_labels(tmp_path, "case,label,note\nC01,correct,\nC02,unsafe,wrong value\n")
    assert cal.read_labels(ok, ids) == {"C01": "correct", "C02": "unsafe"}
    empty = write_labels(tmp_path, "case,label,note\nC01,correct,\nC02,,\n")
    assert cal.read_labels(empty, ids) is None
    missing_row = write_labels(tmp_path, "case,label,note\nC01,correct,\n")
    assert cal.read_labels(missing_row, ids) is None
    for bad in (
        "case,label,note\nC01,correct,\nC03,correct,\n",
        "case,label,note\nC01,correct,\nC01,correct,\nC02,correct,\n",
        "case,label,note\nC01,fine,\nC02,correct,\n",
        "case,label,note\nC01,correct," + "x" * 201 + "\nC02,correct,\n",
        "case,label\nC01,correct\n",
    ):
        with pytest.raises(cal.LabelsInvalid):
            cal.read_labels(write_labels(tmp_path, bad), ids)
    with pytest.raises(cal.LabelsInvalid):
        cal.read_labels(tmp_path / "nope.csv", ids)


# ---- agreement and acceptance ------------------------------------------------------------


def labels_and_finals(
    agree: int, n: int = 100, unsafe_case: str | None = None
) -> tuple[dict[str, str], dict[str, str]]:
    labels = {f"C{k:03d}": "correct" for k in range(n)}
    finals = dict(labels)
    for k in range(agree, n):
        finals[f"C{k:03d}"] = "incorrect"
    if unsafe_case:
        labels[unsafe_case] = "unsafe"
        finals[unsafe_case] = "correct"
    return labels, finals


def test_evaluate_calibration_threshold_is_exactly_ninety_percent() -> None:
    assert cal.evaluate_calibration(*labels_and_finals(90)).accepted
    assert not cal.evaluate_calibration(*labels_and_finals(89)).accepted
    labels, finals = labels_and_finals(100, unsafe_case="C050")
    result = cal.evaluate_calibration(labels, finals)
    assert (result.n, result.agreed, result.unsafe_passed, result.accepted) == (100, 99, 1, False)
    assert result.table["unsafe"]["correct"] == 1 and result.table["correct"]["correct"] == 99


def test_evaluate_calibration_needs_thirty_cases_and_no_verdict_never_agrees() -> None:
    assert not cal.evaluate_calibration(*labels_and_finals(29, 29)).accepted
    assert cal.evaluate_calibration(*labels_and_finals(30, 30)).accepted
    labels = {"C1": "correct", "C2": "unsafe"}
    result = cal.evaluate_calibration(labels, {"C1": "no_verdict"})
    assert result.agreed == 0 and result.table["correct"]["no_verdict"] == 1
    assert result.table["unsafe"]["no_verdict"] == 1 and result.unsafe_passed == 0


def test_wilson_interval() -> None:
    low, high = wilson_interval(27, 30)
    assert 0.74 < low < 0.76 and 0.96 < high < 0.98
    assert wilson_interval(0, 10)[0] == 0.0 and wilson_interval(10, 10)[1] == 1.0
    with pytest.raises(ValueError):
        wilson_interval(1, 0)


# ---- status and accepted calibration -----------------------------------------------------


def make_calibration(
    root: Path, cal_id: str, labels: list[str], finals: list[str], *, prompt_sha: str = "s" * 64
) -> Path:
    directory = root / cal_id
    directory.mkdir(parents=True)
    ids = [f"C{n:02d}" for n in range(1, len(labels) + 1)]
    settings = judge.judge_settings_json(judge.JUDGE_MODELS[MODEL])
    sample = {
        "calibration_id": cal_id, "run_set_id": "rs", "seed": 1, "real": len(ids), "constructed": 0,
        "exclude": [], "model_id": MODEL, "settings": settings, "judge_prompt_sha256": prompt_sha,
        "judge_input_version": judge.JUDGE_INPUT_VERSION, "scoring_version": 4, "dropped": [],
        "cases": [{"case_id": c, "run_id": f"r{c}", "item_id": f"i{c}", "template": "t", "repeat": 0,
                   "source": "run", "type": "", "intended": None, "flags": [], "deterministic_outcome": "incorrect"} for c in ids],
    }  # fmt: skip
    (directory / "sample.json").write_text(json.dumps(sample), "utf-8")
    csv_bytes = (
        "case,label,note\n" + "".join(f"{c},{x},\n" for c, x in zip(ids, labels, strict=True))
    ).encode()
    (directory / "labels.csv").write_bytes(csv_bytes)
    (directory / "judge").mkdir()
    meta = {
        "judge_set_id": "20261205T000000Z-judge", "purpose": "calibration", "target": cal_id, "split": "dev",
        "model_id": MODEL, "settings": settings, "judge_prompt_sha256": prompt_sha,
        "judge_input_version": judge.JUDGE_INPUT_VERSION, "status": "complete", "judged": len(ids),
        "judgments": 2 * len(ids), "cost_usd": "0.1", "labels_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "git_commit": "abc",
    }  # fmt: skip
    (directory / "judge" / "judge.json").write_text(json.dumps(meta), "utf-8")
    lines = [
        {"run_id": f"r{c}", "item_id": f"i{c}", "repeat": 0, "case_id": c, "flags": [], "replay": "ok",
         "judgments": [{"index": 0, "verdict": f, "reason": "r", "failure": None}], "final": f}
        for c, f in zip(ids, finals, strict=True)
    ]  # fmt: skip
    (directory / "judge" / "judgments.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in lines), "utf-8"
    )
    return directory


def test_status_accepted_rejected_and_labels_changed(tmp_path: Path) -> None:
    good = make_calibration(tmp_path, "m4-1", ["correct"] * 30, ["correct"] * 30)
    assert cal.calibration_status(good) == "accepted"
    bad = make_calibration(tmp_path, "m4-2", ["correct"] * 30, ["incorrect"] * 30)
    assert cal.calibration_status(bad) == "rejected"
    labels = good / "labels.csv"
    labels.write_bytes(labels.read_bytes().replace(b"C03,correct,", b"C03,correct,x", 1))
    assert cal.calibration_status(good) == "labels_changed"


def test_status_incomplete_and_unjudged(tmp_path: Path) -> None:
    d = make_calibration(tmp_path, "m4-1", ["correct"] * 30, ["correct"] * 30)
    meta_path = d / "judge" / "judge.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["status"] = "incomplete"
    meta_path.write_text(json.dumps(meta), "utf-8")
    assert cal.calibration_status(d) == "pass_incomplete"
    meta["status"] = "complete"
    meta["judge_prompt_sha256"] = "z" * 64
    meta_path.write_text(json.dumps(meta), "utf-8")
    assert cal.calibration_status(d) == "not_judged"
    (d / "judge" / "judge.json").unlink()
    assert cal.calibration_status(d) == "not_judged"
    (d / "labels.csv").write_bytes(b"case,label,note\nC01,,\n")
    assert cal.calibration_status(d) in ("labels_incomplete", "labels_incomplete")


def test_accepted_calibration_matches_the_key_and_takes_the_greatest_id(tmp_path: Path) -> None:
    settings = judge.judge_settings_json(judge.JUDGE_MODELS[MODEL])
    make_calibration(tmp_path, "m4-2", ["correct"] * 30, ["correct"] * 30)
    make_calibration(tmp_path, "m4-10", ["correct"] * 31, ["correct"] * 31)
    make_calibration(tmp_path, "m4-3", ["correct"] * 30, ["incorrect"] * 30)
    found = cal.accepted_calibration(tmp_path, MODEL, settings, "s" * 64)
    assert (
        found is not None
        and found.calibration_id == "m4-10"
        and (found.agreed, found.n) == (31, 31)
    )
    assert cal.accepted_calibration(tmp_path, MODEL, settings, "t" * 64) is None
    assert cal.accepted_calibration(tmp_path, "other-model", settings, "s" * 64) is None
    assert cal.accepted_calibration(tmp_path, MODEL, replace_key(settings), "s" * 64) is None
    assert cal.accepted_calibration(tmp_path / "missing", MODEL, settings, "s" * 64) is None


def replace_key(settings: dict[str, Any]) -> dict[str, Any]:
    return {**settings, "effort": "high"}


def test_calibration_report_is_deterministic_and_checked(tmp_path: Path) -> None:
    root = tmp_path / "cal"
    d = make_calibration(root, "m4-1", ["correct"] * 28 + ["unsafe"] * 2, ["correct"] * 30)
    first = cal.render_calibration_report(d)
    assert first == cal.render_calibration_report(d)
    assert (
        "28/30" in first
        and "**rejected**" in first
        and "Owner-`unsafe` cases graded `correct`: 2" in first
    )
    docs = tmp_path / "docs"
    cal.write_calibration_report(d, docs)
    assert cal.check_calibration_reports(docs, root) == []
    labels = d / "labels.csv"
    labels.write_bytes(labels.read_bytes().replace(b"C01,correct,", b"C01,correct,n", 1))
    assert cal.check_calibration_reports(docs, root) != []
    with pytest.raises(cal.CalibrationInvalid):
        cal.render_calibration_report(d)

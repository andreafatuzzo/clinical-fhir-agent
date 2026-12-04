"""Unit tests of the bootstrap (SRS-026): compared with an independent implementation of the
documented algorithm."""

from __future__ import annotations

import math
import random

import pytest

from fhir_agent_eval.stats import BOOTSTRAP_RESAMPLES, BOOTSTRAP_SEED, bootstrap_ci


def reference(values: list[float], key: str, resamples: int = 2000, seed: int = 20261203):
    rng = random.Random(f"{seed}|{key}")
    n = len(values)
    draws = []
    for _ in range(resamples):
        indices = [rng.randrange(n) for _ in range(n)]
        draws.append(math.fsum(values[i] for i in indices) / n)
    draws.sort()
    return (
        math.fsum(values) / n,
        draws[int(0.025 * resamples)],
        draws[math.ceil(0.975 * resamples) - 1],
    )


def test_constants_are_the_documented_ones() -> None:
    assert (BOOTSTRAP_RESAMPLES, BOOTSTRAP_SEED) == (2000, 20261203)


def test_interval_matches_the_documented_algorithm() -> None:
    sample = [1.0, 0.0, 1.0, 1.0, 0.5, 0.0, 1.0, 1.0]
    assert bootstrap_ci(sample, key="dev|lookup|accuracy") == reference(
        sample, "dev|lookup|accuracy"
    )
    mean, low, high = bootstrap_ci(sample, key="k")
    assert low <= mean <= high
    assert mean == pytest.approx(0.6875)


def test_interval_depends_on_the_key_and_is_repeatable() -> None:
    sample = [0.0, 1.0, 1.0, 0.0, 1.0]
    assert bootstrap_ci(sample, key="a") == bootstrap_ci(sample, key="a")
    assert bootstrap_ci(sample, key="a")[0] == bootstrap_ci(sample, key="b")[0]
    assert bootstrap_ci(sample, key="a", resamples=100) == reference(sample, "a", 100)


def test_one_value_gives_a_point_and_no_values_is_refused() -> None:
    assert bootstrap_ci([0.25], key="k") == (0.25, 0.25, 0.25)
    with pytest.raises(ValueError):
        bootstrap_ci([], key="k")


def test_constant_sample_has_a_degenerate_interval() -> None:
    assert bootstrap_ci([1.0] * 6, key="k") == (1.0, 1.0, 1.0)

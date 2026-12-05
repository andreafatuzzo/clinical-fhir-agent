"""Percentile bootstrap with a fixed seed (SRS-026; architecture.md section 4.4.9)."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import Final

BOOTSTRAP_RESAMPLES: Final = 2000
BOOTSTRAP_SEED: Final = 20261203


def bootstrap_ci(
    values: Sequence[float],
    *,
    key: str,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float, float]:
    """(mean, lower, upper) of the 95 % percentile interval of the mean, resampling the values
    (one per question, in ``item_id`` order). ``random.Random(f"{seed}|{key}")``; per draw ``n``
    indices ``randrange(n)`` and the mean ``fsum / n``; draws sorted; lower is draw
    ``floor(0.025 B)``, upper is draw ``ceil(0.975 B) - 1``."""
    n = len(values)
    if n == 0:
        raise ValueError("no values to resample")
    mean = math.fsum(values) / n
    if n == 1:
        return mean, mean, mean
    rng = random.Random(f"{seed}|{key}")
    draws = sorted(
        math.fsum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples)
    )
    return mean, draws[math.floor(0.025 * resamples)], draws[math.ceil(0.975 * resamples) - 1]


def wilson_interval(successes: int, n: int, *, z: float = 1.96) -> tuple[float, float]:
    """95 % Wilson score interval of a proportion (SRS-030, calibration report)."""
    if n <= 0 or not 0 <= successes <= n:
        raise ValueError("wilson_interval needs 0 <= successes <= n and n > 0")
    p = successes / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)

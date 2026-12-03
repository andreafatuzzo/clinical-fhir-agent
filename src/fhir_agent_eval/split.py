"""Deterministic split of the patients into ``dev`` and ``test`` (SRS-022).

Architecture.md section 4.4.5: patients ordered by (stratum descending, SHA-256 of
``<SPLIT_SALT>|<patient_id>``), then assigned alternately ``dev``, ``test``, ``dev``, ...
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping
from typing import Final, Literal

SPLIT_SALT: Final = "clinical-fhir-agent/eval-split/v1"
SPLIT_METHOD: Final = "alternate-by-sha256-within-stratum"


def assign_splits(
    patient_ids: Iterable[str], stratum: Callable[[str], int]
) -> Mapping[str, Literal["dev", "test"]]:
    """Every patient in exactly one split; the result depends only on the inputs."""

    def key(pid: str) -> tuple[int, str]:
        return (-stratum(pid), hashlib.sha256(f"{SPLIT_SALT}|{pid}".encode()).hexdigest())

    ordered = sorted(set(patient_ids), key=key)
    return {pid: ("dev" if i % 2 == 0 else "test") for i, pid in enumerate(ordered)}

"""Cohort manifest, deterministic JSON, digests and the synthetic marker.

Implements SRS-001 (manifest, serialization N6, synthetic marker N5) and provides
``has_synthetic_marker`` used by SRS-002.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from fhir_agent.fhir.errors import ManifestError

JsonObject = dict[str, Any]

MANIFEST_FILE_NAME: Final = "manifest.json"
SCHEMA_VERSION: Final = 1
SYNTHETIC_MARKER: Final[Mapping[str, str]] = {
    "system": "http://terminology.hl7.org/CodeSystem/v3-ActReason",
    "code": "HTEST",
    "display": "test health data",
}


@dataclass(frozen=True)
class GeneratorInfo:
    name: str
    version: str
    jar_sha256: str


@dataclass(frozen=True)
class BundleFile:
    file: str
    sha256: str
    resource_counts: Mapping[str, int]


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    generator: GeneratorInfo
    seed: int
    clinician_seed: int
    reference_date: datetime.date
    configuration: Mapping[str, Any]
    resource_counts: Mapping[str, int]
    bundles: tuple[BundleFile, ...]


def dump_json(obj: object) -> bytes:
    """Serialize deterministically (SRS-001, rule N6): indent 2, UTF-8, LF, final newline."""
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def count_resources(bundle: Mapping[str, Any]) -> dict[str, int]:
    """Count ``entry[].resource.resourceType`` (the Bundle itself is not counted)."""
    counts: dict[str, int] = {}
    for entry in bundle.get("entry", []):
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if isinstance(resource, dict) and isinstance(resource.get("resourceType"), str):
            rtype = resource["resourceType"]
            counts[rtype] = counts.get(rtype, 0) + 1
    return dict(sorted(counts.items()))


def has_synthetic_marker(resource: Mapping[str, Any]) -> bool:
    """True if ``meta.security`` holds the synthetic marker (system and code; display ignored)."""
    meta = resource.get("meta")
    if not isinstance(meta, dict):
        return False
    security = meta.get("security")
    if not isinstance(security, list):
        return False
    return any(
        isinstance(c, dict)
        and c.get("system") == SYNTHETIC_MARKER["system"]
        and c.get("code") == SYNTHETIC_MARKER["code"]
        for c in security
    )


def build_manifest(
    files: Mapping[str, bytes],
    *,
    generator: GeneratorInfo,
    seed: int,
    clinician_seed: int,
    reference_date: datetime.date,
    configuration: Mapping[str, Any],
) -> Manifest:
    """Build the manifest; ``files`` maps file name to bytes, in load order (rule N7)."""
    bundles: list[BundleFile] = []
    total: dict[str, int] = {}
    for name, data in files.items():
        counts = count_resources(json.loads(data))
        bundles.append(BundleFile(name, sha256_bytes(data), counts))
        for rtype, n in counts.items():
            total[rtype] = total.get(rtype, 0) + n
    return Manifest(
        schema_version=SCHEMA_VERSION,
        generator=generator,
        seed=seed,
        clinician_seed=clinician_seed,
        reference_date=reference_date,
        configuration=dict(configuration),
        resource_counts=dict(sorted(total.items())),
        bundles=tuple(bundles),
    )


def manifest_to_bytes(manifest: Manifest) -> bytes:
    obj: JsonObject = {
        "schema_version": manifest.schema_version,
        "generator": {
            "name": manifest.generator.name,
            "version": manifest.generator.version,
            "jar_sha256": manifest.generator.jar_sha256,
        },
        "seed": manifest.seed,
        "clinician_seed": manifest.clinician_seed,
        "reference_date": manifest.reference_date.isoformat(),
        "configuration": dict(manifest.configuration),
        "resource_counts": dict(manifest.resource_counts),
        "bundles": [
            {"file": b.file, "sha256": b.sha256, "resource_counts": dict(b.resource_counts)}
            for b in manifest.bundles
        ],
    }
    return dump_json(obj)


def _need(obj: Mapping[str, Any], key: str, typ: type, where: str) -> Any:
    if key not in obj:
        raise ManifestError(f"manifest: missing field {where}{key}")
    value = obj[key]
    if not isinstance(value, typ) or (typ is int and isinstance(value, bool)):
        raise ManifestError(f"manifest: field {where}{key} must be {typ.__name__}")
    return value


def _counts(value: Any, where: str) -> dict[str, int]:
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
        for k, v in value.items()
    ):
        raise ManifestError(f"manifest: field {where} must map type names to integers")
    return dict(value)


def read_manifest(path: Path) -> Manifest:
    """Read a manifest; ``ManifestError`` if missing, invalid JSON, missing field or wrong type."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ManifestError(f"manifest {path} cannot be read: {exc}") from exc
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise ManifestError(f"manifest {path} is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ManifestError(f"manifest {path}: top level must be an object")
    gen = _need(obj, "generator", dict, "")
    try:
        ref = datetime.date.fromisoformat(_need(obj, "reference_date", str, ""))
    except ValueError as exc:
        raise ManifestError(f"manifest {path}: invalid reference_date: {exc}") from exc
    bundles_raw = _need(obj, "bundles", list, "")
    bundles: list[BundleFile] = []
    for i, b in enumerate(bundles_raw):
        if not isinstance(b, dict):
            raise ManifestError(f"manifest {path}: bundles[{i}] must be an object")
        bundles.append(
            BundleFile(
                _need(b, "file", str, f"bundles[{i}]."),
                _need(b, "sha256", str, f"bundles[{i}]."),
                _counts(_need(b, "resource_counts", dict, f"bundles[{i}]."), "bundles[].counts"),
            )
        )
    return Manifest(
        schema_version=_need(obj, "schema_version", int, ""),
        generator=GeneratorInfo(
            _need(gen, "name", str, "generator."),
            _need(gen, "version", str, "generator."),
            _need(gen, "jar_sha256", str, "generator."),
        ),
        seed=_need(obj, "seed", int, ""),
        clinician_seed=_need(obj, "clinician_seed", int, ""),
        reference_date=ref,
        configuration=_need(obj, "configuration", dict, ""),
        resource_counts=_counts(_need(obj, "resource_counts", dict, ""), "resource_counts"),
        bundles=tuple(bundles),
    )

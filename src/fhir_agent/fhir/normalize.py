"""Normalize Synthea FHIR output into the committed cohort bundles.

Implements SRS-001, rules N1-N5 and N7 of docs/regulatory/architecture.md section 4.1.2
(N6, serialization, is ``manifest.dump_json``). Deterministic and fail-closed: any form the
rules do not expect raises ``NormalizationError`` naming file, resource and reference.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fhir_agent.fhir.errors import NormalizationError
from fhir_agent.fhir.manifest import SYNTHETIC_MARKER, JsonObject

ORGANIZATIONS_FILE = "organizations.json"
PRACTITIONERS_FILE = "practitioners.json"

_URN_RE = re.compile(r"^urn:uuid:([0-9a-fA-F-]{36})$")
_LITERAL_RE = re.compile(r"^([A-Z][A-Za-z]+)/([A-Za-z0-9\-.]{1,64})$")
_CONDITIONAL_RE = re.compile(r"^([A-Z][A-Za-z]+)\?identifier=([^|&]*)\|([^|&]*)$")


def _load(path: Path) -> JsonObject:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NormalizationError(f"{path.name}: cannot read as JSON: {exc}") from exc
    if (
        not isinstance(obj, dict)
        or obj.get("resourceType") != "Bundle"
        or not isinstance(obj.get("entry"), list)
    ):
        raise NormalizationError(f"{path.name}: not a Bundle with entries")
    return obj


def _entries(name: str, bundle: JsonObject) -> list[tuple[JsonObject, JsonObject]]:
    out: list[tuple[JsonObject, JsonObject]] = []
    for i, entry in enumerate(bundle["entry"]):
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if not isinstance(resource, dict) or not isinstance(resource.get("resourceType"), str):
            raise NormalizationError(f"{name}: entry {i} has no resource with a resourceType")
        out.append((entry, resource))
    return out


def _classify(files: list[Path]) -> dict[str, Path]:
    """N1: map output file name to the committed file name."""
    mapping: dict[str, Path] = {}
    orgs = [f for f in files if f.name.startswith("hospitalInformation")]
    pracs = [f for f in files if f.name.startswith("practitionerInformation")]
    if len(orgs) != 1:
        raise NormalizationError(f"expected exactly one hospitalInformation*.json, got {len(orgs)}")
    if len(pracs) != 1:
        raise NormalizationError(
            f"expected exactly one practitionerInformation*.json, got {len(pracs)}"
        )
    mapping[ORGANIZATIONS_FILE] = orgs[0]
    mapping[PRACTITIONERS_FILE] = pracs[0]
    return mapping


def _walk_references(node: Any, where: str, fix: Any) -> None:
    """Call ``fix(where, value)`` on every string value of a key ``reference``; replace it."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "reference" and isinstance(value, str):
                node[key] = fix(where, value)
            else:
                _walk_references(value, where, fix)
    elif isinstance(node, list):
        for item in node:
            _walk_references(item, where, fix)


def normalize_synthea_output(fhir_dir: Path) -> dict[str, JsonObject]:
    """Return normalized bundles (file name -> bundle) in load order (rule N7)."""
    files = sorted(p for p in fhir_dir.glob("*.json") if p.is_file())
    if not files:
        raise NormalizationError(f"no *.json files in {fhir_dir}")
    special = _classify(files)
    special_paths = set(special.values())
    parsed: dict[str, JsonObject] = {}
    source_name: dict[str, str] = {}
    patients: dict[str, JsonObject] = {}
    for name, path in special.items():
        parsed[name] = _load(path)
        source_name[name] = path.name
    for path in files:
        if path in special_paths:
            continue
        bundle = _load(path)
        found = [r for _, r in _entries(path.name, bundle) if r["resourceType"] == "Patient"]
        if len(found) != 1:
            raise NormalizationError(f"{path.name}: expected exactly one Patient, got {len(found)}")
        pid = _uuid_of_patient(path.name, bundle)
        out_name = f"patient-{pid}.json"
        if out_name in parsed:
            raise NormalizationError(f"{path.name}: duplicate patient {pid}")
        parsed[out_name] = bundle
        source_name[out_name] = path.name
        patients[out_name] = bundle

    # N2: ids and uniqueness; first pass builds the indexes of N4.
    urn_index: dict[str, str] = {}
    ident_index: dict[tuple[str, str, str], list[str]] = {}
    known: set[tuple[str, str]] = set()
    for name, bundle in parsed.items():
        for entry, resource in _entries(source_name[name], bundle):
            rtype = resource["resourceType"]
            full_url = entry.get("fullUrl")
            m = _URN_RE.match(full_url) if isinstance(full_url, str) else None
            if not m:
                raise NormalizationError(
                    f"{source_name[name]}: {rtype} fullUrl {full_url!r} is not urn:uuid:<uuid>"
                )
            uid = m.group(1)
            existing = resource.get("id")
            if existing is not None and existing != uid:
                raise NormalizationError(
                    f"{source_name[name]}: {rtype} id {existing!r} differs from fullUrl {uid}"
                )
            resource["id"] = uid
            if (rtype, uid) in known:
                raise NormalizationError(f"{source_name[name]}: duplicate {rtype}/{uid}")
            known.add((rtype, uid))
            if m.group(0) in urn_index:
                raise NormalizationError(f"{source_name[name]}: duplicate fullUrl {full_url}")
            urn_index[m.group(0)] = f"{rtype}/{uid}"
            identifiers = resource.get("identifier")
            for ident in identifiers if isinstance(identifiers, list) else []:
                if isinstance(ident, dict) and "system" in ident and "value" in ident:
                    key = (rtype, str(ident["system"]), str(ident["value"]))
                    ident_index.setdefault(key, []).append(f"{rtype}/{uid}")

    # N3, N4, N5 per resource.
    for name, bundle in parsed.items():
        src = source_name[name]
        bundle["type"] = "transaction"  # N3: Synthea writes hospital/practitioner files as batch
        for entry, resource in _entries(src, bundle):
            rtype, rid = resource["resourceType"], resource["id"]
            entry["request"] = {"method": "PUT", "url": f"{rtype}/{rid}"}
            ctx = f"{src}: {rtype}/{rid}"

            def fix(where: str, ref: str) -> str:
                if ref.startswith("#"):
                    return ref
                if ref.startswith("urn:uuid:"):
                    if ref in urn_index:
                        return urn_index[ref]
                    raise NormalizationError(f"{where}: unresolved reference {ref!r}")
                cm = _CONDITIONAL_RE.match(ref)
                if cm:
                    matches = ident_index.get((cm.group(1), cm.group(2), cm.group(3)), [])
                    if len(matches) == 1:
                        return matches[0]
                    raise NormalizationError(
                        f"{where}: conditional reference {ref!r} has {len(matches)} matches"
                    )
                lm = _LITERAL_RE.match(ref)
                if lm and (lm.group(1), lm.group(2)) in known:
                    return ref
                raise NormalizationError(f"{where}: unsupported or unresolved reference {ref!r}")

            _walk_references(resource, ctx, fix)
            _add_marker(resource)
    return {name: parsed[name] for name in _load_order(parsed)}


def _uuid_of_patient(name: str, bundle: JsonObject) -> str:
    for entry in bundle["entry"]:
        resource = entry["resource"]
        if resource["resourceType"] == "Patient":
            m = _URN_RE.match(str(entry.get("fullUrl")))
            if not m:
                raise NormalizationError(f"{name}: Patient fullUrl is not urn:uuid:<uuid>")
            return m.group(1)
    raise NormalizationError(f"{name}: no Patient")  # pragma: no cover


def _add_marker(resource: JsonObject) -> None:
    """N5: append the synthetic marker to meta.security, without duplicating."""
    meta = resource.setdefault("meta", {})
    security = meta.setdefault("security", [])
    for coding in security:
        if (
            isinstance(coding, dict)
            and coding.get("system") == SYNTHETIC_MARKER["system"]
            and coding.get("code") == SYNTHETIC_MARKER["code"]
        ):
            return
    security.append(dict(SYNTHETIC_MARKER))


def _load_order(parsed: dict[str, JsonObject]) -> list[str]:
    """N7: organizations, practitioners, then patient files by name."""
    rest = sorted(n for n in parsed if n not in (ORGANIZATIONS_FILE, PRACTITIONERS_FILE))
    return [ORGANIZATIONS_FILE, PRACTITIONERS_FILE, *rest]

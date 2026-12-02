"""Generate the synthetic cohort with Synthea and write the normalized bundles (SRS-001).

Usage (from ``product/``): ``uv run python scripts/generate_cohort.py [--check]``.
Exit codes: 0 ok, 2 usage, 3 jar missing or digest mismatch, 4 Java missing, 5 Synthea
failed, 6 normalization failed or wrong patient count, 7 ``--check`` found differences.
See docs/regulatory/architecture.md section 4.1.2.
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fhir_agent.fhir.errors import NormalizationError
from fhir_agent.fhir.manifest import (
    MANIFEST_FILE_NAME,
    GeneratorInfo,
    build_manifest,
    dump_json,
    manifest_to_bytes,
    sha256_file,
)
from fhir_agent.fhir.normalize import normalize_synthea_output

NORMALIZATION_VERSION = 1

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _run(cmd: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False, **kwargs)


def synthea_arguments(config: dict[str, Any]) -> list[str]:
    """Synthea argument list without ``--exporter.baseDirectory`` (also recorded in the manifest)."""
    ref = datetime.date.fromisoformat(config["reference_date"])
    args = [
        "-p",
        str(config["population"]),
        "-s",
        str(config["seed"]),
        "-cs",
        str(config["clinician_seed"]),
        "-r",
        ref.strftime("%Y%m%d"),
    ]
    args += [f"--{k}={v}" for k, v in config["properties"].items()]
    return args


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    runner: Runner = _run,
) -> int:
    parser = argparse.ArgumentParser(description="Generate the synthetic FHIR cohort.")
    parser.add_argument(
        "--check", action="store_true", help="write nothing; exit 7 if output differs"
    )
    options = parser.parse_args(argv)
    root = root or Path(__file__).resolve().parents[1]
    config = json.loads((root / "data/synthea/cohort.json").read_text(encoding="utf-8"))
    gen = config["generator"]
    jar = root / "data/synthea" / gen["jar"]

    if not jar.is_file() or sha256_file(jar) != gen["jar_sha256"]:
        print(
            f"Synthea jar missing or SHA-256 differs from cohort.json: {jar}\n"
            f"Download it from {gen['jar_url']}",
            file=sys.stderr,
        )
        return 3
    try:
        java = runner(["java", "-version"])
        java_ok = java.returncode == 0
    except OSError:
        java_ok = False
    if not java_ok:
        print("Java not found: `java -version` failed", file=sys.stderr)
        return 4

    arguments = synthea_arguments(config)
    with tempfile.TemporaryDirectory() as tmp:
        cmd = ["java", "-jar", str(jar), *arguments, f"--exporter.baseDirectory={tmp}/"]
        result = runner(cmd, cwd=tmp)
        if result.returncode != 0:
            tail = "\n".join(result.stderr.splitlines()[-20:])
            print(f"Synthea failed (exit {result.returncode}):\n{tail}", file=sys.stderr)
            return 5
        try:
            bundles = normalize_synthea_output(Path(tmp) / "fhir")
        except NormalizationError as exc:
            print(f"Normalization failed: {exc}", file=sys.stderr)
            return 6

    patients = [n for n in bundles if n.startswith("patient-")]
    if len(patients) != config["population"]:
        print(
            f"Expected {config['population']} patient bundles, got {len(patients)}",
            file=sys.stderr,
        )
        return 6

    files = {name: dump_json(bundle) for name, bundle in bundles.items()}
    manifest = build_manifest(
        files,
        generator=GeneratorInfo(gen["name"], gen["version"], gen["jar_sha256"]),
        seed=config["seed"],
        clinician_seed=config["clinician_seed"],
        reference_date=datetime.date.fromisoformat(config["reference_date"]),
        configuration={
            "population": config["population"],
            "properties": config["properties"],
            "arguments": arguments,
            "normalization_version": NORMALIZATION_VERSION,
        },
    )
    files[MANIFEST_FILE_NAME] = manifest_to_bytes(manifest)

    out = root / "data/bundles"
    if options.check:
        differing = []
        for name, data in files.items():
            target = out / name
            if not target.is_file() or target.read_bytes() != data:
                differing.append(name)
        committed = {p.name for p in out.glob("*.json")} if out.is_dir() else set()
        differing += sorted(committed - set(files))
        if differing:
            print(f"{len(differing)} file(s) differ or are missing:", file=sys.stderr)
            for name in differing:
                print(f"  {name}", file=sys.stderr)
            return 7
        print(f"OK: {len(files)} files byte-identical")
        return 0

    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    for name, data in files.items():
        (out / name).write_bytes(data)
    print(f"Wrote {len(files)} files to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

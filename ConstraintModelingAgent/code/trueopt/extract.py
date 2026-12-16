"""Extract the unmodified TrueOpt modules used by the local adapter."""

import hashlib
from pathlib import Path
import sys
from zipfile import ZipFile


archive, expected_hash, destination = sys.argv[1:]
archive = Path(archive)
destination = Path(destination)
hasher = hashlib.sha256()
with archive.open("rb") as source:
    for block in iter(lambda: source.read(1024 * 1024), b""):
        hasher.update(block)
    if hasher.hexdigest() != expected_hash:
        raise ValueError(f"TrueOpt ZIP SHA-256 mismatch: {archive}")

    with ZipFile(source) as release:
        root = f"{archive.stem}/pi/packages/modeling-agent/src"
        for module in (
            "artifacts.ts",
            "capabilities.ts",
            "compiler.ts",
            "indicator-lowering.ts",
            "schema.ts",
            "sets.ts",
            "validation.ts",
        ):
            (destination / module).write_bytes(release.read(f"{root}/{module}"))

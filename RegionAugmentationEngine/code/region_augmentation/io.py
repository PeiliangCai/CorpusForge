"""Strict input decoding and atomic artifact writes."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


class InputError(ValueError):
    """An input cannot be used by the current T3 implementation."""


def _unique_object(items):
    value = dict(items)
    if len(value) != len(items):
        raise InputError("JSON contains a duplicate field")
    return value


def _invalid_number(value):
    raise InputError(f"JSON number {value} is not finite")


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_invalid_number)
    except (ValueError, OSError) as error:
        raise InputError(f"{path}: {error}") from error


def canonical_digest(value):
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(serialized.encode("utf-8")).hexdigest()


def file_digest(path):
    with Path(path).open("rb") as handle:
        return sha256(handle.read()).hexdigest()


@contextmanager
def atomic_output(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".t3-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            yield handle
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with atomic_output(path) as handle:
        handle.write(data.encode("utf-8"))


def write_bytes(path, data):
    with atomic_output(path) as handle:
        handle.write(data)


def require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{label} must be non-empty text")
    return value


def require_count(value, label):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise InputError(f"{label} must be a non-negative safe integer")
    return value

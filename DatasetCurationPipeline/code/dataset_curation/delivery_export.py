"""Cache verified source files and publish a portable, checksummed delivery."""

from contextlib import contextmanager
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo


SCHEMA = "t4-image-text-delivery-1"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_EXTENSION = re.compile(r"\.[a-z0-9]{1,8}\Z")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identity(value):
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _file_info(path):
    with path.open("rb") as handle:
        return {"sha256": _stream_digest(handle), "size": handle.tell()}


def _stream_digest(handle):
    checksum = sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


def cache_asset(cache_dir, descriptor):
    path = Path(descriptor["path"])
    digest = descriptor["sha256"]
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError(f"invalid asset digest for {path}")
    extension = path.suffix.lower()
    name = digest + extension if _EXTENSION.fullmatch(extension) else digest
    stored = cache_dir / digest
    if not stored.is_file():
        cache_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=cache_dir, prefix=".asset-", delete=False) as handle:
            temporary = Path(handle.name)
            try:
                with path.open("rb") as source:
                    shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())
                if _file_info(temporary)["sha256"] != digest:
                    raise ValueError(f"asset has changed since screening: {path}")
                os.replace(temporary, stored)
            finally:
                temporary.unlink(missing_ok=True)
    info = _file_info(stored)
    if info["sha256"] != digest:
        raise ValueError(f"T4 cached asset has changed: {stored}")
    return {"path": f"assets/{name}", **info}


def _write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=True)
    path.write_text(data + "\n", encoding="utf-8")


def _make_delivery(root, cache_dir, snapshot):
    bundle = root / "deliverable"
    bundle.mkdir()
    assets = {}
    for row in snapshot["reviews"]["rounds"]:
        for descriptor in row["source"].values():
            assets[descriptor["path"]] = descriptor
    for pair in snapshot["pairs"]:
        for descriptor in pair["assets"].values():
            assets[descriptor["path"]] = descriptor
        caption_path = bundle / pair["caption_path"]
        caption_path.parent.mkdir(exist_ok=True)
        caption_path.write_text(pair["caption"]["text"] + "\n", encoding="utf-8")
    for path, descriptor in assets.items():
        destination = bundle / path
        destination.parent.mkdir(exist_ok=True)
        shutil.copyfile(cache_dir / descriptor["sha256"], destination)
        if _file_info(destination) != {"sha256": descriptor["sha256"], "size": descriptor["size"]}:
            raise ValueError(f"cached asset could not be verified for export: {path}")
    _write_json(bundle / "summary.json", snapshot["summary"])
    _write_json(bundle / "reviews.json", snapshot["reviews"])
    _write_json(bundle / "pairs.json", snapshot["pairs"])
    if snapshot["feedback"] is not None:
        _write_json(root / "feedback.json", snapshot["feedback"])
        _write_json(bundle / "feedback.json", snapshot["feedback"])
    if snapshot["rule_feedback"]:
        _write_json(bundle / "rule-feedback.json", snapshot["rule_feedback"])
    if snapshot["rule_rechecks"]:
        _write_json(bundle / "rule-rechecks.json", snapshot["rule_rechecks"])
    manifest = {
        "schema_version": SCHEMA, "publication_id": snapshot["publication_id"],
        **{key: snapshot["summary"][key] for key in
           ("task_id", "batch_id", "round_id", "binding", "review_binding", "engineering_only", "caption_format")},
        "sample_count": len(snapshot["pairs"]),
        "files": {path.relative_to(bundle).as_posix(): _file_info(path) for path in sorted(bundle.rglob("*"))
                  if path.is_file()},
    }
    _write_json(bundle / "manifest.json", manifest)
    with ZipFile(root / "delivery.zip", "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for member in sorted(bundle.rglob("*")):
            if member.is_file():
                info = ZipInfo(member.relative_to(bundle).as_posix())
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                with member.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
                    shutil.copyfileobj(source, target)


def _published_id(directory):
    manifest = directory / "deliverable" / "manifest.json"
    if manifest.is_file():
        return json.loads(manifest.read_text(encoding="utf-8")).get("publication_id")
    if (directory / "deliverable").exists():
        raise ValueError(f"output already has an unrecognized deliverable: {directory}")
    return None


def publish(output_dir, cache_dir, snapshot):
    output_dir.mkdir(parents=True, exist_ok=True)
    publication_id = snapshot["publication_id"]
    with (output_dir / ".delivery.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing_id = _published_id(output_dir)
        destination = (output_dir / "publications" / publication_id
                       if existing_id is not None and existing_id != publication_id else output_dir)
        published = _published_id(destination)
        if published is not None and published != publication_id:
            raise ValueError(f"output already contains a different delivery: {destination}")
        paths = {"bundle_dir": destination / "deliverable", "archive_path": destination / "delivery.zip",
                 "feedback_path": destination / "feedback.json" if snapshot["feedback"] is not None else None}
        if published is not None:
            for path in (paths["bundle_dir"], paths["archive_path"]):
                if path.exists() and read_delivery(path)["manifest"]["publication_id"] != publication_id:
                    raise ValueError(f"existing delivery has a different publication ID: {path}")
            feedback_path = paths["feedback_path"]
            if feedback_path is not None and feedback_path.exists():
                if json.loads(feedback_path.read_text(encoding="utf-8")) != snapshot["feedback"]:
                    raise ValueError(f"existing feedback has changed: {feedback_path}")
        if published is not None and all(path is None or path.exists() for path in paths.values()):
            return paths
        if published is None and any((destination / name).exists() for name in ("delivery.zip", "feedback.json")):
            raise ValueError(f"output already has an unrecognized archive or feedback: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".t4-delivery-", dir=destination) as temporary:
            staging = Path(temporary)
            _make_delivery(staging, cache_dir, snapshot)
            for path in paths.values():
                if path is not None and not path.exists():
                    os.replace(staging / path.name, path)
        return paths


def _relative(name):
    if not isinstance(name, str) or "\\" in name:
        raise ValueError(f"unsafe delivery member: {name!r}")
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != name:
        raise ValueError(f"unsafe delivery member: {name!r}")
    return path


@contextmanager
def _open_delivery(path):
    path = Path(path).resolve()
    if path.is_dir():
        def open_member(name):
            member = (path / _relative(name)).resolve()
            if not member.is_relative_to(path):
                raise ValueError(f"delivery member escapes its directory: {name}")
            return member.open("rb")

        yield open_member, None
    else:
        try:
            with ZipFile(path) as archive:
                names = archive.namelist()
                if len(names) != len(set(names)):
                    raise ValueError("delivery archive has duplicate entries")

                def open_member(name):
                    _relative(name)
                    return archive.open(name)

                yield open_member, set(names)
        except (BadZipFile, KeyError) as error:
            raise ValueError(f"invalid delivery archive: {path}") from error


def _load_member(open_member, name):
    with open_member(name) as handle:
        return json.load(handle)


def read_delivery(path):
    """Verify and read metadata and every image–text pair from a directory or ZIP."""
    try:
        return _read_delivery(path)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"invalid delivery metadata: {error}") from error


def _read_delivery(path):
    with _open_delivery(path) as (open_member, names):
        manifest = _load_member(open_member, "manifest.json")
        if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA:
            raise ValueError("expected a t4-image-text-delivery-1 manifest")
        files = manifest["files"]
        if names is not None and names != set(files) | {"manifest.json"}:
            raise ValueError("archive entries differ from the delivery manifest")
        for name, info in files.items():
            with open_member(name) as handle:
                digest = _stream_digest(handle)
                if digest != info["sha256"] or handle.tell() != info["size"]:
                    raise ValueError(f"delivery member checksum or size differs: {name}")
        summary = _load_member(open_member, "summary.json")
        reviews = _load_member(open_member, "reviews.json")
        pairs = _load_member(open_member, "pairs.json")
        context = ("task_id", "batch_id", "round_id", "binding", "review_binding", "engineering_only", "caption_format")
        if (manifest["sample_count"] != summary["selected_count"] or len(pairs) != manifest["sample_count"]
                or len({pair["pair_id"] for pair in pairs}) != len(pairs)
                or any(summary[key] != manifest[key] for key in context)):
            raise ValueError("delivery metadata differs from its manifest or pair index")
        for pair in pairs:
            if any(pair[key] != manifest[key] for key in ("task_id", "batch_id", "engineering_only")):
                raise ValueError(f"pair belongs to a different task or batch: {pair['pair_id']}")
            for asset in pair["assets"].values():
                if files.get(asset["path"]) != {"sha256": asset["sha256"], "size": asset["size"]}:
                    raise ValueError(f"pair asset is missing or differs from the manifest: {asset['path']}")
            if pair["caption_path"] not in files or not {"original_slice", "candidate_slice"} <= pair["assets"].keys():
                raise ValueError(f"pair has no original slice, candidate slice or caption: {pair['pair_id']}")
            if pair["image_input"]["path"] != pair["assets"]["candidate_slice"]["path"]:
                raise ValueError(f"pair image input does not refer to the candidate slice: {pair['pair_id']}")
            with open_member(pair["caption_path"]) as handle:
                if handle.read().decode("utf-8") != pair["caption"]["text"] + "\n":
                    raise ValueError(f"pair caption differs from the index: {pair['pair_id']}")
        return {"manifest": manifest, "summary": summary, "reviews": reviews, "pairs": pairs,
                "feedback": _load_member(open_member, "feedback.json") if "feedback.json" in files else None,
                "rule_feedback": _load_member(open_member, "rule-feedback.json") if "rule-feedback.json" in files else [],
                "rule_rechecks": _load_member(open_member, "rule-rechecks.json") if "rule-rechecks.json" in files else []}


def read_pair(path, pair_id):
    records = read_delivery(path)
    for pair in records["pairs"]:
        if pair["pair_id"] == pair_id:
            member = pair["assets"]["candidate_slice"]["path"]
            with _open_delivery(path) as (open_member, _), open_member(member) as handle:
                image = handle.read()
            if sha256(image).hexdigest() != pair["assets"]["candidate_slice"]["sha256"]:
                raise ValueError(f"candidate slice changed during readback: {pair_id}")
            return {"pair": pair, "image": image, "text": pair["caption"]["text"]}
    raise ValueError(f"delivery has no pair {pair_id}")

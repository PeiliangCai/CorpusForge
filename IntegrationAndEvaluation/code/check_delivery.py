"""Check T4 delivery lineage and counts, or replay two repository engineering tasks."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from contextlib import nullcontext
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile


REPO = Path(__file__).resolve().parents[2]
T3 = REPO / "RegionAugmentationEngine/code"
T4 = REPO / "DatasetCurationPipeline/code"
sys.dont_write_bytecode = True
sys.path.insert(0, str(T4))

from dataset_curation.captions import make_caption
from dataset_curation.delivery_distribution import distribution_report, distribution_rules
from dataset_curation.delivery_export import identity, read_delivery


class DeliveryError(ValueError):
    """A T4 publication does not reconcile with its recorded sources."""


def require(condition, message):
    if not condition:
        raise DeliveryError(message)


def same_fields(actual, expected, fields, description):
    for field in fields:
        require(actual[field] == expected[field], f"{description} differs on {field}")


def index_by(rows, field):
    result = {row[field]: row for row in rows}
    require(len(result) == len(rows), f"delivery repeats a {field}")
    return result


def registered_member(files, descriptor):
    name = descriptor["path"]
    require(files.get(name) == {key: descriptor[key] for key in ("sha256", "size")},
            f"source file does not match the delivery inventory: {name}")
    return name


def read_verified_member(root, archive, files, descriptor):
    name = registered_member(files, descriptor)
    if archive is not None:
        data = archive.read(name)
    else:
        member = (root / name).resolve()
        require(member.is_relative_to(root), f"source file escapes the delivery directory: {name}")
        data = member.read_bytes()
    require(len(data) == descriptor["size"] and sha256(data).hexdigest() == descriptor["sha256"],
            f"delivery member changed during readback: {name}")
    return data


def read_candidate_arrays(pair, read_member):
    candidate = pair["assets"]["candidate_slice"]
    pointer = pair["image_input"]
    path = candidate["path"]
    pair_id = pair["pair_id"]
    require(pointer["path"] == path and pointer["purpose"] == "candidate_pixels",
            f"pair {pair_id} image input does not point to its candidate asset")
    require(pointer.get("scope", pair["caption"]["scope"]) == pair["caption"]["scope"],
            f"pair {pair_id} image scope differs from its caption scope")
    if Path(path).suffix.lower() != ".npz":
        return None
    require(pointer.get("container") == "npz" and pointer.get("array") == "image"
            and pointer.get("scope") == pair["caption"]["scope"], f"pair {pair_id} has an invalid NPZ image pointer")
    annotation = pair.get("annotation", {})
    require(annotation.get("path") == path and annotation.get("container") == "npz"
            and annotation.get("array") == "lesion_labels"
            and annotation.get("scope", pair["caption"]["scope"]) == pair["caption"]["scope"],
            f"pair {pair_id} annotation does not point to its candidate labels")

    try:
        import numpy as np
    except ModuleNotFoundError as error:
        raise DeliveryError("NumPy is required to read candidate NPZ arrays. Install the T3 requirements.") from error
    with np.load(BytesIO(read_member(candidate)), allow_pickle=False) as arrays:
        require(len(arrays.files) == len(set(arrays.files)), f"pair {pair_id} has duplicate NPZ entries")
        image, labels = arrays[pointer["array"]], arrays[annotation["array"]]
        facts = pair["facts"]
        grid = list(image.shape)
        require(image.ndim == 2 and image.dtype.kind in "iuf" and np.isfinite(image).all()
                and labels.dtype.kind in "iu" and labels.shape == image.shape and grid == facts["grid_shape_rc"],
                f"pair {pair_id} image or annotation differs from its reviewed grid")
        label = pair["lesion"]["candidate_label"]
        target_pixels = int(np.count_nonzero(labels == label))
        require(type(label) is int and label > 0 and label == facts["candidate_label"]
                and target_pixels > 0 and target_pixels == facts["candidate_area_pixels"],
                f"pair {pair_id} candidate annotation differs from the reviewed target")
    return {"container": "npz", "grid_shape_rc": grid, "target_label": label, "target_pixels": target_pixels}


def portable_image(record, assets, role):
    return {**record, "slice": assets[f"{role}_slice"], "overlay": assets[f"{role}_overlay"]}


def check_pair(pair, review, bundle, round_id, read_member):
    description = f"pair {pair['pair_id']} and its selected review"
    same_fields(pair, review, ("candidate_id", "tendency_id", "tendency", "material_id", "lesion", "facts",
                               "assets", "generation_binding", "review_binding"), description)
    require(pair["round_id"] == round_id, f"{description} differ on round_id")
    assets = pair["assets"]
    for role in ("original", "candidate"):
        require(pair[role] == portable_image(review[role], assets, role),
                f"{description} differ on {role} data or artifacts")
    require(pair["allowed_region"] == assets["region_masks"], f"{description} differ on the allowed region")
    provenance = review["original"].get("provenance") or {}
    grouping = pair.get("case_grouping", {})
    require(all(provenance.get(key) == value for key, value in grouping.items()),
            f"{description} differ on source grouping")
    expected_id = identity({"task_id": bundle["task_id"], "batch_id": bundle["batch_id"],
                            "original_slice": assets["original_slice"]["sha256"],
                            "candidate_content": review["candidate"]["content_sha256"],
                            "lesion_id": review["lesion"]["id"]})
    require(pair["pair_id"] == expected_id, f"{description} lack the bound task and sample identity")
    caption = pair["caption"]
    expected_caption = make_caption(review, bundle["caption_format"])
    if expected_caption and "measurements" in caption and "measurements" not in expected_caption:
        # Early short captions also included their verified measurement fields.
        measurement = make_caption(review, "measurement") or {}
        expected_caption["measurements"] = measurement.get("measurements", {})
    require(caption == expected_caption, f"{description} differ on caption or its basis")
    return {"pair_id": pair["pair_id"], "caption": caption, "caption_path": pair["caption_path"],
            "image_input": pair["image_input"], "case_grouping": grouping,
            "candidate_array_readback": read_candidate_arrays(pair, read_member)}


def verify_review_version(review, bundle, record, read_member, authorities):
    generation, reviewed = bundle["binding"], review["review_binding"]
    candidate_id = review["candidate_id"]
    sources = record["source"]
    matching_sources = [row["review_rule_source"] for row in (review, *review.get("history", []))
                        if row["review_binding"] == reviewed and "review_rule_source" in row]
    if matching_sources:
        linked = matching_sources[0]
        require(all(source == linked for source in matching_sources) and linked in sources.values(),
                f"candidate {candidate_id} has conflicting or unregistered review rules")
        registered_member(bundle["files"], linked)
    else:
        linked = None
    if reviewed == generation:
        require(linked in (None, sources["rule_source"]), f"candidate {candidate_id} identifies different generation rules")
        return "generation_rule_source"
    if reviewed == record["review_binding"]:
        require(linked in (None, sources["review_rule_source"]), f"candidate {candidate_id} identifies different review rules")
        linked = sources["review_rule_source"]
    if linked is None:
        return "historical_rule_source_unavailable"

    from dataset_curation._screening_input import archived_review_authority

    key = (linked["sha256"], reviewed["config_revision"])
    if key not in authorities:
        with NamedTemporaryFile(suffix=".json") as rules:
            rules.write(read_member(linked))
            rules.flush()
            authorities[key] = archived_review_authority({**linked, "path": rules.name}, reviewed)
    authority = authorities[key]
    require(authority.engineering_only is bundle["engineering_only"]
            and authority.tendencies.get(review["tendency_id"]) == review["reviewed_tendency"],
            f"candidate {candidate_id} differs from its archived T2 review authority")
    return "archived_t2_review_rule_source"


def check_revision_bindings(bundle, rounds):
    generation = bundle["binding"]
    by_revision = {generation["config_revision"]: generation}
    for record in rounds:
        latest = record["review_binding"]
        bindings = [latest]
        for review in record["reviews"]:
            bindings.extend(item["review_binding"] for item in (review, *review.get("history", [])))
        for binding in bindings:
            same_fields(binding, generation, ("task_id", "config_id"), "T4 review version ownership")
            revision = binding["config_revision"]
            require(type(revision) is int and generation["config_revision"] <= revision <= latest["config_revision"],
                    "T4 review version is outside the round's revision range")
            require(by_revision.setdefault(revision, binding) == binding,
                    f"T4 review binding differs at the same config revision {revision}")


def check_candidate(native, review, tendency, bundle, round_record, unclaimed_pairs, read_member, authorities):
    candidate_id = native["candidate_id"]
    description = f"candidate {candidate_id} and its T4 review"
    same_fields(native, bundle, ("binding", "batch_id", "engineering_only"), f"candidate {candidate_id} ownership")
    require(native["round_id"] == round_record["round_id"], f"candidate {candidate_id} belongs to another round")
    same_fields(review, native, ("run_id", "material_id", "tendency_id", "tendency", "lesion", "method"), description)
    same_fields(native["tendency"], tendency["tendency"], tendency["tendency"], f"candidate {candidate_id} full tendency")
    generation, reviewed = review["generation_binding"], review["review_binding"]
    require(generation == bundle["binding"], f"{description} differ on generation binding")
    verified_tendency = review["reviewed_tendency"]
    same_fields(verified_tendency, native["tendency"], ("id", "original_text"), f"{description} tendency origin")
    require(verified_tendency["version"] == review["tendency_version"], f"{description} differ on review tendency version")
    if reviewed == generation:
        require(verified_tendency == tendency["tendency"], f"{description} differ on unrevised tendency")
    elif reviewed == round_record["review_binding"]:
        require(verified_tendency["version"] == tendency["review_tendency_version"]
                and verified_tendency["rules"] == tendency["rules"], f"{description} differ on revised tendency rules")
    review_version_verification = verify_review_version(review, bundle, round_record, read_member, authorities)

    asset_sources = {"original_slice": native["original"]["slice"], "original_overlay": native["original"]["overlay"],
                     "candidate_slice": native["candidate"]["slice"], "candidate_overlay": native["candidate"]["overlay"],
                     "region_masks": native["allowed_region"]}
    for role, record in asset_sources.items():
        require(review["assets"][role]["sha256"] == record["sha256"], f"{description} differ on {role} digest")

    status, selected = review["status"], review["selected"]
    require(status in {"passed", "excluded", "pending_review", "rule_gap"} and type(selected) is bool,
            f"{description} have an invalid selection decision")
    assets = review["assets"]
    # Older publications preserved the T3 paths in reviews. A selected T4 review may now use a portable descriptor.
    for role in ("original", "candidate"):
        expected = portable_image(native[role], assets, role) if selected else native[role]
        require(review[role] == native[role] or review[role] == expected,
                f"{description} differ on {role} data or artifacts")
    require(review["allowed_region"] == native["allowed_region"]
            or (selected and review["allowed_region"] == assets["region_masks"]),
            f"{description} differ on the allowed region")
    unchanged = review["facts"]["unchanged_image"]
    proof = {
        "candidate_id": candidate_id, "run_id": native["run_id"], "material_id": native["material_id"],
        "source_slice_sha256": asset_sources["original_slice"]["sha256"],
        "candidate_slice_sha256": asset_sources["candidate_slice"]["sha256"],
        "lesion": review["lesion"], "tendency_id": native["tendency_id"],
        "tendency_version": native["tendency"]["version"], "review_tendency_version": review["tendency_version"],
        "review_binding": reviewed, "review_version_verification": review_version_verification,
        "status": status, "reasons": review["reasons"],
        "unchanged_image": unchanged, "selected": selected, "selection_reason": review["selection_reason"],
    }
    if selected:
        require(status == "passed" and review["selection_reason"] is None and unchanged is False
                and native["unchanged"] is False, f"{description} claim selection without an eligible review")
        pair = unclaimed_pairs.pop(review["pair_id"], None)
        require(pair is not None, f"{description} name a missing or repeated pair")
        proof["pair"] = check_pair(pair, review, bundle, round_record["round_id"], read_member)
    else:
        require(review["pair_id"] is None and bool(review["selection_reason"]),
                f"{description} have no valid non-selection record")
    return proof


def check_round(read_member, bundle, summary, record, unclaimed_pairs, authorities):
    sources = record["source"]
    native = json.loads(read_member(sources["t3_manifest"]))
    require(native["schema_version"] == "t3-candidate-handoff-1", "archived source is not a T3 candidate handoff")
    same_fields(native, bundle, ("task_id", "batch_id", "engineering_only", "binding"), "T3 manifest ownership")
    same_fields(native, summary, ("materials_digest", "target_count"), "T3 manifest task configuration")
    require(native["round_id"] == record["round_id"] and native["cumulative_batch_candidate_limit"] == summary["candidate_limit"],
            "T3 manifest disagrees with the reviewed round or candidate limit")
    for role in ("rule_source", "review_rule_source"):
        registered_member(bundle["files"], sources[role])
    require(sources["rule_source"]["sha256"] == native["rule_source"]["sha256"],
            "generation rule artifact differs from the archived T3 manifest")
    if record["review_binding"] == bundle["binding"]:
        require(sources["review_rule_source"] == sources["rule_source"], "unchanged rule version has a different artifact")

    candidates = index_by(native["candidates"], "candidate_id")
    reviews = index_by(record["reviews"], "candidate_id")
    tendencies = index_by(record["tendencies"], "tendency_id")
    native_tendencies = index_by(native["tendencies"], "tendency_id")
    require(candidates.keys() == reviews.keys() and native["candidate_count"] == len(candidates),
            "T4 round reviews differ from the T3 candidate set")
    require(tendencies.keys() == native_tendencies.keys(), "T4 round omits or adds a T3 tendency")
    counts = Counter(row["tendency_id"] for row in candidates.values())
    for key, row in tendencies.items():
        origin = native_tendencies[key]
        same_fields(row, origin, ("candidate_count", "reasons", "zero_result_reasons"), f"T3/T4 tendency {key}")
        require(row["candidate_count"] == counts[key] and row["tendency"]["id"] == key
                and row["tendency"]["version"] == row["tendency_version"], f"tendency {key} has an inconsistent count or version")
        if origin.get("tendency") is not None:
            same_fields(origin["tendency"], row["tendency"], row["tendency"], f"archived complete tendency {key}")

    reviewed = [
        check_candidate(row, reviews[key], tendencies[row["tendency_id"]], bundle, record, unclaimed_pairs,
                        read_member, authorities)
        for key, row in candidates.items()
    ]
    return {"round_id": record["round_id"], "round_number": record["round_number"],
            "review_binding": record["review_binding"], "source": sources, "t3_rule_purpose": native["rule_purpose"],
            "candidate_count": len(reviewed), "selected_count": sum(row["selected"] for row in reviewed),
            "tendencies": [row["tendency"] for row in tendencies.values()], "candidates": reviewed}


def check_totals(summary, native_rounds, rounds):
    statuses, by_tendency, selected, reasons = Counter(), defaultdict(Counter), Counter(), defaultdict(set)
    for native, verified in zip(native_rounds, rounds, strict=True):
        for row in native["tendencies"]:
            reasons[row["tendency_id"]].update(row["reasons"] + row["zero_result_reasons"])
        for row in verified["candidates"]:
            key = row["tendency_id"]
            statuses[row["status"]] += 1
            by_tendency[key][row["status"]] += 1
            selected[key] += row["selected"]
            reasons[key].update(row["reasons"])
            if row["selection_reason"]:
                reasons[key].add(row["selection_reason"])

    expected_tendencies = []
    for key in sorted(reasons):
        generated, kept = by_tendency[key].total(), selected[key]
        codes = sorted(reasons[key]) or (["no_candidates_generated"] if not generated else [])
        expected_tendencies.append({"tendency_id": key, "candidate_count": generated, "selected_count": kept,
                                    "screening_statuses": dict(by_tendency[key]), "reasons": codes,
                                    "zero_result_reasons": [] if kept else codes})
    require(summary["tendencies"] == expected_tendencies, "delivery tendency totals or zero-result reasons do not reconcile")
    generated, kept = statuses.total(), selected.total()
    missing = summary["target_count"] - kept
    remaining = None if summary["batch_id"] is None else summary["candidate_limit"] - generated
    require(missing >= 0 and (remaining is None or remaining >= 0), "delivery exceeds the task target or candidate limit")
    totals = {"generated_candidate_count": generated, "selected_count": kept, "missing_count": missing,
              "remaining_candidate_limit": remaining, "screening_statuses": dict(statuses)}
    same_fields(summary, totals, totals, "delivery summary recomputed from verified rounds")
    return {**totals, "tendencies": expected_tendencies}


def check_delivery(path):
    """Use the official byte-level reader before reconciling the publication's trace."""
    path = Path(path).resolve()
    loaded = read_delivery(path)
    bundle, summary, reviews = (loaded[key] for key in ("manifest", "summary", "reviews"))
    same_fields(reviews, bundle, ("task_id", "batch_id", "engineering_only"), "T4 review ownership")
    require(reviews["schema_version"] == "t4-delivery-reviews-1", "unsupported T4 reviews schema")
    native_rounds = list(index_by(reviews["rounds"], "round_id").values())
    require(native_rounds, "delivery has no review rounds")
    check_revision_bindings(bundle, native_rounds)
    unclaimed = index_by(loaded["pairs"], "pair_id")
    authorities = {}
    with (nullcontext() if path.is_dir() else ZipFile(path)) as archive:
        read_member = partial(read_verified_member, path, archive, bundle["files"])
        rounds = [check_round(read_member, bundle, summary, record, unclaimed, authorities) for record in native_rounds]
    require(not unclaimed, "T4 index has pairs without a selected review")
    ids = [row["candidate_id"] for record in rounds for row in record["candidates"]]
    require(len(ids) == len(set(ids)), "T4 delivery repeats a candidate across rounds")
    round_keys = ("round_id", "round_number", "review_binding", "candidate_count", "selected_count")
    require(summary["rounds"] == [{key: row[key] for key in round_keys} for row in rounds]
            and [record["round_number"] for record in rounds] == list(range(1, len(rounds) + 1)),
            "T4 summary rounds do not match the reviewed publication")
    latest = rounds[-1]
    same_fields(summary, latest, ("round_id", "round_number", "review_binding"), "T4 latest reviewed round")
    require((summary["round_candidate_count"], summary["round_selected_count"])
            == (latest["candidate_count"], latest["selected_count"]), "T4 latest round counts do not reconcile")
    totals = check_totals(summary, native_rounds, rounds)
    rules = distribution_rules(native_rounds[-1]["tendencies"])
    distribution = distribution_report(loaded["pairs"], summary["target_count"], rules)
    require(summary.get("distribution", []) == distribution, "T4 distribution does not match the selected pairs and rules")
    unverified_versions = [row["candidate_id"] for record in rounds for row in record["candidates"]
                           if row["review_version_verification"] == "historical_rule_source_unavailable"]
    return {**{key: bundle[key] for key in ("publication_id", "task_id", "batch_id", "binding", "review_binding",
                                          "engineering_only", "caption_format")}, **totals, "rounds": rounds,
            "target_count": summary["target_count"], "distribution": distribution, "stop_reason": summary["stop_reason"],
            "historical_review_version_unverified": unverified_versions,
            "shortfall_reasons": summary["shortfall_reasons"]}


def upstream(project, module, *args):
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    result = subprocess.run([sys.executable, "-B", "-m", module, *map(str, args)], cwd=project, env=env,
                            capture_output=True, text=True, encoding="utf-8", check=False)
    require(result.returncode == 0, f"{module} {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def initial_manifest(batch):
    batch = batch.resolve()
    status_path = batch / "status.json"
    status = json.loads(status_path.read_bytes())
    first = index_by(status["rounds"], "round_id").get("initial")
    require(first is not None and first["round_number"] == 1, "T3 batch lacks its original initial round")
    manifest = (batch / first["details"]["manifest"]).resolve()
    require(manifest.is_relative_to(batch), "initial T3 round points outside the batch")
    data = manifest.read_bytes()
    checksum = sha256(data).hexdigest()
    require(checksum == first["details"]["manifest_sha256"], "T3 initial manifest differs from the recorded status digest")
    return status_path, manifest, checksum, json.loads(data)


def check_colon_input(manifest, inputs):
    if __package__:
        from . import check_colon_trace as trace
    else:
        import check_colon_trace as trace

    rules = trace.load_example_rules(inputs / "rules.json")
    materials, digest = trace.load_materials(inputs / "materials.json")
    material, = materials
    lesion, = material.lesions
    tendency, = rules.tendencies
    trace.trace_source(material, lesion, tendency)
    source, _ = trace.audit_round(manifest, rules, materials, digest, expected_source=(material.id, lesion.id))
    require(source["purpose"] == "batch_round" and source["round_id"] == "initial",
            "the supplied public CT handoff is not an engineering batch's initial round")


def demo_bundles(work, colon_batch=None):
    """Rebuild the public annotated slice and the upstream synthetic counting control."""
    tasks = (
        ("annotated_colon_219", T3 / "evidence/msd-colon-219/input", "t5-colon-engineering", "mscea", 3, 3,
         ("--reference-id", "colon_219-axial-42", "--lesion-id", "colon_219-lesion-1", "--tendency-id", "example-size")),
        ("synthetic_counting_control", T3 / "evidence/engineering-2026-11-24/inputs", "two-round-engineering", "hybrid", 4, 2, ()),
    )
    for label, inputs, batch, method, count, top_k, options in tasks:
        target = work / label
        generated = target / "t3"
        supplied = label == "annotated_colon_219" and colon_batch is not None
        if supplied:
            generated = colon_batch
        else:
            upstream(T3, "region_augmentation", "batch", "--materials", inputs / "materials.json", "--example-rules",
                     inputs / "rules.json", "--batch-id", batch, "--round-id", "initial", "--out", generated,
                     "--method", method, "--seed", 11, "--budget", 60, "--population", 10, "--count", count,
                     "--top-k", top_k, *options)
        status_path, manifest, checksum, source = initial_manifest(generated)
        if supplied:
            check_colon_input(manifest, inputs)
        published = upstream(T4, "dataset_curation", "curate", "--manifest", manifest, "--t3-status", status_path,
                             "--out", target / "t4")
        t3_input = {"origin": "supplied_batch" if supplied else "replayed_batch", "batch_id": source["batch_id"],
                    "manifest_sha256": checksum, "candidate_ids": [row["candidate_id"] for row in source["candidates"]]}
        yield label, Path(published), t3_input


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bundle", type=Path, action="append", help="T4 deliverable directory or ZIP. Repeat for multiple packages.")
    mode.add_argument("--demo", action="store_true", help="Run official T3 batch and T4 curate for two engineering inputs")
    parser.add_argument("--colon-batch", type=Path, help="Reuse an existing colon_219 engineering batch in demo mode")
    args = parser.parse_args(argv)
    if args.colon_batch and not args.demo:
        parser.error("--colon-batch requires --demo")
    try:
        if args.demo:
            evidence = []
            with TemporaryDirectory(prefix="corpusforge-t5-delivery-") as directory:
                for label, archive, t3_input in demo_bundles(Path(directory), args.colon_batch):
                    proof = check_delivery(archive)
                    require(check_delivery(archive.parent / "deliverable") == proof,
                            f"directory and ZIP readback differ for {label}")
                    initial = proof["rounds"][0]
                    require(proof["batch_id"] == t3_input["batch_id"]
                            and initial["source"]["t3_manifest"]["sha256"] == t3_input["manifest_sha256"]
                            and [row["candidate_id"] for row in initial["candidates"]] == t3_input["candidate_ids"],
                            f"T4 publication differs from the original T3 candidate manifest for {label}")
                    evidence.append({"example": label, "delivery_forms": ["directory", "zip"],
                                     "t3_input": t3_input, **proof})
        else:
            evidence = [{"bundle": str(path), **check_delivery(path)} for path in args.bundle]
        contexts = {(row["task_id"], row["binding"]["config_digest"]) for row in evidence}
        report = {"schema_version": "t5-delivery-check-1", "purpose": "engineering_replay" if args.demo else "bundle_audit",
                  "official_reader": "dataset_curation.delivery_export.read_delivery",
                  "distinct_task_configurations": len(contexts), "bundles": evidence}
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile) as error:
        parser.exit(2, f"T5 delivery check: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

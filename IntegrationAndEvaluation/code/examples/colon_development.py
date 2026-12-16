"""Verify the publication page, prepare the public CT, and trace selected pairs in the delivery ZIP."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[3]
T1 = ROOT / "FeatureExtractorAgent/code"
T3 = ROOT / "RegionAugmentationEngine/code"
T4 = ROOT / "DatasetCurationPipeline/code"
SOURCE = T3 / "evidence/msd-colon-219/input"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def load_json(path):
    return json.loads(path.read_bytes())


def crosscheck_page(path):
    from pypdf import PdfReader

    excerpt = load_json(path)
    registry = load_json(T1 / "evaluation/manifests/source-register.json")
    source = next(row for row in registry["sources"] if row["source_id"] == excerpt["document_id"])
    require(source["source_id"] == "MED03" and source["doi"] == excerpt["citation"]["doi"]
            and source["permission"]["license"] == excerpt["citation"]["license"], "MED03 citation or license differs")
    pdf = T1 / source["access"]["local_path"]
    checksum = digest(pdf.read_bytes())
    require(checksum == excerpt["file_sha256"] == source["access"]["sha256"], "MED03 PDF fingerprint differs")
    reader = PdfReader(pdf)
    page = reader.pages[excerpt["physical_page"] - 1].extract_text()
    straight_quotes = str.maketrans({"“": '"', "”": '"'})
    comparable_page = " ".join(page.translate(straight_quotes).split())
    expected = " ".join(excerpt["original_text"].split())
    require(len(reader.pages) == excerpt["physical_page_count"] == 9 and excerpt["physical_page"] == 3
            and comparable_page.startswith("23La radiologia medica") and expected in comparable_page,
            "MED03 excerpt or page number differs in independent PDF extraction")
    return {"pdf_path": str(pdf.relative_to(ROOT)), "file_sha256": checksum, "doi": source["doi"],
            "physical_page": 3, "printed_page": 23, "physical_pages": len(reader.pages),
            "independent_parser": "pypdf", "comparison_only_normalization": ["whitespace", "quotation marks"],
            "excerpt_in_independent_page_text": True}


def prepare_material(directory, region):
    import numpy as np
    from scipy.ndimage import binary_erosion

    sys.path.insert(0, str(T3))
    from region_augmentation.geometry import LocalWarp

    provenance = load_json(SOURCE / "source.json")
    raw = (SOURCE / "slice.npz").read_bytes()
    source_hash = digest(raw)
    require(source_hash == provenance["slice"]["sha256"], "public NPZ fingerprint differs from the recorded source")
    with np.load(BytesIO(raw), allow_pickle=False) as file:
        original = {name: file[name] for name in file.files}
    require(set(original) == {"image", "lesion_labels", "spacing_mm"}, "unexpected fields in the original public NPZ")
    target = original["lesion_labels"] == provenance["slice"]["target_label"]
    proof = {"region": region, "original_slice_sha256": source_hash, "ct_case": provenance["case_id"],
             "axial_index_zero_based": provenance["slice"]["axial_index_zero_based"],
             "label": provenance["slice"]["target_label"], "target_pixels": int(target.sum())}
    dest = directory / "slice.npz"
    if region == "open":
        dest.write_bytes(raw)
        proof["added_arrays"] = []
        proof["allowed_region"] = "default_local_region"
    else:
        allowed = target.copy()
        proof["added_arrays"] = ["allowed_mask"]
        proof["allowed_region"] = "binary source lesion mask"
        if region == "interpolation_window":
            controls = LocalWarp(original["image"], target, original["spacing_mm"], n_controls=3,
                                 max_displacement_px=3, margin_px=2).points
            row, column = 247, 86
            require([row, column] in controls.tolist() and target[row, column], "fixed point must be on the CT source contour")
            allowed[row - 1:row + 2, column - 1:column + 2] = True
            require(not np.any(binary_erosion(allowed, structure=np.ones((3, 3))) & ~target),
                    "the interpolated footprint is no longer contained by the original target")
            proof.update(allowed_region="binary source lesion mask plus a 3×3 interpolation window",
                         fixed_control_rc=[row, column], source_control_points_rc=controls.tolist(),
                         window_selection="Fixed after exploration for this source slice. The window adds one source contour control in the three-control configuration while the 3×3 eroded allowed region stays within the target label.")
        np.savez_compressed(dest, **original, allowed_mask=allowed)
        proof["allowed_pixels"] = int(allowed.sum())
        proof["allowed_pixels_outside_source_target"] = int(np.count_nonzero(allowed & ~target))
        proof["allowed_mask_sha256"] = digest(allowed.tobytes())
        provenance["modifications"] += " T5 工程配置另新增允许编辑区掩码。CT、标注与像素间距数组原样保留。"
    proof["bound_slice_sha256"] = digest(dest.read_bytes())
    with np.load(dest, allow_pickle=False) as file:
        for name, given in original.items():
            require(file[name].dtype == given.dtype and file[name].shape == given.shape
                    and file[name].tobytes() == given.tobytes(), f"derivation changed {name}")
        if region != "open":
            require(np.array_equal(file["allowed_mask"], allowed), "derived allowed mask differs")
    proof["unchanged_array_sha256"] = {name: digest(value.tobytes()) for name, value in original.items()}
    provenance["engineering_allowed_region"] = proof
    provenance["slice"]["sha256"] = proof["bound_slice_sha256"]
    (directory / "source.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n")
    return proof


def verify_delivery(path, dispatch_path, excerpt_path, provenance_path):
    import numpy as np

    sys.path.insert(0, str(T4))
    from dataset_curation.delivery_export import read_delivery

    excerpt_bytes = excerpt_path.read_bytes()
    excerpt = json.loads(excerpt_bytes)
    excerpt_hash = digest(excerpt_bytes)
    dispatch_bytes = dispatch_path.read_bytes()
    dispatch = json.loads(dispatch_bytes)
    source = load_json(provenance_path)["engineering_allowed_region"]
    delivery = read_delivery(path)
    require(delivery["manifest"]["binding"] == {**dispatch["binding"], "bundle_digest": dispatch["bundle_digest"]}
            and delivery["manifest"]["task_id"] == dispatch["snapshot"]["task_id"], "T4 published for another T2 binding")
    all_reviews = {row["candidate_id"]: (round_, row) for round_ in delivery["reviews"]["rounds"] for row in round_["reviews"]}
    pairs = []
    with ZipFile(path) as archive:
        for round_ in delivery["reviews"]["rounds"]:
            require(archive.read(round_["source"]["rule_source"]["path"]) == dispatch_bytes,
                    "T4 ZIP generation source differs from the dispatched bytes")
        for pair in delivery["pairs"]:
            round_, review = all_reviews[pair["candidate_id"]]
            entry = round_["source"]["rule_source"]["path"]
            original = next(item for item in dispatch["snapshot"]["tendencies"] if item["id"] == pair["tendency_id"])
            t1_id = original["sourceRef"]["report_field_evidence_id"]
            background = next(item for item in dispatch["snapshot"]["background"] if item["id"] == t1_id)
            import_ = next(item for item in dispatch["snapshot"]["imports"] if item["excerptId"] == t1_id)
            reference = background["sourceRef"]
            require(original["sourceType"] == "user" and not original["approval"]["medicalQualityApproved"]
                    and original["sourceRef"]["report_field_excerpt_sha256"] == import_["source_digest"] == excerpt_hash,
                    "T2 quantitative and literature source identities differ")
            require(background["sourceType"] == "literature" and not background["approval"]["medicalQualityApproved"]
                    and background["originalFragments"] == excerpt["fragments"]
                    and background["originalText"] == excerpt["original_text"]
                    and reference["excerptSha256"] == excerpt_hash and reference["physicalPage"] == excerpt["physical_page"]
                    and reference["fileSha256"] == excerpt["file_sha256"] and reference["sourceIrSha256"] == excerpt["source_ir_sha256"],
                    "T2 background no longer matches the exact T1 excerpt")
            rule = next(item for item in dispatch["artifacts"]["rules"] if item["kind"] == "measurement_range")
            require(rule["tendencyId"] == original["id"] and rule["sourceRef"] == original["sourceRef"],
                    "the numeric rule is linked to a different source")
            old, new = (archive.read(pair["assets"][role]["path"]) for role in ("original_slice", "candidate_slice"))
            require(digest(old) == source["bound_slice_sha256"] and digest(old) != digest(new), "selected assets do not bind to a changed candidate")
            with np.load(BytesIO(old), allow_pickle=False) as src, np.load(BytesIO(new), allow_pickle=False) as result:
                require(all(digest(src[name].tobytes()) == checksum for name, checksum in source["unchanged_array_sha256"].items()),
                        "T4 archived source no longer matches the original CT pixels, labels or spacing")
                delta = src["image"] != result["image"]
                union = (src["lesion_labels"] == source["label"]) | (result["lesion_labels"] == source["label"])
                changed = int(np.count_nonzero(delta))
                outside = int(np.count_nonzero(delta & ~union))
            require(changed == review["facts"]["changed_image_pixels"] and changed > 0 and outside == 0,
                    "independent readback found outside-target changes or no actual modified image pixels")
            diameter = review["facts"]["candidate_diameter_mm"]
            require(review["status"] == "passed" and review["selected"] is True
                    and rule["interval"]["lower"] <= diameter <= rule["interval"]["upper"], "ZIP pair lacks a passed T4 review")
            pairs.append({"pair_id": pair["pair_id"], "candidate_id": pair["candidate_id"], "round_id": round_["round_id"],
                          "t2_dispatch_zip_member": entry, "t2_dispatch_sha256": digest(dispatch_bytes),
                          "t1_excerpt_id": t1_id, "t1_excerpt_sha256": excerpt_hash, "t1_pdf_sha256": reference["fileSha256"],
                          "t1_physical_page": reference["physicalPage"], "user_measurement_source_id": original["id"],
                          "t2_rule_id": rule["id"], "interval": rule["interval"],
                          "source_slice_sha256": digest(old), "candidate_slice_sha256": digest(new),
                          "changed_image_pixels": changed, "changed_pixels_outside_source_or_candidate_target": outside,
                          "t4_axis_diameter_mm": diameter})
    return {"delivery_zip_sha256": digest(path.read_bytes()), "summary": delivery["summary"], "pairs": pairs,
            "candidate_review": [{key: row[key] for key in ("candidate_id", "status", "reasons", "facts")}
                                 for _, row in all_reviews.values()]}


def main():
    parser = ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("page").add_argument("excerpt", type=Path)
    prepare = subcommands.add_parser("material")
    prepare.add_argument("directory", type=Path)
    prepare.add_argument("region", choices=("open", "lesion_only", "interpolation_window"))
    verify = subcommands.add_parser("delivery")
    for name in ("archive", "dispatch", "excerpt", "provenance"):
        verify.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.command == "page":
        proof = crosscheck_page(args.excerpt)
    elif args.command == "material":
        proof = prepare_material(args.directory, args.region)
    else:
        proof = verify_delivery(args.archive, args.dispatch, args.excerpt, args.provenance)
    print(json.dumps(proof, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

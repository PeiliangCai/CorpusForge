"""Read the T4 sample index and images from an already checked T5 ZIP."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile


SHA256 = re.compile(r"[0-9a-f]{64}")
ROLES = ("original", "candidate")


def read_member(archive, inventory, name):
    expected = inventory[name]
    data = archive.read(name)
    if expected != {"size": len(data), "sha256": sha256(data).hexdigest()}:
        raise ValueError(f"Delivery member differs from its inventory: {name}")
    return data


def overlay(assets, inventory, role):
    asset = assets.get(f"{role}_overlay")
    if not asset or "path" not in asset:
        return None
    digest = asset["sha256"]
    path = f"assets/{digest}.png"
    if not SHA256.fullmatch(digest) or asset["path"] != path or inventory.get(path) != {
        "size": asset["size"], "sha256": digest,
    }:
        raise ValueError("The overlay is missing from the verified delivery inventory")
    return path


def sample_index(archive, manifest):
    inventory = manifest["files"]
    pairs = json.loads(read_member(archive, inventory, "pairs.json"))
    reviews = json.loads(read_member(archive, inventory, "reviews.json"))
    binding = manifest["binding"]
    if any(reviews[key] != manifest[key] for key in ("task_id", "batch_id", "engineering_only")):
        raise ValueError("Screening evidence has a different task or batch")
    selected = {row["candidate_id"]: row for row in pairs}
    samples = {}
    for round_row in reviews["rounds"]:
        for row in round_row["reviews"]:
            key = row["candidate_id"]
            pair = selected.get(key)
            if key in samples or not SHA256.fullmatch(key) or row["generation_binding"] != binding:
                raise ValueError("A screening entry has an invalid candidate identity")
            if bool(pair) != row["selected"] or (pair and pair["round_id"] != round_row["round_id"]):
                raise ValueError("A selected sample differs from its screening entry")
            source = row["tendency"]["source"]
            caption = pair["caption"] if pair else {}
            samples[key] = {
                "id": key,
                "roundId": round_row["round_id"],
                "status": row["status"],
                "selected": row["selected"],
                "caption": caption.get("text"),
                "captionBasis": {key: value for key, value in caption.items() if key != "text"} or None,
                "source": {"type": source["sourceType"], "reference": source["sourceRef"], "text": source["originalText"]},
                "facts": row["facts"],
                "reasons": row["reasons"],
                "images": {role: overlay(row["assets"], inventory, role) for role in ROLES},
            }
    if not selected.keys() <= samples.keys():
        raise ValueError("A selected sample has no screening record")
    return samples


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--sample-id")
    parser.add_argument("--role", choices=ROLES)
    options = parser.parse_args()
    with options.archive.open("rb") as handle:
        if file_digest(handle, "sha256").hexdigest() != options.sha256:
            raise ValueError("The ZIP differs from the verified T5 archive")
        handle.seek(0)
        with ZipFile(handle) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if manifest["schema_version"] != "t4-image-text-delivery-1" or manifest["engineering_only"] is not False:
                raise ValueError("Expected a formal T4 delivery archive")
            samples = sample_index(archive, manifest)
            if options.sample_id:
                name = samples[options.sample_id]["images"][options.role]
                image = read_member(archive, manifest["files"], name)
                if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("The registered overlay is not PNG")
                sys.stdout.buffer.write(image)
            else:
                for sample in samples.values():
                    sample["images"] = [role for role, name in sample["images"].items() if name]
                json.dump(list(samples.values()), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()

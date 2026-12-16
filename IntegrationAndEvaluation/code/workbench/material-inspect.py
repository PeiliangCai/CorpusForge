"""Read an operator-registered manifest with the same loader as T3."""

import json
from pathlib import Path
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "RegionAugmentationEngine/code"))
from region_augmentation.materials import load_materials


def main():
    materials, _ = load_materials(Path(sys.argv[1]))
    print(json.dumps([{
        "id": item.id,
        "sha256": item.data.sha256,
        "spacing": item.data.spacing_mm,
        "provenance": item.provenance,
    } for item in materials], ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

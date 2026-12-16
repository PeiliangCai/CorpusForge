"""Predict instances in one radiologically oriented axial CT slice stored as a CT-only NPZ."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from region_augmentation.colon_locator import ColonLocator
from region_augmentation.io import atomic_output


def predict_slice(input_path, weights_path, output_path):
    with np.load(input_path, allow_pickle=False) as source:
        if set(source.files) != {"image", "spacing_mm"}:
            raise ValueError("input must contain only the CT image and its spacing_mm")
        locator = ColonLocator.from_file(weights_path)
        labels = locator.predict(source["image"], source["spacing_mm"])
    with atomic_output(output_path) as output:
        np.savez_compressed(output, lesion_labels=labels)
    return labels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    predict_slice(args.input, args.weights, args.output)


if __name__ == "__main__":
    main()

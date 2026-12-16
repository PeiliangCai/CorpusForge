"""Fit the prespecified CPU baseline from the verified MSD development members."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform

import nibabel as nib
import numpy as np
import scipy
import torch
from torch import nn
from torch.nn import functional as F

from examples.prepare_msd_colon import _canonical_pair, _display_plane, _label_planes, _write_json
from examples.prepare_msd_colon_cohort import _digest
from examples.prepare_msd_colon_localization import (
    DEVELOPMENT_INDEX,
    DEVELOPMENT_ROLES,
    EVIDENCE,
    STUDY_CASES,
    development_pairs,
)
from region_augmentation import colon_locator


TRAINING_PROTOCOL = EVIDENCE / "training-protocol.json"


class TrainableLocator(nn.Module):
    def __init__(self):
        super().__init__()
        self.convolutions = nn.ModuleDict({
            name: nn.Conv2d(inputs, outputs, size, padding=size // 2, bias=name == "logit")
            for name, (outputs, inputs, size, _) in colon_locator.LAYERS.items()
        })
        self.normalizations = nn.ModuleDict({
            name: nn.BatchNorm2d(outputs)
            for name, (outputs, _, _, _) in colon_locator.LAYERS.items() if name != "logit"
        })

    def block(self, name, image):
        if name == "logit":
            return self.convolutions[name](image)
        for suffix in ("in", "out"):
            layer = f"{name}_{suffix}"
            image = F.relu(self.normalizations[layer](self.convolutions[layer](image)))
        return image

    def forward(self, image):
        return colon_locator.forward(
            image, self.block,
            lambda x: F.avg_pool2d(x, 2),
            lambda x: F.interpolate(x, scale_factor=2, mode="nearest"),
            lambda x, y: torch.cat((x, y), dim=1),
        )

    @torch.no_grad()
    def export_weights(self):
        arrays = {}
        for name, layer in self.convolutions.items():
            weights = layer.weight
            bias = layer.bias
            if name != "logit":
                norm = self.normalizations[name]
                scale = norm.weight * torch.rsqrt(norm.running_var + norm.eps)
                weights = weights * scale[:, None, None, None]
                bias = norm.bias - scale * norm.running_mean
            arrays[f"{name}.weights"] = np.ascontiguousarray(weights.detach().numpy())
            arrays[f"{name}.bias"] = bias.detach().numpy().copy()
        return arrays


def _development_case(image_path, label_path):
    _, _, image, labels = _canonical_pair(image_path, label_path)
    source_labels, _ = _label_planes(labels)
    volume = np.asanyarray(image.dataobj)
    x_spacing, y_spacing, _ = nib.affines.voxel_sizes(image.affine)
    spacing = (y_spacing, x_spacing)
    size = colon_locator.GRID_SIZE
    images = np.empty((image.shape[2], len(colon_locator.CT_WINDOWS_HU), size, size), dtype=np.float32)
    masks = np.zeros((image.shape[2], 1, size, size), dtype=np.bool_)
    for index in range(image.shape[2]):
        channels, grid = colon_locator.prepare_image(_display_plane(volume[:, :, index]), spacing)
        images[index] = channels
        masks[index, 0][grid.window] = grid.resample(_display_plane(source_labels[:, :, index]), order=0) != 0
    return images, masks


def _training_batch(cases, batch_per_class, rng):
    images, masks = [], []
    for is_positive in (True, False):
        for case_index in rng.integers(len(cases), size=batch_per_class):
            case_images, case_masks, foreground = cases[case_index]
            index = rng.choice(np.flatnonzero(foreground == is_positive))
            images.append(case_images[index])
            masks.append(case_masks[index])
    return torch.from_numpy(np.stack(images)), torch.from_numpy(np.stack(masks)).float()


def _augment(images, masks, config, rng):
    count = len(images)
    rotation = rng.uniform(-config["rotation_radians"], config["rotation_radians"], count)
    scale = rng.uniform(*config["scale_range"], size=count)
    flip = np.where(rng.random(count) < config["left_right_flip_probability"], -1.0, 1.0)
    shifts = rng.uniform(-config["max_normalized_translation"], config["max_normalized_translation"], (2, count))
    cosine = np.cos(rotation) * scale
    sine = np.sin(rotation) * scale
    matrices = np.stack(((cosine * flip, -sine, shifts[0]), (sine * flip, cosine, shifts[1])), axis=1)
    grid = F.affine_grid(torch.from_numpy(matrices.transpose(2, 1, 0).astype(np.float32)), images.shape,
                         align_corners=False)
    images = F.grid_sample(images, grid, mode="bilinear", align_corners=False)
    masks = F.grid_sample(masks, grid, mode="nearest", align_corners=False)
    intensity = rng.uniform(-config["intensity_additive"], config["intensity_additive"], (count, 2, 1, 1))
    images = torch.clamp(images + torch.from_numpy(intensity.astype(np.float32)), 0.0, 1.0)
    return images.to(memory_format=torch.channels_last), masks


@torch.no_grad()
def _validation_scores(model, tuning, thresholds, batch_size):
    model.eval()
    scores = {threshold: {} for threshold in thresholds}
    for case_id, (images, labels) in tuning.items():
        probabilities = np.concatenate([
            model(torch.from_numpy(batch).to(memory_format=torch.channels_last)).sigmoid().numpy()
            for batch in np.array_split(images, (len(images) + batch_size - 1) // batch_size)
        ])
        for threshold in thresholds:
            predicted = probabilities >= threshold
            numerator = 2 * np.count_nonzero(predicted & labels)
            denominator = np.count_nonzero(predicted) + np.count_nonzero(labels)
            scores[threshold][case_id] = float(numerator / denominator)
    return scores


def fit(cache_dir, output_dir):
    config = json.loads(TRAINING_PROTOCOL.read_bytes())
    seed = config["seed"]
    torch.set_num_threads(config["cpu_threads"])
    torch.set_num_interop_threads(1)
    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True)
    rng = np.random.default_rng(seed)
    pairs = development_pairs(cache_dir, DEVELOPMENT_INDEX, fetch=False)
    if set(pairs) != set(DEVELOPMENT_ROLES) or set(pairs) & set(STUDY_CASES):
        raise ValueError("development set does not match the fixed patient split")
    train_cases, tune_cases, inventory = [], {}, []
    for case_id, paths in pairs.items():
        images, masks = _development_case(*paths)
        foreground = masks.any(axis=(1, 2, 3))
        if not foreground.any() or foreground.all():
            raise ValueError(f"expected both annotated and unannotated model-grid slices in {case_id}")
        role = DEVELOPMENT_ROLES[case_id]
        inventory.append({"id": case_id, "role": role, "axial_slices": len(images),
                          "positive_model_grid_slices": int(foreground.sum())})
        if role == "fit":
            train_cases.append((images, masks, foreground))
        else:
            tune_cases[case_id] = (images, masks)
    print(f"Prepared {len(train_cases)} training and {len(tune_cases)} tuning patients.", flush=True)

    model = TrainableLocator().to(memory_format=torch.channels_last)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config["learning_rate"], weight_decay=config["weight_decay"])
    bce = nn.BCEWithLogitsLoss(pos_weight=torch.tensor(config["positive_weight"]))
    best_score, best_checkpoint, history = -1.0, None, []
    batch_per_class = config["batch_per_class"]
    parity_image = next(iter(tune_cases.values()))[0][0]
    for step in range(1, max(config["checkpoint_steps"]) + 1):
        model.train()
        images, masks = _training_batch(train_cases, batch_per_class, rng)
        images, masks = _augment(images, masks, config["augmentation"], rng)
        logits = model(images)
        probabilities = logits.sigmoid()[:batch_per_class]
        positive_masks = masks[:batch_per_class]
        numerator = 2 * (probabilities * positive_masks).sum() + 1
        denominator = probabilities.sum() + positive_masks.sum() + 1
        loss = bce(logits, masks) + (1 - numerator / denominator)
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        optimizer.step()
        if step % 100 == 0:
            print(f"Step {step}: training batch loss {loss.item():.6f}", flush=True)
        if step not in config["checkpoint_steps"]:
            continue
        scores = _validation_scores(model, tune_cases, config["thresholds_in_tie_order"], 2 * batch_per_class)
        for threshold, case_scores in scores.items():
            score = sum(case_scores.values()) / len(case_scores)
            history.append({"step": step, "threshold": threshold, "macro_dice": score, "case_dice": case_scores})
            if score > best_score:
                best_score = score
                with torch.no_grad():
                    logits = model(torch.from_numpy(parity_image[None]))[0, 0].numpy().copy()
                best_checkpoint = (step, threshold, model.export_weights(), logits)
        print(f"Step {step}: tuning macro Dice so far {best_score:.6f}", flush=True)

    step, threshold, arrays, expected = best_checkpoint
    output_dir.mkdir(parents=True, exist_ok=True)
    weight_path = output_dir / "colon-locator-weights.npz"
    np.savez_compressed(weight_path, format=colon_locator.WEIGHT_FORMAT, threshold=np.float64(threshold), **arrays)
    locator = colon_locator.ColonLocator.from_file(weight_path)
    actual = locator.logits(parity_image)
    np.testing.assert_allclose(actual, expected, atol=2e-4, rtol=2e-5)
    training_path = output_dir / "training.json"
    _write_json(training_path, {
        "schema_version": "t3-msd-colon-locator-training-1",
        "software": {"python": platform.python_version(), "torch": torch.__version__, "numpy": np.__version__,
                     "scipy": scipy.__version__, "nibabel": nib.__version__},
        "protocol_sha256": _digest(TRAINING_PROTOCOL),
        "development_members_sha256": _digest(DEVELOPMENT_INDEX),
        "trainer_sha256": _digest(Path(__file__)),
        "excluded_study_case_ids": list(STUDY_CASES),
        "development_patients": inventory,
        "selection_history": history,
        "selected_step": step,
        "selected_probability_threshold": threshold,
        "numpy_torch_max_absolute_logit_difference": float(np.max(np.abs(actual - expected))),
    })
    _write_json(output_dir / "model.json", {
        "schema_version": "t3-localization-model-1",
        "id": "msd-colon-tiny-unet-2d",
        "version": "1.0.0",
        "adapter": "msd_colon_2d_v1",
        "adapter_sha256": _digest(Path(colon_locator.__file__)),
        "artifact": {"path": weight_path.name, "sha256": _digest(weight_path)},
        "scope": {"dataset": "msd-task10-colon", "cancer_type": "colon", "modality": "CT", "scope": "single_axial_slice"},
        "training_source_ids": list(pairs),
        "provenance": {
            "dataset": "Medical Segmentation Decathlon Task10_Colon public development release",
            "provider": "Memorial Sloan Kettering Cancer Center",
            "citation": "https://doi.org/10.1038/s41467-022-30695-9",
            "weights_origin": "Supervised training from initialization on the declared development split in this repository.",
            "training_report": "training.json",
            "training_report_sha256": _digest(training_path),
            "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        },
    })
    return weight_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(f"Frozen weights: {fit(args.cache_dir, args.output_dir)}")


if __name__ == "__main__":
    main()

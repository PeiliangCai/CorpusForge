"""Reproduce both classification objectives on the official CIFAR-10 test batch."""

import argparse
from collections import Counter
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path
import platform
import runpy
import tarfile

import cv2
import numpy as np
import scipy
import torch

from region_augmentation import geometry, paper
from region_augmentation import search as search_module


CIFAR_SITE = "https://www.cs.toronto.edu/~kriz/cifar.html"
MODEL_REPOSITORY = "https://github.com/chenyaofo/pytorch-cifar-models"
MODEL_COMMIT = "786c16252c0fc58ee9adac063f8337cc4a7a497a"
INPUTS = {
    "cifar_archive": {
        "url": "https://cave.cs.toronto.edu/kriz/cifar-10-binary.tar.gz",
        "sha256": "c4a38c50a1bc5f3a1c5537f2155ab9d68f9f25eb1ed8d9ddda3db29a59bca1dd",
        "official_md5": "c32a1d4ab5d03f1284b67883e8d87530",
    },
    "model_code": {
        "url": f"https://raw.githubusercontent.com/chenyaofo/pytorch-cifar-models/{MODEL_COMMIT}/pytorch_cifar_models/resnet.py",
        "commit": MODEL_COMMIT,
        "sha256": "885b8fd2ccfb8ee27c02d3a382e2951622fdcbc2af2bbca375aaf71d40f5f246",
    },
    "model_weights": {
        "url": f"{MODEL_REPOSITORY}/releases/download/resnet/cifar10_resnet20-4118986f.pt",
        "sha256": "4118986f0df73003d572b0e397f0ac7b3f60af1f31aff3d2da164536e36f6ec8",
    },
}
NORMALIZATION_REFERENCE = (
    "https://github.com/chenyaofo/image-classification-codebase/blob/"
    "610e6523ab462351700aaf629e6c739a9a30e903/conf/cifar10.conf"
)
TRAINING_LOG = "https://cdn.jsdelivr.net/gh/chenyaofo/pytorch-cifar-models@logs/logs/cifar10/resnet20/default.log"
RGB_MEAN = (0.4914, 0.4822, 0.4465)
RGB_STD = (0.2023, 0.1994, 0.2010)
TEST_BATCH = "cifar-10-batches-bin/test_batch.bin"
CLASS_NAMES = "cifar-10-batches-bin/batches.meta.txt"
GROUP_SIZE = 5
SEED = 20261124
ACCURACY_BATCH_SIZE = 256
NEAR_IDENTITY_MAE = 1.0
MSCEA = {"budget": 300, "population_size": 30, "alpha": 0.07, "canny_thresholds": (50, 150)}
MHOA = {
    "budget": 20,
    "population_size": 100,
    "radius": 2,
    "max_control_points": 16,
    "variance_increment": 0.1,
    "canny_thresholds": (75, 225),
    "seed": SEED,
}


def digest_file(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def digest_array(array, dtype=None):
    return sha256(np.ascontiguousarray(array, dtype=dtype).tobytes()).hexdigest()


def load_cifar(archive):
    with tarfile.open(archive, "r:gz") as release:
        with release.extractfile(TEST_BATCH) as stream:
            test_bytes = stream.read()
        with release.extractfile(CLASS_NAMES) as stream:
            classes = stream.read().decode("ascii").splitlines()
    records = np.frombuffer(test_bytes, dtype=np.uint8).reshape(10_000, 3 * 32 * 32 + 1)
    labels = records[:, 0].copy()
    images = records[:, 1:].copy().reshape(-1, 3, 32, 32).transpose(0, 2, 3, 1)
    return classes, labels, images, sha256(test_bytes).hexdigest()


class Classifier:
    def __init__(self, model_code, model_weights):
        constructor = runpy.run_path(str(model_code))["cifar10_resnet20"]
        self.model = constructor(pretrained=False)
        self.model.load_state_dict(torch.load(model_weights, map_location="cpu", weights_only=True))
        self.model.eval()
        self.mean = torch.tensor(RGB_MEAN, dtype=torch.float32).view(1, 3, 1, 1)
        self.std = torch.tensor(RGB_STD, dtype=torch.float32).view(1, 3, 1, 1)

    @torch.inference_mode()
    def logits(self, images):
        channels_first = np.ascontiguousarray(images.transpose(0, 3, 1, 2))
        inputs = torch.from_numpy(channels_first).float().div_(255)
        return self.model(inputs.sub_(self.mean).div_(self.std))

    def embedding_and_probabilities(self, image):
        embeddings = []

        def collect(_layer, inputs):
            embeddings.append(inputs[0])

        hook = self.model.fc.register_forward_pre_hook(collect)
        try:
            logits = self.logits(image[None])[0]
        finally:
            hook.remove()
        probabilities = torch.softmax(logits, dim=0, dtype=torch.float64).numpy()
        return embeddings[0][0].numpy().astype(np.float64), probabilities


def check_classifier(classifier, images, labels):
    top1 = top5 = 0
    for start in range(0, len(images), ACCURACY_BATCH_SIZE):
        batch = slice(start, start + ACCURACY_BATCH_SIZE)
        predicted = classifier.logits(images[batch]).topk(5, dim=1).indices.numpy()
        matches = predicted == labels[batch, None]
        top1 += int(matches[:, 0].sum())
        top5 += int(matches.any(axis=1).sum())
    return {
        "images": len(images),
        "top1_correct": top1,
        "top1_accuracy": top1 / len(images),
        "top5_correct": top5,
        "top5_accuracy": top5 / len(images),
        "batch_size": ACCURACY_BATCH_SIZE,
    }


def summarize_change(source, image, origin, positions):
    if image.shape != source.shape or image.dtype != np.uint8:
        raise RuntimeError("deformation changed the image shape or dtype")
    error = np.abs(image.astype(np.int16) - source.astype(np.int16))
    changed = int(np.any(error, axis=-1).sum())
    mae = float(error.mean())
    if changed == 0:
        change = "identity"
    elif mae < NEAR_IDENTITY_MAE:
        change = "near_identity"
    else:
        change = "changed"
    delta = np.abs(positions - origin)
    return {
        "image_rgb_sha256": digest_array(image),
        "positions_sha256": digest_array(positions, "<i8"),
        "change": change,
        "pixels_changed": changed,
        "mean_absolute_rgb_level_change": mae,
        "maximum_absolute_rgb_level_change": int(error.max()),
        "control_points_moved": int(np.any(delta != 0, axis=-1).sum()),
        "max_absolute_row_col_displacement_px": delta.max(axis=0).tolist(),
    }


def tevc_variance(same_class_features, new_embedding):
    combined = np.vstack([same_class_features, new_embedding])
    return float(np.var(combined, axis=0, ddof=0).sum())


def check_mscea(classifier, label, indices, images, embeddings, probabilities):
    runs = []
    for record, source, embedding, source_probabilities in zip(indices, images, embeddings, probabilities):
        source_probability = float(source_probabilities[label])
        observed = []

        def evaluate(image):
            feature, probability = classifier.embedding_and_probabilities(image)
            observed.append(float(probability[label]))
            return feature, observed[-1]

        result = paper.augment_mscea_image(source, embeddings, evaluate, seed=SEED + record, **MSCEA)
        if result.evaluations != MSCEA["budget"] or observed[0] != source_probability:
            raise RuntimeError("MSCEA budget or source probability differs from the expected reference")
        baseline = tevc_variance(embeddings, embedding)
        candidates = []
        for solution in result.solutions:
            independently_extracted, new_probabilities = classifier.embedding_and_probabilities(solution.image)
            candidate_probability = float(new_probabilities[label])
            independent_violation = max(0.0, source_probability - candidate_probability)
            independent_objective = tevc_variance(embeddings, independently_extracted)
            if independent_violation != 0.0 or solution.violation != independent_violation:
                raise RuntimeError(f"MSCEA returned an infeasible candidate for test record {record}")
            np.testing.assert_allclose(solution.objective, independent_objective, rtol=0, atol=1e-12)
            candidates.append({
                **summarize_change(source, solution.image, result.source_points, solution.positions),
                "source_class_probability": candidate_probability,
                "source_class_probability_change": candidate_probability - source_probability,
                "predicted_class": int(new_probabilities.argmax()),
                "embedding_sha256": digest_array(independently_extracted, "<f8"),
                "objective": solution.objective,
                "independently_recomputed_objective": independent_objective,
                "independently_recomputed_violation": independent_violation,
                "objective_change_from_identity": independent_objective - baseline,
            })
        runs.append({
            "record_index": record,
            "seed": SEED + record,
            "evaluations": result.evaluations,
            "source_points": len(result.source_points),
            "source_points_sha256": digest_array(result.source_points, "<i8"),
            "source_class_probability": source_probability,
            "identity_objective": baseline,
            "classifier_calls_in_search": len(observed),
            "classifier_calls_below_source_probability": sum(prob < source_probability for prob in observed),
            "candidates": candidates,
        })
    return runs


def checked_entropy(image, *, merge_last_bin=False):
    """Count (gray, neighbor mean) pairs directly as an independent entropy check."""
    padded = np.pad(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), 1).astype(np.int64)
    pairs = Counter()
    for row, col in np.ndindex(image.shape[:2]):
        i, j = row + 1, col + 1
        gray = int(padded[i, j])
        mean = int((padded[i - 1, j] + padded[i + 1, j] + padded[i, j - 1] + padded[i, j + 1]) // 4)
        if merge_last_bin and (gray, mean) == (255, 255):
            gray = 254
        pairs[gray, mean] += 1
    area = image.shape[0] * image.shape[1]
    probabilities = (count / area for count in pairs.values())
    return math.fsum(-p * math.log2(p) for p in probabilities)


def moments(values):
    mean = math.fsum(values) / len(values)
    variance = math.fsum((value - mean) ** 2 for value in values) / len(values)
    return {"mean": mean, "population_variance": variance}


def moment_loss(original, augmented):
    target = (1 + MHOA["variance_increment"]) * original["population_variance"]
    return abs(augmented["mean"] - original["mean"]) + abs(augmented["population_variance"] - target)


def check_mhoa(indices, images):
    result = paper.augment_mhoa_group(images, **MHOA)
    original_entropy = [checked_entropy(image) for image in images]
    archive_original_entropy = [checked_entropy(image, merge_last_bin=True) for image in images]
    original = moments(original_entropy)
    archive_original = moments(archive_original_entropy)
    np.testing.assert_allclose(result.source_entropies, original_entropy, rtol=0, atol=1e-12)
    ranked_trials = sorted(
        (loss, i) for i, loss in enumerate(result.trial_losses, 1) if loss is not None
    )[:3]
    if result.evaluations != MHOA["budget"] or [(s.loss, s.trial) for s in result.solutions] != ranked_trials:
        raise RuntimeError("MHOA group budget or rank differs from the trial results")
    groups = []
    for solution in result.solutions:
        entropy = [checked_entropy(image) for image in solution.images]
        archive_entropy = [checked_entropy(image, merge_last_bin=True) for image in solution.images]
        augmented = moments(entropy)
        pooled = moments(archive_original_entropy + archive_entropy)
        independent_loss = moment_loss(original, augmented)
        np.testing.assert_allclose(solution.entropies, entropy, rtol=0, atol=1e-12)
        np.testing.assert_allclose(solution.loss, independent_loss, rtol=0, atol=1e-12)
        members = [
            {"record_index": record, "entropy_bits": h, **summarize_change(source, rendered, origin, positions)}
            for record, h, source, rendered, origin, positions in zip(
                indices, entropy, images, solution.images, result.source_points, solution.positions
            )
        ]
        if any(max(item["max_absolute_row_col_displacement_px"]) > MHOA["radius"] for item in members):
            raise RuntimeError("MHOA produced a proposal outside the contour neighborhood")
        groups.append({
            "trial": solution.trial,
            "loss": solution.loss,
            "independently_recomputed_loss": independent_loss,
            "augmented_entropy_moments": augmented,
            "archive_pooled_entropy_moments": pooled,
            "archive_pooled_loss": moment_loss(archive_original, pooled),
            "members": members,
        })
    return {
        "group_evaluations": result.evaluations,
        "failed_warp_groups": result.trial_losses.count(None),
        "trial_losses_in_order": result.trial_losses,
        "sources": [
            {"record_index": record, "entropy_bits": h, "control_points": len(points),
             "control_points_sha256": digest_array(points, "<i8")}
            for record, h, points in zip(indices, original_entropy, result.source_points)
        ],
        "original_entropy_moments": original,
        "target_variance": (1 + MHOA["variance_increment"]) * original["population_variance"],
        "identity_group_loss": moment_loss(original, original),
        "retained_groups": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cifar-archive", type=Path, required=True)
    parser.add_argument("--model-code", type=Path, required=True)
    parser.add_argument("--model-weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    for name, expected in INPUTS.items():
        path = getattr(args, name)
        if digest_file(path) != expected["sha256"]:
            parser.error(f"SHA-256 mismatch for {path}")

    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    classifier = Classifier(args.model_code, args.model_weights)
    classes, labels, test_images, batch_hash = load_cifar(args.cifar_archive)
    label = int(labels[0])
    indices = np.flatnonzero(labels == label)[:GROUP_SIZE].tolist()
    images = test_images[indices]
    descriptors = [classifier.embedding_and_probabilities(image) for image in images]
    embeddings = np.stack([feature for feature, _ in descriptors])
    probabilities = np.stack([probability for _, probability in descriptors])
    accuracy = check_classifier(classifier, test_images, labels)
    report = {
        "software": {"python": platform.python_version(), "numpy": np.__version__, "scipy": scipy.__version__,
                     "opencv": cv2.__version__, "torch_cpu": torch.__version__, "torch_threads": torch.get_num_threads()},
        "implementation_sha256": {
            "examples/run_paper_classification.py": digest_file(__file__),
            "region_augmentation/geometry.py": digest_file(geometry.__file__),
            "region_augmentation/paper.py": digest_file(paper.__file__),
            "region_augmentation/search.py": digest_file(search_module.__file__),
        },
        "inputs": INPUTS,
        "cifar_source": CIFAR_SITE,
        "test_batch": TEST_BATCH,
        "test_batch_sha256": batch_hash,
        "selection": "First five records matching the label of zero-based record 0, in batch order",
        "class_id": label,
        "class_name": classes[label],
        "rgb_shape": [32, 32, 3],
        "classifier": {
            "architecture": "cifar10_resnet20",
            "normalization_reference": NORMALIZATION_REFERENCE,
            "published_training_log": TRAINING_LOG,
            "rgb_mean": RGB_MEAN,
            "rgb_std": RGB_STD,
            "features": "64-dimensional input of the final fully connected layer, after global average pooling",
            "probabilities": "float64 softmax of the model's float32 logits",
            "original_test_batch_accuracy": accuracy,
        },
        "sources": [
            {"record_index": record, "image_rgb_sha256": digest_array(image),
             "embedding_sha256": digest_array(feature, "<f8"),
             "predicted_class": int(probability.argmax()), "source_class_probability": float(probability[label])}
            for record, image, (feature, probability) in zip(indices, images, descriptors)
        ],
        "near_identity_mean_absolute_rgb_level_threshold": NEAR_IDENTITY_MAE,
        "mscea": {"parameters": MSCEA, "runs": check_mscea(classifier, label, indices, images, embeddings, probabilities)},
        "mhoa": {"parameters": {**MHOA, "differential_factor": 0.5}, **check_mhoa(indices, images)},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

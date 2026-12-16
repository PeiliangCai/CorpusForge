"""CLI for T2 handoff readback, screening, curation and delivery verification."""

from argparse import ArgumentParser
import json
from pathlib import Path
from sqlite3 import Error as DatabaseError
import sys
from zipfile import BadZipFile

from region_augmentation.io import InputError, load_json, write_json


def _write_result(path, result, *, inputs):
    if path is None:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return
    if any(path.resolve() == item.resolve() for item in inputs if item is not None):
        raise InputError("the output must be separate from its input files")
    write_json(path, result)
    print(path)


def _read_t2(args):
    from ._screening_input import read_t2_handoff

    expected = load_json(args.expected_binding) if args.expected_binding else None
    result = read_t2_handoff(args.t2_handoff, purpose=args.purpose, expected_binding=expected)
    _write_result(args.out, result, inputs=(args.t2_handoff, args.expected_binding))


def _add_batch_status(screened, path):
    status = load_json(path)
    expected = {"batch_id": screened["batch_id"], "binding": screened["binding"],
                "materials_digest": screened["materials_digest"], "target_count": screened["target_count"],
                "candidate_limit": screened["candidate_limit"], "engineering_only": screened["engineering_only"]}
    if (not screened["round_id"] or not isinstance(status, dict)
            or any(status.get(key) != value for key, value in expected.items())):
        raise InputError("T3 status does not match the screened batch")
    rounds = status.get("rounds")
    if not isinstance(rounds, list) or not all(isinstance(row, dict) for row in rounds):
        raise InputError("T3 status does not contain valid rounds")
    matches = [row for row in rounds if row.get("round_id") == screened["round_id"]]
    if len(matches) != 1:
        raise InputError("T3 status does not identify the screened round")
    row = matches[0]
    details = row.get("details")
    round_number = row.get("round_number")
    available = row.get("material_available")
    feedback_received = row.get("feedback_received")
    if (not isinstance(details, dict) or details.get("manifest_sha256") != screened["manifest_sha256"]
            or type(round_number) is not int or round_number < 1 or type(available) is not bool
            or type(feedback_received) is not bool
            or row.get("generated_candidate_count") != len(screened["reviews"])
            or screened.get("round_number") not in (None, round_number)
            or screened.get("batch_material_available") not in (None, available)):
        raise InputError("T3 status does not match the manifest digest, round number, count or review state")
    screened.update(round_number=round_number, batch_material_available=available,
                    upstream_feedback_received=feedback_received)


def _screen(args):
    from .screening import screen_round

    result = screen_round(args.manifest, observations=args.observations,
                          revised_rule_source=args.revised_rule_source, previous_report=args.previous_report)
    if args.t3_status is not None:
        _add_batch_status(result, args.t3_status)
    return result


def _screen_report(args):
    result = _screen(args)
    _write_result(args.out, result, inputs=(args.manifest, args.observations, args.revised_rule_source,
                                          args.previous_report, args.t3_status))


def _curate(args):
    from .delivery import curate_round

    state_path = args.state if args.state is not None else args.out / "ledger.sqlite"
    published = curate_round(_screen(args), state_path=state_path, output_dir=args.out, caption_format=args.caption_format,
                             next_round_id=args.next_round_id, requested_candidate_count=args.requested_candidate_count)
    print(published["archive_path"])


def _read_delivery(args):
    from .delivery import read_delivery

    result = read_delivery(args.bundle)
    if args.out is not None and args.bundle.is_dir() and args.out.resolve().is_relative_to(args.bundle.resolve()):
        raise InputError("the verification report must be outside the input delivery directory")
    _write_result(args.out, result, inputs=(args.bundle,))


def _add_screening_inputs(parser):
    parser.add_argument("--manifest", type=Path, required=True, help="T3 manifest.json")
    parser.add_argument("--observations", type=Path, help="independent observations bound to the candidates")
    parser.add_argument("--revised-rule-source", type=Path, help="official T2 rules for re-review")
    parser.add_argument("--previous-report", type=Path, help="earlier T4 screening report for re-review")
    parser.add_argument("--t3-status", type=Path, help="T3 batch status.json containing this round")


def main(argv=None):
    parser = ArgumentParser(prog="python -m dataset_curation", description=__doc__)
    commands = parser.add_subparsers(required=True)
    read_t2 = commands.add_parser("read-t2", aliases=["preflight"], help="read an official T2 handoff as T4")
    read_t2.add_argument("--t2-handoff", type=Path, required=True)
    read_t2.add_argument("--purpose", choices=("preflight", "review", "dispatch"), default="preflight")
    read_t2.add_argument("--expected-binding", type=Path)
    read_t2.add_argument("--out", type=Path)
    read_t2.set_defaults(action=_read_t2)
    screen = commands.add_parser("screen", help="review a T3 manifest and write candidate-level results")
    _add_screening_inputs(screen)
    screen.add_argument("--out", type=Path, required=True, help="screening report JSON")
    screen.set_defaults(action=_screen_report)
    curate = commands.add_parser("curate", help="screen, caption, accumulate, and export a round")
    _add_screening_inputs(curate)
    curate.add_argument("--out", type=Path, required=True, help="the publication directory for this round")
    curate.add_argument("--state", type=Path, help="the same cumulative T4 ledger file for all rounds of a batch")
    curate.add_argument("--caption-format", choices=("short", "measurement"), help="engineering caption format")
    curate.add_argument("--next-round-id", help="identifier for the requested T3 supplement, if any")
    curate.add_argument("--requested-candidate-count", type=int, help="candidate allowance to request in the supplement")
    curate.set_defaults(action=_curate)
    read = commands.add_parser("read-delivery", help="verify and read a copied directory or ZIP file")
    read.add_argument("--bundle", type=Path, required=True)
    read.add_argument("--out", type=Path)
    read.set_defaults(action=_read_delivery)
    args = parser.parse_args(argv)
    try:
        args.action(args)
    except (OSError, ValueError, DatabaseError, BadZipFile) as error:
        print(f"T4: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

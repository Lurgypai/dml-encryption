#!/usr/bin/env python3
"""Plan or submit the matched Perlmutter write-only benchmark matrix."""

import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from plan import COLUMNS_AT_64_NODES, LIBRARIES, NODE_COUNTS, SUITES, case_record, select, workloads


ROOT = Path(__file__).resolve().parent.parent
WALL_MINUTES = {128: 30, 256: 60, 512: 60, 1024: 120, 2048: 240}
PLAN_FIELDS = (
    "sequence", "case_id", "library", "suite", "repetition", "nodes", "writers",
    "nominal_gib", "payload_bytes", "wall_minutes", "requested_node_hours",
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--plan", action="store_true", help="Print a plan without submitting jobs (default).")
    action.add_argument("--submit", action="store_true", help="Submit one Slurm job per selected case.")
    libraries = parser.add_mutually_exclusive_group()
    libraries.add_argument("--library", action="append", choices=LIBRARIES, help="Filter libraries. Repeatable.")
    libraries.add_argument("--all-libraries", action="store_true", help="Include PDC, ADIOS2 and Zarr.")
    parser.add_argument("--suite", action="append", choices=SUITES, help="Filter encryption suites. Repeatable.")
    parser.add_argument("--nodes", action="append", type=int, choices=NODE_COUNTS, help="Filter nodes. Repeatable.")
    parser.add_argument("--size-gib", action="append", type=int, choices=COLUMNS_AT_64_NODES,
                        help="Filter nominal sizes. Repeatable.")
    parser.add_argument("--include-held", action="store_true", help="Enable the held 8-node, 2048-GiB cases.")
    parser.add_argument("--aes-repeats", type=int, default=1, help="AES passes across the filtered matrix.")
    parser.add_argument("--max-jobs", type=int, help="Limit this wave to at most this many cases.")
    parser.add_argument("--max-node-hours", type=float,
                        help="Stop the wave before its requested CPU node-hours would exceed this limit.")
    parser.add_argument("--offset", type=int, default=0, help="Skip this many cases in the same filtered plan.")
    parser.add_argument("--after-job", type=int, help="Depend on completion of a previous Slurm job.")
    parser.add_argument("--time-minutes", type=int, help="Override the per-size walltime for all selected cases.")
    parser.add_argument("--account", default=os.environ.get("NERSC_ACCOUNT"), help="Slurm account.")
    parser.add_argument("--qos", default="regular", help="Slurm QoS (default: regular).")
    parser.add_argument("--output", type=Path, help="Parent directory for submission records and results.")
    parser.add_argument("--keep-data", action="store_true", help="Keep successful datasets.")
    parser.set_defaults(stage="matrix")
    args = parser.parse_args()
    for name in ("aes_repeats", "max_jobs", "after_job", "time_minutes"):
        value = getattr(args, name)
        if value is not None and value < 1:
            parser.error(f"--{name.replace('_', '-')} must be positive.")
    if args.offset < 0:
        parser.error("--offset must be non-negative.")
    if args.max_node_hours is not None and (not math.isfinite(args.max_node_hours) or args.max_node_hours <= 0):
        parser.error("--max-node-hours must be positive and finite.")
    return args


def matrix_cases(args):
    default_libraries = LIBRARIES if args.all_libraries else ("adios2", "zarr")
    libraries = select(LIBRARIES, args.library or default_libraries)
    suites = select(SUITES, args.suite)
    base_cases = [
        case_record("matrix", *workload, library, suite)
        for workload in workloads(args, None)
        if workload[-1] == "ready"
        for library in libraries
        for suite in suites
    ]
    cases = []
    for repetition in range(1, args.aes_repeats + 1):
        for base in base_cases:
            if repetition > 1 and base["suite"] != "aes-256-gcm":
                continue
            cases.append(dict(base, case_id=f"{base['case_id']}-r{repetition}", repetition=repetition))
    return cases


def write_plan(stream, cases, offset, time_minutes):
    writer = csv.DictWriter(stream, PLAN_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for sequence, case in enumerate(cases, start=offset + 1):
        minutes = time_minutes or WALL_MINUTES[case["nominal_gib"]]
        writer.writerow(dict(case, sequence=sequence, wall_minutes=minutes,
                             requested_node_hours=f"{case['nodes'] * minutes / 60:g}"))


def select_wave(full_plan, args):
    selected = []
    node_minutes = 0
    for case in full_plan[args.offset:]:
        minutes = case["nodes"] * (args.time_minutes or WALL_MINUTES[case["nominal_gib"]])
        if args.max_node_hours is not None and (node_minutes + minutes) / 60 > args.max_node_hours:
            if not selected:
                raise ValueError(f"Case {case['case_id']} at offset {args.offset} requests {minutes / 60:g} "
                                 f"CPU node-hours, above --max-node-hours {args.max_node_hours:g}.")
            break
        selected.append(case)
        node_minutes += minutes
        if len(selected) == args.max_jobs:
            break
    return selected, node_minutes / 60


def submission_command(args, case, manifest, directory, previous_job):
    driver = ["python3", str(ROOT / "benchmarks/run.py"), "--profile", "perlmutter", "--write-only",
              "--manifest", str(manifest), "--output", str(directory / "results")]
    if args.keep_data:
        driver.append("--keep-data")
    wrapped = " ".join(shlex.quote(arg) for arg in driver)
    command = [
        "sbatch", "--parsable", "--export=ALL", f"--chdir={ROOT}", f"--nodes={case['nodes']}",
        "--ntasks-per-node=64", "--constraint=cpu", "--exclusive", "--mem=0", "--licenses=scratch",
        f"--qos={args.qos}", f"--time={args.time_minutes or WALL_MINUTES[case['nominal_gib']]}",
        f"--job-name={case['case_id']}", f"--output={manifest.parent}/slurm-%j.out",
        f"--error={manifest.parent}/slurm-%j.err", f"--wrap=exec {wrapped}",
    ]
    if args.account:
        command.append(f"--account={args.account}")
    if previous_job:
        command.extend([f"--dependency=afterany:{previous_job}", "--kill-on-invalid-dep=yes"])
    return command


def submit_cases(args, cases):
    if not shutil.which("sbatch"):
        raise ValueError("sbatch is required for --submit.")
    scratch = os.environ.get("PSCRATCH") or os.environ.get("SCRATCH")
    if args.output is None and not scratch:
        raise ValueError("Set PSCRATCH or pass --output.")
    output = (args.output or Path(scratch) / "dml-encryption-benchmarks").resolve()
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="matrix.", dir=output))
    print(f"Submission records: {directory}", file=sys.stderr, flush=True)
    with (directory / "plan.tsv").open("w") as stream:
        write_plan(stream, cases, args.offset, args.time_minutes)

    previous_job = args.after_job
    receipt = directory / "submission.tsv"
    with receipt.open("w") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(("sequence", "case_id", "status", "job_id", "after_job", "manifest"))
        for sequence, case in enumerate(cases, start=args.offset + 1):
            case_dir = directory / case["case_id"]
            case_dir.mkdir()
            manifest = case_dir / "case.jsonl"
            manifest.write_text(json.dumps(case) + "\n")
            command = submission_command(args, case, manifest, directory, previous_job)
            with (case_dir / "sbatch.stdout").open("w") as out, (case_dir / "sbatch.stderr").open("w") as err:
                result = subprocess.run(command, stdout=out, stderr=err)
            reply = (case_dir / "sbatch.stdout").read_text().strip()
            match = re.fullmatch(r"([1-9][0-9]*)(?:;[^;\s]+)?", reply)
            if result.returncode or not match:
                writer.writerow((sequence, case["case_id"], "submission-error", "", previous_job, manifest))
                raise RuntimeError(f"Submission stopped at {case['case_id']}. See {case_dir}/sbatch.stderr, "
                                   f"sbatch.stdout, and earlier job IDs in {receipt}.")
            job_id = match[1]
            writer.writerow((sequence, case["case_id"], "submitted", job_id, previous_job, manifest))
            stream.flush()
            print(f"{sequence}\t{case['case_id']}\t{job_id}", flush=True)
            previous_job = job_id


def main():
    args = parse_args()
    full_plan = matrix_cases(args)
    try:
        selected, node_hours = select_wave(full_plan, args)
        print(f"{len(selected)} of {len(full_plan)} ready cases, {node_hours:g} requested CPU node-hours "
              f"before QoS factors", file=sys.stderr, flush=True)
        if args.submit:
            if not selected:
                raise ValueError("No ready cases selected. Check the filters, held case, and offset.")
            submit_cases(args, selected)
        else:
            write_plan(sys.stdout, selected, args.offset, args.time_minutes)
        next_offset = args.offset + len(selected)
        if next_offset < len(full_plan):
            print(f"Next wave: use --offset {next_offset} with the same filters and repeats.", file=sys.stderr)
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"Matrix submission error: {error}")


if __name__ == "__main__":
    main()

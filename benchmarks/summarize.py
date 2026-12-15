#!/usr/bin/env python3
"""Summarize completed DML cases and PDC ew_enc exports for comparison."""

import argparse
from collections import defaultdict
import csv
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import sys
from types import SimpleNamespace

from plan import CHUNK_BYTES, LIBRARIES, SUITES, workloads


GIB = 1 << 30
LABELS = {"pdc": "PDC", "adios2": "ADIOS2", "zarr": "Zarr"}
PDC_SUITES = dict(zip(("none", "aes256", "chacha20"), SUITES))
LAYOUT = ("nodes", "payload_bytes", "width_k", "height_k", "writers")
CELL = ("profile", "suite") + LAYOUT
IDENTITY = ("library", "suite") + LAYOUT
CONTEXT = ("profile", "stage", "mode", "build_id", "working_tree_dirty", "stripe_setting",
           "adios2_window", "pdc_bin_dir")
TIMING_FIELDS = ("api_return", "native_complete", "write_step", "write_to_shutdown", "readback")
SUMMARY_FIELDS = IDENTITY + ("metric", "series", "trial_count", "median_gib_s", "min_gib_s",
                             "max_gib_s") + CONTEXT + ("source",)
CASE_FIELDS = ("case_id", "job_id", "status", "detail") + IDENTITY + CONTEXT + TIMING_FIELDS + (
    "slurm_state", "slurm_exit", "source",
)
COVERAGE_FIELDS = CELL + ("plan_status",) + tuple(
    field for library in LIBRARIES for field in (library + "_status", library + "_trials")
)
DML_PATTERNS = ("case.json", "*/case.json", "batch.*/*/case.json",
                "results/batch.*/*/case.json", "matrix.*/results/batch.*/*/case.json")


def matrix_layouts():
    args = SimpleNamespace(stage="matrix", nodes=None, size_gib=None, include_held=False)
    result, nominal_payloads = {}, {}
    for nodes, writers, width_k, height_k, nominal, status in workloads(args, None):
        payload = (width_k // 2) * (height_k // 2) * CHUNK_BYTES
        result[nodes, payload] = (width_k, height_k, writers, status)
        nominal_payloads[nodes, nominal] = payload
    return result, nominal_payloads


MATRIX, NOMINAL_PAYLOADS = matrix_layouts()


def read_tsv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def write_tsv(path, fields, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fields, delimiter="\t", lineterminator="\n",
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def get_layout(case):
    layout = {field: int(case[field]) for field in LAYOUT}
    width, height, writers = (layout[k] for k in ("width_k", "height_k", "writers"))
    if (min(layout.values()) < 1 or width % 2 or height % (2 * writers)
            or layout["payload_bytes"] != width // 2 * (height // 2) * CHUNK_BYTES):
        raise ValueError("invalid chunk layout or logical payload")
    return layout


def matched_layout(layout):
    expected = MATRIX.get((layout["nodes"], layout["payload_bytes"]))
    return expected is not None and expected[:3] == tuple(layout[k] for k in LAYOUT[2:])


def read_dml_timings(path, library, profile, mode):
    phases = {}
    for row in read_tsv(path):
        phase = row["phase"]
        if phase in phases:
            raise ValueError("duplicate timing " + phase)
        seconds = float(row["elapsed_seconds"])
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("invalid elapsed time for " + phase)
        phases[phase] = seconds
    if library == "pdc":
        if "pdc_write" not in phases:
            raise ValueError("missing PDC write timing")
        if profile != "local" and phases["pdc_write"] <= 0:
            raise ValueError("nonpositive PDC write timing")
        if mode == "write" and phases.get("pdc_write_to_shutdown", -1) < phases["pdc_write"]:
            raise ValueError("missing or inconsistent PDC write-through-shutdown timing")
        phases["write_step"] = phases["pdc_write"]
        if "pdc_write_to_shutdown" in phases:
            phases["write_to_shutdown"] = phases["pdc_write_to_shutdown"]
        if "pdc_read" in phases:
            phases["readback"] = phases["pdc_read"]
    else:
        writes = [phases.get(key, 0) for key in ("api_return", "native_complete", "write_step")]
        if not 0 < writes[0] <= writes[1] <= writes[2]:
            raise ValueError("missing or inconsistent API, completion, or write-step timing")
        if mode == "readback" and not 0 < phases.get("readback", 0) <= phases.get("read_step", 0):
            raise ValueError("missing or inconsistent readback timing")
    return {key: phases[key] for key in TIMING_FIELDS if key in phases}


def inputs_for_dml(roots):
    """Find case metadata by layout without traversing benchmark data files."""
    files, receipts = set(), set()
    for root in roots:
        if not root.is_dir():
            raise ValueError("DML input is not a directory: " + str(root))
        cases = {path.resolve() for pattern in DML_PATTERNS for path in root.glob(pattern)
                 if path.is_file()}
        wave_receipts = {path.resolve() for pattern in ("submission.tsv", "matrix.*/submission.tsv")
                         for path in root.glob(pattern) if path.is_file()}
        if root.name == "results" and (root.parent / "submission.tsv").is_file():
            wave_receipts.add((root.parent / "submission.tsv").resolve())
        if not cases and not wave_receipts:
            raise ValueError("No benchmark case metadata or submission receipts under " + str(root))
        files.update(cases)
        receipts.update(wave_receipts)
    return sorted(files), sorted(receipts)


def read_dml_case(path):
    row = dict(case_id=path.parent.name.rsplit(".", 1)[0], status="INVALID", profile="unknown",
               source=str(path.parent))
    try:
        case = json.loads(path.read_text())
        row.update({key: case[key] for key in ("case_id", "library", "suite", "stage")})
        row.update(get_layout(case))
        if row["library"] not in LIBRARIES or row["suite"] not in SUITES:
            raise ValueError("unknown library or cipher")
        provenance = json.loads(path.with_name("provenance.json").read_text())
        profile = provenance["profile"]
        mode = "write" if provenance["write_only"] else "readback"
        dirty = {False: "no", True: "yes"}.get(provenance.get("working_tree_dirty"), "unknown")
        revision = provenance.get("revision") or "unrecorded"
        row.update(profile=profile, mode=mode, job_id=str(provenance.get("slurm_job_id") or ""),
                   build_id=revision, working_tree_dirty=dirty,
                   adios2_window=provenance.get("adios2_window", ""),
                   pdc_bin_dir=provenance.get("pdc_bin_dir", ""))
        if profile not in ("local", "perlmutter"):
            raise ValueError("unknown runtime profile " + profile)
        status = path.with_name("status.txt")
        if not status.is_file():
            row.update(status="MISSING_STATUS", detail="runner did not record a terminal status")
            return row
        observed = status.read_text().strip()
        if observed != "PASS":
            row.update(status="FAIL" if observed.startswith("FAIL") else "INVALID",
                       detail=observed)
            return row
        if profile == "perlmutter" and not matched_layout(row):
            row.update(status="OUT_OF_MATRIX", detail="PASS with a layout outside the comparison matrix")
            return row
        row.update(read_dml_timings(path.with_name("timings.tsv"), row["library"], profile, mode))
        row["status"] = "PASS"
        dependency = {"adios2": "adios2_root", "zarr": "zarr_python", "pdc": "pdc_bin_dir"}
        settings = {key: provenance.get(key) for key in
                    ("mpi_launcher", "enc_wrapper_root", dependency[row["library"]])}
        settings["writers_per_node"] = row["writers"] // row["nodes"]
        if row["library"] == "pdc":
            hashes = path.with_name("pdc-build.sha256")
            if hashes.is_file():
                settings["pdc_executable_hashes"] = [line.split()[0] for line in hashes.read_text().splitlines()]
        if dirty != "no" or revision == "unrecorded":
            wave = next((parent for parent in path.parents if (parent / "submission.tsv").is_file()), path.parent.parent)
            settings["wave"] = str(wave)
        row["_settings"] = settings
        return row
    except (KeyError, OSError, TypeError, ValueError) as error:
        row.update(status="INVALID", detail=str(error))
        return row


def reconcile_dml_cases(files, receipts):
    cases = [read_dml_case(path) for path in files]
    seen_jobs = set()
    for case in cases:
        if case.get("job_id"):
            key = (case["job_id"], case["case_id"])
            if key in seen_jobs:
                raise ValueError("duplicate DML result for job {} and case {}".format(*key))
            seen_jobs.add(key)
    for path in receipts:
        receipts_by_case = {row["case_id"]: row for row in read_tsv(path)}
        plan = path.with_name("plan.tsv")
        if not plan.is_file():
            raise ValueError("Missing wave plan beside " + str(path))
        wave_cases = {(case["case_id"], case.get("job_id", "")): case for case in cases
                      if path.parent in Path(case["source"]).parents}
        for row in read_tsv(plan):
            receipt = receipts_by_case.get(row["case_id"], {})
            job_id = receipt.get("job_id", "")
            if job_id and (row["case_id"], job_id) in wave_cases:
                continue
            nodes, payload = int(row["nodes"]), int(row["payload_bytes"])
            width, height, _, _ = MATRIX[nodes, payload]
            planned = dict(case_id=row["case_id"], job_id=job_id, library=row["library"], suite=row["suite"],
                           nodes=nodes, payload_bytes=payload, width_k=width, height_k=height,
                           writers=int(row["writers"]), profile="perlmutter", stage="matrix", mode="write")
            result_without_job = wave_cases.get((row["case_id"], ""))
            if result_without_job is not None:
                if result_without_job.get("profile") == "unknown":
                    result_without_job.update(planned)
                continue
            submission_status = receipt.get("status", "")
            status = {"submitted": "MISSING_RESULT", "submission-error": "SUBMISSION_ERROR"}.get(
                submission_status, "NOT_SUBMITTED")
            cases.append(dict(planned, status=status, source=str(path.parent / row["case_id"])))
    return cases


def summarize_dml(cases):
    groups = defaultdict(list)
    sources = defaultdict(set)
    descriptions = {}
    for case in cases:
        if case["status"] != "PASS":
            continue
        info = {key: case.get(key, "") for key in CONTEXT}
        fingerprint = json.dumps(dict(info, **case["_settings"]), sort_keys=True)
        suffix = hashlib.sha256(fingerprint.encode()).hexdigest()[:8]
        dirty_label = {"yes": " · dirty", "unknown": " · unverified checkout"}.get(
            case["working_tree_dirty"], "")
        run_label = " · readback run" if case["mode"] == "readback" else ""
        series = "{} · {} · {}{} · {}".format(
            LABELS[case["library"]], case["profile"], case["build_id"][:8], dirty_label + run_label, suffix)
        info.update({key: case[key] for key in IDENTITY})
        for metric in TIMING_FIELDS:
            seconds = case.get(metric, 0)
            if seconds <= 0:
                continue
            key = fingerprint, tuple(case[field] for field in IDENTITY), metric
            groups[key].append(case["payload_bytes"] / GIB / seconds)
            sources[key].add(str(Path(case["source"]).parent))
            descriptions[key] = dict(info, metric=metric, series=series)
    return [
        dict(descriptions[key], trial_count=len(values), median_gib_s=rate(median(values)),
             min_gib_s=rate(min(values)), max_gib_s=rate(max(values)), source=" | ".join(sorted(sources[key])))
        for key, values in groups.items()
    ]


def rate(value):
    return "{:.9g}".format(value)


def pdc_value(value):
    if value in ("", "NA", None):
        return ""
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("invalid PDC throughput " + value)
    return value


def read_pdc_summaries(paths):
    rows = []
    seen = set()
    cohorts = defaultdict(set)
    for path in paths:
        for row in read_tsv(path):
            if row["mode"] != "write" or row["stage"] == "smoke":
                continue
            try:
                nodes, trials = int(row["nodes"]), int(row["runs"])
                logical = Decimal(row["payload_gib"]) * GIB
                if not logical.is_finite() or logical != int(logical) or trials < 1:
                    raise ValueError("invalid logical payload or trial count")
                payload = int(logical)
                width, height, writers, _ = MATRIX[nodes, payload]
                suite = PDC_SUITES[row["algorithm"]]
                build, stage, stripe = row.get("build_id") or "unrecorded", row["stage"], row["stripe_setting"]
                bin_dir = row["bin_dir"]
                key = stage, build, stripe, bin_dir, suite, nodes, payload
                if key in seen:
                    raise ValueError("duplicate PDC group {}. Export a single summary covering the raw trials".format(key))
                seen.add(key)
                series = "PDC · {} · {} · stripe {}".format(stage, build[:8], stripe)
                cohorts[series].add((build, bin_dir))
                description = dict(library="pdc", suite=suite, nodes=nodes, payload_bytes=payload,
                                   width_k=width, height_k=height, writers=writers, profile="perlmutter",
                                   stage=stage, mode="write", build_id=build, stripe_setting=stripe,
                                   pdc_bin_dir=bin_dir, trial_count=trials, series=series, source=str(path))
                median_rate = pdc_value(row["write_gib_s_median"])
                min_rate = pdc_value(row["write_gib_s_min"])
                max_rate = pdc_value(row["write_gib_s_max"])
                if median_rate:
                    if min_rate and max_rate and not float(min_rate) <= float(median_rate) <= float(max_rate):
                        raise ValueError("PDC throughput range does not contain its median")
                    rows.append(dict(description, metric="write_step", median_gib_s=median_rate,
                                     min_gib_s=min_rate, max_gib_s=max_rate))
                shutdown_rate = pdc_value(row.get("write_to_shutdown_gib_s_median"))
                if shutdown_rate:
                    rows.append(dict(description, metric="write_to_shutdown", median_gib_s=shutdown_rate))
            except (ArithmeticError, KeyError, TypeError, ValueError) as error:
                raise ValueError("{}: {}".format(path, error)) from error
    for row in rows:
        if len(cohorts[row["series"]]) > 1:
            detail = "\n".join((row["build_id"], row["pdc_bin_dir"]))
            row["series"] += " · " + hashlib.sha256(detail.encode()).hexdigest()[:8]
    return rows


def read_pdc_reviews(paths):
    cases = {}
    for path in paths:
        for row in read_tsv(path):
            job_id = row["job_id"]
            if re.fullmatch(r"\d+ of \d+ repeat jobs included in the summary\.", job_id):
                continue
            case = dict(case_id=row["case"], job_id=job_id, status=row["result"], library="pdc",
                        profile="perlmutter", detail=row["benchmark_status"], slurm_state=row["slurm_state"],
                        slurm_exit=row["slurm_exit"], source=row.get("logs") or str(path))
            match = re.fullmatch(r"ewbench-([a-z]+)-n(\d+)-(\d+)-([a-z0-9]+)-r\d+", row["case"])
            if match:
                stage, nodes, nominal, algorithm = match.groups()
                nodes, nominal = int(nodes), int(nominal)
                payload = NOMINAL_PAYLOADS.get((nodes, nominal))
                if payload is not None and algorithm in PDC_SUITES:
                    width, height, writers, _ = MATRIX[nodes, payload]
                    case.update(stage=stage, nodes=nodes, payload_bytes=payload, width_k=width, height_k=height,
                                writers=writers, suite=PDC_SUITES[algorithm], mode="write")
            key = job_id, row["case"]
            if key in cases and cases[key] != case:
                raise ValueError("conflicting audit records for PDC job " + job_id)
            cases.setdefault(key, case)
    return list(cases.values())


def summarize_coverage(summary, cases, show_matrix):
    counts = defaultdict(int)
    states = defaultdict(set)
    layouts = {}
    if show_matrix:
        for (nodes, payload), (width, height, writers, status) in MATRIX.items():
            for suite in SUITES:
                layouts[("perlmutter", suite, nodes, payload, width, height, writers)] = status
    for row in summary:
        if row["metric"] != "write_step":
            continue
        cell = tuple(row[field] for field in CELL)
        layouts.setdefault(cell, "local" if row["profile"] == "local" else "outside-matrix")
        counts[cell, row["library"]] += row["trial_count"]
    for row in cases:
        if any(field not in row for field in CELL) or row.get("library") not in LIBRARIES:
            continue
        cell = tuple(row[field] for field in CELL)
        layouts.setdefault(cell, "local" if row["profile"] == "local" else "outside-matrix")
        states[cell, row["library"]].add(row["status"])
    for cell, status in sorted(layouts.items()):
        row = dict(zip(CELL, cell), plan_status=status)
        for library in LIBRARIES:
            trials = counts[cell, library]
            row[library + "_trials"] = trials
            row[library + "_status"] = (
                "MEASURED" if trials else ", ".join(sorted(states[cell, library])) or "MISSING"
            )
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dml", action="append", type=Path, default=[],
                        help="DML result, batch, submission wave, or benchmark root. Repeatable.")
    parser.add_argument("--pdc-summary", action="append", type=Path, default=[],
                        help="TSV from the PDC ew_enc summarizer. Repeatable.")
    parser.add_argument("--pdc-review", action="append", type=Path, default=[],
                        help="PDC job audit TSV from review-repeat.py. Repeatable.")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not (args.dml or args.pdc_summary or args.pdc_review):
        parser.error("Provide at least one --dml, --pdc-summary, or --pdc-review input.")
    try:
        files, receipts = inputs_for_dml(args.dml)
        dml_cases = reconcile_dml_cases(files, receipts)
        pdc_rows = read_pdc_summaries(sorted({path.resolve() for path in args.pdc_summary}))
        pdc_cases = read_pdc_reviews(sorted({path.resolve() for path in args.pdc_review}))
        cases = dml_cases + pdc_cases
        summary = sorted(summarize_dml(dml_cases) + pdc_rows, key=lambda r: (
            r["profile"], r["suite"], r["payload_bytes"], r["nodes"], r["library"], r["series"], r["metric"]))
        args.output_dir.mkdir(parents=True, exist_ok=True)
        write_tsv(args.output_dir / "comparison.tsv", SUMMARY_FIELDS, summary)
        show_matrix = bool(pdc_rows or pdc_cases or any(row["profile"] == "perlmutter" for row in dml_cases))
        write_tsv(args.output_dir / "coverage.tsv", COVERAGE_FIELDS, summarize_coverage(summary, cases, show_matrix))
        write_tsv(args.output_dir / "cases.tsv", CASE_FIELDS, cases)
        print("Wrote {} throughput rows and {} job/case records to {}".format(len(summary), len(cases), args.output_dir))
    except (KeyError, OSError, TypeError, ValueError) as error:
        sys.exit("Benchmark summary error: " + str(error))


if __name__ == "__main__":
    main()

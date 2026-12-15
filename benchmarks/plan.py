#!/usr/bin/env python3
"""Plan matched PDC, ADIOS2, and Zarr cases without launching jobs."""

import argparse
import json
from itertools import product


LIBRARIES = ("pdc", "adios2", "zarr")
SUITES = ("plaintext", "aes-256-gcm", "chacha20-poly1305")
NODE_COUNTS = (8, 16, 32, 64)
WRITERS_PER_NODE = 63
CHUNK_SIDE = 512
ELEMENT_BYTES = 4
CHUNK_BYTES = CHUNK_SIDE * CHUNK_SIDE * ELEMENT_BYTES
CHUNK_SIDE_K = CHUNK_SIDE * ELEMENT_BYTES // 1024

# Keep these dimensions aligned with ew-enc-benchmarks/schedule.sh.
COLUMNS_AT_64_NODES = {128: 33, 256: 65, 512: 130, 1024: 260, 2048: 520}


def select(options, requested):
    """Apply a repeatable filter while preserving the canonical case order."""
    return [option for option in options if not requested or option in requested]


def case_record(stage, nodes, writers, width_k, height_k, nominal_gib, status, library, suite):
    chunk_rows = height_k // CHUNK_SIDE_K
    chunk_columns = width_k // CHUNK_SIDE_K
    chunk_count = chunk_rows * chunk_columns
    return {
        "case_id": f"{stage}-{nodes}n-{writers}w-{width_k}x{height_k}-{library}-{suite}",
        "stage": stage,
        "status": status,
        "library": library,
        "suite": suite,
        "nodes": nodes,
        "writers": writers,
        "nominal_gib": nominal_gib,
        "width_k": width_k,
        "height_k": height_k,
        "array_shape": [chunk_rows * CHUNK_SIDE, chunk_columns * CHUNK_SIDE],
        "chunk_shape": [CHUNK_SIDE, CHUNK_SIDE],
        "dtype": "int32",
        "chunk_count": chunk_count,
        "payload_bytes": chunk_count * CHUNK_BYTES,
    }


def workloads(args, parser):
    if args.stage == "local":
        writers = args.writers if args.writers is not None else 2
        width_k = args.width_k if args.width_k is not None else 4
        height_k = args.height_k if args.height_k is not None else CHUNK_SIDE_K * writers
        if min(writers, width_k, height_k) < 1:
            parser.error("local writers and dimensions must be positive")
        if width_k % CHUNK_SIDE_K or height_k % CHUNK_SIDE_K:
            parser.error("local dimensions must be multiples of 2 KiB")
        if height_k // CHUNK_SIDE_K % writers:
            parser.error("local chunk rows must be evenly divisible by the writer count")
        yield 1, writers, width_k, height_k, None, "ready"
        return

    selected_nodes = select(NODE_COUNTS, args.nodes)
    if args.stage == "pilot":
        selected_nodes = selected_nodes if args.nodes else [8]
        for nodes in selected_nodes:
            writers = WRITERS_PER_NODE * nodes
            yield nodes, writers, CHUNK_SIDE_K, CHUNK_SIDE_K * writers, None, "ready"
        return

    for nodes, nominal_gib in product(selected_nodes, select(COLUMNS_AT_64_NODES, args.size_gib)):
        writers = WRITERS_PER_NODE * nodes
        width_k = CHUNK_SIDE_K * COLUMNS_AT_64_NODES[nominal_gib] * 64 // nodes
        held = nodes == 8 and nominal_gib == 2048 and not args.include_held
        status = "held-memory-check" if held else "ready"
        yield nodes, writers, width_k, CHUNK_SIDE_K * writers, nominal_gib, status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", nargs="?", default="pilot", choices=("pilot", "matrix", "local"))
    parser.add_argument("--library", action="append", choices=LIBRARIES)
    parser.add_argument("--suite", action="append", choices=SUITES)
    parser.add_argument("--nodes", action="append", type=int, choices=NODE_COUNTS)
    parser.add_argument("--size-gib", action="append", type=int, choices=COLUMNS_AT_64_NODES)
    parser.add_argument("--include-held", action="store_true", help="enable the held 8-node, 2048-GiB cases")
    parser.add_argument("--writers", type=int, help="local writer count (default 2)")
    parser.add_argument("--width-k", type=int, help="local ew_enc width in KiB (default 4)")
    parser.add_argument("--height-k", type=int, help="local ew_enc height in KiB (default 2 per writer)")
    args = parser.parse_args()

    if args.stage != "matrix" and (args.size_gib or args.include_held):
        parser.error("--size-gib and --include-held require the matrix stage")
    if args.stage == "local" and args.nodes:
        parser.error("--nodes is only available for the Perlmutter stages")
    local_options = (args.writers, args.width_k, args.height_k)
    if args.stage != "local" and any(value is not None for value in local_options):
        parser.error("--writers, --width-k, and --height-k require the local stage")

    libraries = select(LIBRARIES, args.library)
    suites = select(SUITES, args.suite)
    for workload in workloads(args, parser):
        for library, suite in product(libraries, suites):
            print(json.dumps(case_record(args.stage, *workload, library, suite)))


if __name__ == "__main__":
    main()

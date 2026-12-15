#!/usr/bin/env python3
"""Plot Perlmutter throughput from the combined comparison.tsv."""

import argparse
import csv
from collections import defaultdict
from math import isfinite, nan
from pathlib import Path
from typing import NamedTuple, Optional

from plan import NODE_COUNTS, SUITES


GIB = 1 << 30
WEAK_BYTES_PER_NODE = 32760 << 20
METRICS = {
    "write_step": ("Write-step throughput",
                   "PDC times the client write step. ADIOS2 and Zarr time the MPI write step with output checks."),
    "api_return": ("Throughput through final write call",
                   "Each library reports its final write-call return. Earlier ADIOS2 and PDC batches may have drained."),
    "native_complete": ("Throughput through native completion",
                        "ADIOS2 times EndStep and Close. Zarr times LocalStore.close after chunk assignments."),
    "write_to_shutdown": ("Throughput through PDC shutdown",
                          "PDC times from client write launch through server shutdown."),
}
SUITE_NAMES = dict(zip(SUITES, ("Plaintext", "AES-256-GCM", "ChaCha20-Poly1305")))
LIBRARY_STYLES = {
    "pdc": ("#5C6670", "s"),
    "adios2": ("#0072B2", "o"),
    "zarr": ("#D55E00", "^"),
}


class Point(NamedTuple):
    library: str
    suite: str
    nodes: int
    payload: int
    series: str
    trials: int
    rate: float
    low: Optional[float]
    high: Optional[float]


def measurements(path, metric, suite):
    points = {}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            if row["profile"] != "perlmutter" or row["metric"] != metric or (suite and row["suite"] != suite):
                continue
            point = Point(row["library"], row["suite"], int(row["nodes"]), int(row["payload_bytes"]),
                          row["series"], int(row["trial_count"]), float(row["median_gib_s"]),
                          float(row["min_gib_s"]) if row["min_gib_s"] else None,
                          float(row["max_gib_s"]) if row["max_gib_s"] else None)
            if (point.library not in LIBRARY_STYLES or point.suite not in SUITE_NAMES
                    or point.nodes not in NODE_COUNTS or point.payload < 1 or point.trials < 1
                    or not isfinite(point.rate) or point.rate <= 0):
                raise ValueError(f"Invalid measurement in {path}: {point}")
            if (point.low is not None or point.high is not None) and (
                point.low is None or point.high is None
                or not (0 < point.low <= point.rate <= point.high and isfinite(point.high))
            ):
                raise ValueError(f"Invalid throughput range in {path}: {point}")
            key = (point.library, point.suite, point.series, point.nodes, point.payload)
            if key in points:
                raise ValueError(f"Duplicate measurement in {path}: {key}")
            points[key] = point
    if not points:
        raise ValueError(f"No Perlmutter measurements for {metric} in {path}.")
    return list(points.values())


def styles(points):
    result = {}
    line_styles = ("-", "--", "-.", ":")
    for library, (color, marker) in LIBRARY_STYLES.items():
        labels = sorted({point.series for point in points if point.library == library})
        for index, label in enumerate(labels):
            result[(library, label)] = dict(color=color, marker=marker,
                                            linestyle=line_styles[index % len(line_styles)])
    return result


def draw(axis, points, style, values):
    series = defaultdict(dict)
    for point in points:
        series[(point.library, point.series)][point.nodes] = point

    for key, appearance in style.items():
        if key not in series:
            continue
        by_node = series[key]
        rates = [values(by_node[node], by_node[node].rate) if node in by_node else nan
                 for node in NODE_COUNTS]
        axis.plot(NODE_COUNTS, rates, **appearance, linewidth=1.8, markersize=5)
        for node, point in by_node.items():
            if point.trials < 2 or point.low is None:
                continue
            value = values(point, point.rate)
            low, high = sorted((values(point, point.low), values(point, point.high)))
            axis.errorbar(node, value, yerr=[[value - low], [high - value]],
                          color=appearance["color"], fmt="none", capsize=3, linewidth=1)
    axis.set_xscale("log", base=2)
    axis.set_xticks(NODE_COUNTS, [str(node) for node in NODE_COUNTS])
    axis.set_xlim(NODE_COUNTS[0] / 1.12, NODE_COUNTS[-1] * 1.12)
    axis.set_xlabel("CPU nodes")
    axis.grid(axis="y", alpha=0.25)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)


def save(plt, figure, style, title, metric, output):
    for axis in figure.axes:
        if axis.get_visible():
            axis.set_ylim(bottom=0)
    handles = [plt.Line2D([], [], **appearance, label=label) for (_, label), appearance in style.items()]
    columns = min(len(handles), 3)
    legend_rows = (len(handles) + columns - 1) // columns
    figure.suptitle(title, x=0.06, y=0.98, ha="left", fontsize=14, fontweight="bold")
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.052, 0.92),
                  ncol=columns, frameon=False, fontsize=8.5)
    note = METRICS[metric][1]
    figure.text(0.06, 0.025, f"{note}\nPoints show medians. Whiskers show observed ranges where available.",
                fontsize=8.5, color="#444D56")
    figure.tight_layout(rect=(0.035, 0.08, 0.98, 0.865 - 0.04 * (legend_rows - 1)))
    figure.savefig(output, bbox_inches="tight")
    plt.close(figure)
    print(output)


def strong_plot(plt, points, suite, metric, output):
    payloads = sorted({point.payload for point in points})
    style = styles(points)
    columns = min(3, len(payloads))
    rows = (len(payloads) + columns - 1) // columns
    figure, axes = plt.subplots(rows, columns, squeeze=False, sharey=True,
                                figsize=(max(11, 4.1 * columns), 3.1 * rows + 1.4))
    for index, (axis, payload) in enumerate(zip(axes.flat, payloads)):
        draw(axis, (point for point in points if point.payload == payload), style,
             lambda point, rate: rate)
        axis.set_title(f"{payload / GIB:.10g} GiB total")
        if index % columns == 0:
            axis.set_ylabel("Aggregate throughput (GiB/s)")
    for axis in list(axes.flat)[len(payloads):]:
        axis.set_visible(False)
    save(plt, figure, style, f"{SUITE_NAMES[suite]} · Strong scaling · {METRICS[metric][0]}",
         metric, output)


def weak_plot(plt, points, suite, metric, output):
    diagonal = [point for point in points if point.payload == WEAK_BYTES_PER_NODE * point.nodes]
    if not diagonal:
        return
    style = styles(diagonal)
    figure, (rate_axis, time_axis) = plt.subplots(1, 2, sharex=True, figsize=(11, 4.8))
    draw(rate_axis, diagonal, style, lambda point, rate: rate / point.nodes)
    rate_axis.set_ylabel("Throughput per node (GiB/s)")
    draw(time_axis, diagonal, style, lambda point, rate: (point.payload / GIB) / rate)
    time_axis.set_ylabel("Seconds at median throughput")
    save(plt, figure, style, f"{SUITE_NAMES[suite]} · Weak scaling · {WEAK_BYTES_PER_NODE / GIB:.10g} GiB/node",
         metric, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path, help="comparison.tsv from summarize.py")
    parser.add_argument("--output-dir", type=Path, required=True, help="directory for SVG figures")
    parser.add_argument("--metric", choices=METRICS, default="write_step", help="timing endpoint to plot")
    parser.add_argument("--suite", choices=SUITES, help="plot a single suite")
    args = parser.parse_args()

    try:
        points = measurements(args.comparison, args.metric, args.suite)
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib import pyplot as plt

        args.output_dir.mkdir(parents=True, exist_ok=True)
        for suite in SUITES:
            selected = [point for point in points if point.suite == suite]
            if selected:
                suffix = f"{suite}-{args.metric}.svg"
                strong_plot(plt, selected, suite, args.metric, args.output_dir / f"strong-{suffix}")
                weak_plot(plt, selected, suite, args.metric, args.output_dir / f"weak-{suffix}")
    except ImportError as error:
        parser.error(f"Install Matplotlib in the plotting environment: {error}.")
    except (KeyError, OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

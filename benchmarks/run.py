"""Run a manifest of matched ew_enc cases in a local or Slurm allocation."""

import argparse
import csv
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from plan import CHUNK_BYTES, CHUNK_SIDE_K, LIBRARIES, SUITES, WRITERS_PER_NODE


ROOT = Path(__file__).resolve().parent.parent
PDC_ALGORITHMS = dict(zip(SUITES, ("none", "aes256", "chacha20")))
DATASET_NAMES = {"adios2": "data.bp", "zarr": "data.zarr"}
LARGE_PAYLOAD = 1 << 30
SCALED_PDC_CLOSE_TIMEOUT = "300"


def load_cases(stream, profile):
    cases = [json.loads(line) for line in stream if line.strip()]
    if not cases:
        raise ValueError("The manifest contains no cases.")
    for case in cases:
        name = case["case_id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError(f"Invalid case ID {name!r}.")
        if case["status"] != "ready":
            raise ValueError(f"Case {name} is held. Filter it out or enable it in the planner.")
        if case["library"] not in LIBRARIES or case["suite"] not in SUITES:
            raise ValueError(f"Invalid library or suite for {name}.")
        fields = ("width_k", "height_k", "writers", "nodes", "chunk_count", "payload_bytes")
        for field in fields:
            if type(case[field]) is not int or case[field] < 1:
                raise ValueError(f"Case {name} requires a positive integer {field}.")
        width, height, writers, nodes, count, payload = (case[field] for field in fields)
        chunks = (width // CHUNK_SIDE_K) * (height // CHUNK_SIDE_K)
        if width % CHUNK_SIDE_K or height % (CHUNK_SIDE_K * writers) or (count, payload) != (
            chunks, chunks * CHUNK_BYTES
        ):
            raise ValueError(f"Case {name} has an invalid chunk layout or payload.")
        if profile == "local" and nodes != 1:
            raise ValueError(f"Case {name} needs more than one node. Use a local plan or Perlmutter.")
        if profile == "perlmutter" and (
            nodes != int(os.environ.get("SLURM_JOB_NUM_NODES", "0")) or writers != WRITERS_PER_NODE * nodes
        ):
            raise ValueError(f"Case {name} needs an allocation with {nodes} CPU nodes and 63 writers per node.")
    return cases


def pdc_close_timeout(case, env):
    return env.get("PDC_CLOSE_TIMEOUT") or (
        SCALED_PDC_CLOSE_TIMEOUT if case["payload_bytes"] > LARGE_PAYLOAD else "60"
    )


def source_environment(path, select_mpi=False, base_env=None):
    # Send module/profile messages to stderr, apart from the exported variables.
    command = 'source "$1" >&2 && '
    if select_mpi:
        command += "dml_select_mpi && "
    output = subprocess.check_output(["bash", "-c", command + "env -0", "bash", path], env=base_env)
    return dict(os.fsdecode(item).split("=", 1) for item in output.split(b"\0") if item)


def run_logged(command, env, log):
    start = time.monotonic()
    stderr = log.with_suffix(".stderr")
    with log.open("w") as out, stderr.open("w") as err:
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
    elapsed = time.monotonic() - start
    if result.returncode:
        raise RuntimeError(f"Command exited with {result.returncode}. See {log} and {stderr}.")
    return elapsed


def driver_timings(path):
    timings = {}
    with path.open(errors="replace") as stream:
        for line in stream:
            name, separator, seconds = line.partition("\t")
            if separator and name in ("api_return", "native_complete", "readback"):
                timings[name] = float(seconds)
    return timings


def mpi_command(profile, case, env):
    command = [env["DML_MPIEXEC"], "-n", str(case["writers"])]
    if profile == "perlmutter":
        command += [
            "--exact", "--nodes", str(case["nodes"]), f"--ntasks-per-node={WRITERS_PER_NODE}",
            "--cpus-per-task=1", "--cpu-bind=cores", "--kill-on-bad-exit=1",
        ]
    return command


def build_adios2(profile, env, jobs, output):
    build = ROOT / ".setup" / profile / "build" / "adios2-benchmark"
    configure = [
        "cmake", "-S", ROOT / "benchmarks/adios2", "-B", build, "-DCMAKE_BUILD_TYPE=Release",
        f"-DADIOS2_ROOT={env['ADIOS2_ROOT']}", f"-Denc_wrapper_DIR={env['ENCWRAPPER_ROOT_DIR']}/cmake",
        f"-DCMAKE_C_COMPILER={env['DML_MPICC']}", f"-DCMAKE_CXX_COMPILER={env['DML_MPICXX']}",
    ]
    run_logged(configure, env, output / "configure-adios2.log")
    run_logged(["cmake", "--build", build, "--parallel", str(jobs)], env, output / "build-adios2.log")
    return build / "adios2_benchmark"


def check_zarr(cases, env, batch):
    imports = "import mpi4py; mpi4py.rc.initialize = False; from mpi4py import MPI; import numpy, zarr"
    if any(case["suite"] != "plaintext" for case in cases):
        imports += "; from zarr.registry import get_codec_class; get_codec_class('dml.enc-wrapper')"
    run_logged([env["DML_ZARR_PYTHON"], "-c", imports], env, batch / "check-zarr.log")


def run_driver(case, profile, env, directory, adios2, write_only):
    dataset = directory / DATASET_NAMES[case["library"]]
    if case["library"] == "adios2":
        env["ADIOS2_PLUGIN_PATH"] = str(adios2.parent)
        driver = [adios2]
    else:
        driver = [env["DML_ZARR_PYTHON"], "-m", "mpi4py", ROOT / "benchmarks/zarr_benchmark.py"]
    common = [dataset, case["suite"], str(case["width_k"]), str(case["height_k"])]
    launcher = mpi_command(profile, case, env) + driver
    write_log = directory / "write.log"
    timings = {"write_step": run_logged(launcher + ["write", *common], env, write_log)}
    measured = driver_timings(write_log)
    if not {"api_return", "native_complete"} <= measured.keys():
        raise RuntimeError(f"Missing driver write timing. See {write_log}.")
    timings.update(measured)
    if not write_only:
        read_log = directory / "read.log"
        timings["read_step"] = run_logged(launcher + ["read", *common], env, read_log)
        measured = driver_timings(read_log)
        if "readback" not in measured:
            raise RuntimeError(f"Missing driver readback timing. See {read_log}.")
        timings.update(measured)
    return timings


def pdc_environment(profile, env):
    config = os.environ.get("PDC_ENV")
    sibling_env = ROOT.parent / "test/pdc-encryption/pdc_env.sh"
    if not config and profile == "local" and not (env.get("PDC_BIN_DIR") or env.get("BIN_DIR")) and sibling_env.is_file():
        config = sibling_env
    # Load PDC's dependencies before selecting the shared benchmark wrapper.
    base_env = env.copy()
    base_env.pop("DML_ENC_KEY", None)
    if config:
        config = Path(config).resolve()
        if not config.is_file():
            raise ValueError(f"PDC_ENV does not identify a readable environment file: {config}")
    pdc = source_environment(config, base_env=base_env) if config else base_env
    pdc.pop("PDC_ENV", None)
    bin_dir = pdc.get("PDC_BIN_DIR") or pdc.get("BIN_DIR")
    if not bin_dir and pdc.get("PDC_SRC_DIR"):
        bin_dir = Path(pdc["PDC_SRC_DIR"]) / "build/bin"
    if not bin_dir:
        raise ValueError("Set PDC_ENV or PDC_BIN_DIR to the compatible ew_enc 2 build.")
    bin_dir = Path(bin_dir).resolve()
    pdc["PDC_BIN_DIR"] = pdc["BIN_DIR"] = str(bin_dir)
    prefix = Path(env["ENCWRAPPER_ROOT_DIR"])
    wrapper_dirs = [str(prefix / name) for name in ("lib", "lib64") if (prefix / name / "libenc_wrapper.so").exists()]
    if not wrapper_dirs:
        raise ValueError(f"Set up the pinned enc_wrapper in {prefix} before running PDC.")
    dependency_root = ROOT / ".setup" / profile / "dependencies"
    crypto_dirs = [
        str(dependency_root / package / name)
        for package in ("gcrypt", "gpg-error")
        for name in ("lib", "lib64")
        if (dependency_root / package / name).is_dir()
    ]
    server_lib_dir = (bin_dir / "pdc_server").resolve().parent
    pdc_dirs = [str(server_lib_dir)] if (server_lib_dir / "libpdc.so").exists() else []
    library_dirs = pdc.get("LD_LIBRARY_PATH")
    pdc["LD_LIBRARY_PATH"] = ":".join(wrapper_dirs + pdc_dirs + crypto_dirs + ([library_dirs] if library_dirs else []))
    pdc["MPIEXEC"] = env["DML_MPIEXEC"]
    pdc["TMPDIR"] = env["TMPDIR"]
    return pdc


def prepare_pdc(profile, env, cases, batch):
    pdc = pdc_environment(profile, env)
    helpers = Path(os.environ.get("PDC_HELPERS") or ROOT.parent / "test/pdc_helper_scripts").resolve()
    relative_helper = "local-debug/run.sh" if profile == "local" else "ew_encrypt_scripts/run_case.sh"
    helper = helpers / relative_helper
    if not helper.is_file():
        raise ValueError(f"Missing {helper}. Set PDC_HELPERS to the helper repository.")
    if profile == "perlmutter" and not (helpers / "ew-enc-benchmarks/verify-output.sh").is_file():
        raise ValueError(f"Missing the scaled placement verifier in {helpers}/ew-enc-benchmarks.")
    bin_dir = Path(pdc["BIN_DIR"])
    executables = [bin_dir / name for name in ("ew_enc", "pdc_server", "close_server")]
    for executable in executables:
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"Missing PDC executable {executable}. Check PDC_BIN_DIR.")
    helper_env = pdc.copy()
    if (bin_dir / "libpdc.so").is_file():
        helper_env["LD_LIBRARY_PATH"] = f"{bin_dir}:{pdc['LD_LIBRARY_PATH']}"
    wrapper_prefix = Path(env["ENCWRAPPER_ROOT_DIR"])
    pinned_wrappers = {
        path.resolve() for path in wrapper_prefix.glob("lib*/libenc_wrapper.so") if path.is_file()
    }
    for executable in executables:
        linkage = batch / f"pdc-linkage-{executable.name}.txt"
        run_logged(["ldd", executable], helper_env, linkage)
        libraries = linkage.read_text()
        if "=> not found" in libraries:
            raise ValueError(f"PDC build libraries are missing. See {linkage}.")
        if executable.name == "pdc_server" and any(case["suite"] != "plaintext" for case in cases):
            wrappers = set()
            for line in libraries.splitlines():
                name, separator, path = line.strip().partition(" => ")
                if separator and re.fullmatch(r"libenc_wrapper\.so(?:\.[0-9]+)*", name):
                    wrappers.add(Path(path.rsplit(" (", 1)[0]).resolve())
            if not wrappers or not wrappers <= pinned_wrappers:
                raise ValueError(f"PDC server must resolve the pinned enc_wrapper from {wrapper_prefix}. See {linkage}.")
    log = batch / "pdc-version.log"
    run_logged(["timeout", "--kill-after=2s", "5s", executables[0], "--version"], helper_env, log)
    if log.read_text().strip() != "ew_enc 2":
        raise ValueError(f"PDC requires ew_enc 2. See {log}.")
    if profile == "perlmutter" and pdc.get("PDC_CLOSE_TIMEOUT"):
        if not re.fullmatch(r"[1-9][0-9]*", pdc["PDC_CLOSE_TIMEOUT"]):
            raise ValueError("Set PDC_CLOSE_TIMEOUT to positive seconds.")
    if profile == "local" and any(case["writers"] > 32 or case["payload_bytes"] > (128 << 30) for case in cases):
        raise ValueError("The local PDC helper supports up to 32 writers and 128 GiB per case.")
    return pdc, helper, executables


def run_pdc(case, profile, env, directory, write_only, keep_data, prepared):
    pdc, helper, executables = prepared
    pdc = pdc.copy()
    pdc.pop("PDC_TF_EW_KEY", None)
    pdc["PDC_SERVER_CACHE_MAX_SIZE"] = "0"
    pdc.pop("PDC_SERVER_CACHE_NO_FLUSH", None)
    if "DML_ENC_KEY" in env:
        pdc["PDC_TF_EW_KEY"] = env["DML_ENC_KEY"]
    algorithm = PDC_ALGORITHMS[case["suite"]]
    dimensions = [str(case["width_k"]), str(case["height_k"])]
    if profile == "local":
        pdc.update(PDC_LOCAL_RUN_ROOT=str(directory / "pdc"), PDC_LOCAL_KEEP_DATA=str(int(keep_data)))
        args = [algorithm, *dimensions, str(case["writers"])]
        pattern = "*/timings.tsv"
    else:
        pdc.update(PDC_DATA_ROOT=str(directory / "pdc"), EW_BENCH_KEEP_DATA=str(int(keep_data)), EW_BENCH_STAGE=case["stage"],
                   EW_BENCH_MODE="write" if write_only else "readback")
        pdc["PDC_CLOSE_TIMEOUT"] = pdc_close_timeout(case, pdc)
        library = "none" if algorithm == "none" else "gcrypt"
        args = [case["case_id"], *dimensions, library, algorithm]
        pattern = "*/*/logs/timings.tsv"
    with (directory / "pdc-build.sha256").open("w") as stream:
        subprocess.run(["sha256sum", "--", *executables], stdout=stream, check=True)
    timings = {"pdc_case_step": run_logged(["bash", helper, *args], pdc, directory / "pdc.log")}
    timing_files = list((directory / "pdc").glob(pattern))
    if len(timing_files) != 1:
        raise RuntimeError(f"Expected one PDC timing table. See {directory / 'pdc.log'}.")
    native_timing = timing_files[0]
    with native_timing.open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            timings[f"pdc_{row['phase']}"] = float(row["elapsed_seconds"])
    client_log = native_timing.with_name("write.log" if profile == "local" else "client.out")
    if client_log.exists():
        timings.update(driver_timings(client_log))
    expected = {"pdc_write", "pdc_close" if profile == "local" else "pdc_shutdown"}
    expected.add("pdc_write_to_shutdown" if write_only else "pdc_read")
    if not expected <= timings.keys():
        raise RuntimeError(f"Missing PDC phase timings. See {native_timing}.")
    return timings


def run_case(case, options, runtime, output, adios2, pdc, checkout):
    directory = Path(tempfile.mkdtemp(prefix=f"{case['case_id']}.", dir=output))
    env = runtime.copy()
    for setting in ("DML_ENC_KEY", "DML_ENC_COMPAT_SUITE", "PDC_TF_EW_KEY"):
        env.pop(setting, None)
    if case["suite"] != "plaintext":
        env["DML_ENC_KEY"] = secrets.token_hex(32)
    provenance = {
        "profile": options.profile, **checkout, "slurm_job_id": env.get("SLURM_JOB_ID"),
        "slurm_nodes": env.get("SLURM_JOB_NODELIST"), "mpi_launcher": env["DML_MPIEXEC"],
        "adios2_root": env["ADIOS2_ROOT"], "enc_wrapper_root": env["ENCWRAPPER_ROOT_DIR"],
        "zarr_python": env["DML_ZARR_PYTHON"], "write_only": options.write_only,
        "keep_data": options.keep_data,
    }
    if case["library"] == "adios2":
        provenance["adios2_window"] = env.get("DML_BENCH_ADIOS2_WINDOW", "256")
    elif case["library"] == "pdc":
        pdc_env, helper, _ = pdc
        provenance["pdc_helper"] = str(helper)
        provenance["pdc_bin_dir"] = pdc_env["BIN_DIR"]
        close_timeout = pdc_env.get("PDC_LOCAL_CLOSE_TIMEOUT") or "120"
        if options.profile == "perlmutter":
            close_timeout = pdc_close_timeout(case, pdc_env)
        provenance["pdc_close_timeout_seconds"] = int(close_timeout)
    (directory / "case.json").write_text(json.dumps(case, indent=2) + "\n")
    (directory / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(f"Running {case['case_id']} in {directory}", flush=True)
    try:
        if case["library"] == "pdc":
            timings = run_pdc(case, options.profile, env, directory, options.write_only, options.keep_data, pdc)
        else:
            timings = run_driver(case, options.profile, env, directory, adios2, options.write_only)
        with (directory / "timings.tsv").open("w") as stream:
            stream.write("phase\telapsed_seconds\n")
            for phase, seconds in timings.items():
                stream.write(f"{phase}\t{seconds:.9f}\n")
        if case["library"] != "pdc" and not options.keep_data:
            dataset = directory / DATASET_NAMES[case["library"]]
            if not dataset.is_dir() or dataset.is_symlink():
                raise RuntimeError(f"Expected a generated dataset directory at {dataset}.")
            start = time.monotonic()
            shutil.rmtree(dataset)
            (directory / "cleanup-seconds.txt").write_text(f"{time.monotonic() - start:.9f}\n")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        (directory / "status.txt").write_text(f"FAIL {error}\n")
        raise
    (directory / "status.txt").write_text("PASS\n")
    print(f"PASS {case['case_id']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("local", "perlmutter"), default="local")
    parser.add_argument("--manifest", type=Path, help="JSON Lines file from plan.py. Defaults to stdin.")
    parser.add_argument("--output", type=Path, help="Directory for this batch's run directories and logs.")
    parser.add_argument("--jobs", type=int, default=4, help="Parallel jobs for building the ADIOS2 driver.")
    parser.add_argument("--write-only", action="store_true", help="Skip readback for timed write runs.")
    parser.add_argument("--allow-large-readback", action="store_true", help="Allow readback over 1 GiB per case.")
    parser.add_argument("--keep-data", action="store_true", help="Keep dataset directories after successful cases.")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive.")
    if args.profile == "perlmutter" and not os.environ.get("SLURM_JOB_ID"):
        parser.error("Start the runner from an active Perlmutter CPU allocation.")
    if args.manifest is None and sys.stdin.isatty():
        parser.error("Pass --manifest or pipe a plan from plan.py.")
    try:
        if args.manifest:
            with args.manifest.open() as stream:
                cases = load_cases(stream, args.profile)
        else:
            cases = load_cases(sys.stdin, args.profile)
        if args.profile == "local" and args.write_only and any(case["library"] == "pdc" for case in cases):
            parser.error("The local PDC helper always runs readback. Filter out PDC or omit --write-only.")
        if not (args.write_only or args.allow_large_readback):
            large_case = next((case for case in cases if case["payload_bytes"] > LARGE_PAYLOAD), None)
            if large_case:
                parser.error(f"{large_case['case_id']} exceeds 1 GiB. Pass --write-only or --allow-large-readback.")
        env = source_environment(ROOT / "scripts/profiles" / f"{args.profile}.sh", select_mpi=True)
        tmp = Path(env.get("TMPDIR", "/tmp"))
        if not tmp.is_dir() or not os.access(tmp, os.W_OK):
            tmp = ROOT / ".setup" / args.profile / "tmp"
            tmp.mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = str(tmp)
        default_output = ROOT / ".setup/local/benchmarks"
        scratch = env.get("PSCRATCH") or env.get("SCRATCH")
        if args.profile == "perlmutter" and scratch:
            default_output = Path(scratch) / "dml-encryption-benchmarks"
        elif args.profile == "perlmutter" and args.output is None:
            parser.error("Set PSCRATCH or pass --output on Perlmutter.")
        output = (args.output or default_output).resolve()
        output.mkdir(parents=True, exist_ok=True)
        batch = Path(tempfile.mkdtemp(prefix="batch.", dir=output))
        print(f"Benchmark batch: {batch}", flush=True)
        by_library = {library: [case for case in cases if case["library"] == library] for library in LIBRARIES}
        pdc = prepare_pdc(args.profile, env, by_library["pdc"], batch) if by_library["pdc"] else None
        if by_library["zarr"]:
            check_zarr(by_library["zarr"], env, batch)
        adios2 = build_adios2(args.profile, env, args.jobs, batch) if by_library["adios2"] else None
        checkout = {
            "revision": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, universal_newlines=True,
            ).strip(),
            "working_tree_dirty": bool(subprocess.check_output(
                ["git", "--no-optional-locks", "status", "--porcelain"], cwd=ROOT,
            )),
        }
        for case in cases:
            run_case(case, args, env, batch, adios2, pdc, checkout)
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Benchmark error: {error}")


if __name__ == "__main__":
    main()

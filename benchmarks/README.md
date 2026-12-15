# Matched ew_enc benchmark

The planner emits JSON Lines with exact dimensions, logical bytes, writer counts, and suite names. The runner reads the manifest and invokes one library and one suite at a time. Each case uses 512 × 512 `int32` chunks, with values 0 through 262143 in each chunk and whole chunk rows assigned to writers. The plaintext control uses the same logical data with encryption and compression disabled. PDC's plaintext path writes one payload file per server, while its encrypted path writes a file per chunk.

## Preview the plan

The default Perlmutter pilot has nine cases at eight CPU nodes and 504 MiB each. The local plan defaults to two writers and 4 MiB per case. Planning needs only Python and does not submit jobs.

```bash
python3 benchmarks/plan.py pilot
python3 benchmarks/plan.py local --library adios2 --suite aes-256-gcm
python3 benchmarks/plan.py matrix --nodes 8 --size-gib 128
```

The matrix matches the dimensions used by `ew-enc-benchmarks/schedule.sh`. The planner reports exact payload bytes and chunk counts alongside the nominal size.

## Local pilot

Use the project setup scripts for ADIOS2, Zarr, and the pinned Libgcrypt `enc_wrapper`. Install the Zarr codec with `./scripts/zarr-encryption-smoke.sh --install-only --profile local`. The runner recognizes the PDC checkouts in the adjacent `../test` workspace. Use `PDC_HELPERS`, `PDC_ENV`, or `PDC_BIN_DIR` to select other checkouts and builds. The local PDC helper always runs verified readback and uses one server.

```bash
python3 benchmarks/plan.py local | python3 benchmarks/run.py --profile local
```

If the local MPI environment has the same shared-memory restrictions as the workspace sandbox, export `UCX_TLS=self,sysv MPIR_CVAR_NOLOCAL=1` before running the pilot.

## First Perlmutter calibration

The ADIOS2 and Zarr encryption smoke tests have already passed on Perlmutter. Start with the nominal 128 GiB AES-256-GCM write-only calibration across all three libraries. Each case writes 133,056 chunks, or 129.94 GiB total. The 504 client ranks write 264 chunks each, so PDC exercises its 256-request limit.

Use the existing Perlmutter installations, a checkout on a filesystem visible to compute nodes, and the reference PDC helper checkout. Export `PDC_HELPERS` for the directory containing `ew_encrypt_scripts` and `ew-enc-benchmarks`, `PDC_ENV` for the dependencies of that PDC build, and `PDC_BIN_DIR` for the directory containing `ew_enc`, `pdc_server`, and `close_server`. Use PDC revision `3e771dde92709bd629708b52e3efa62127f47757` or a build known to have the same 256-request cap and verified readback. The runner checks the `ew_enc 2` version and records `ldd` output for the three executables. For encrypted PDC cases, it requires the server to resolve `enc_wrapper` to the pinned project build. Confirm the cap from the build's source revision.

Check both byte and file quotas with `showquota` before submission. Zarr creates a payload file per chunk plus chunk directories. Encrypted PDC creates a file per chunk, while BP5 aggregates. Budget space and inodes for a full case, retained output from failed jobs, and any concurrent runs. The largest matrix cases exceed two million payload files in Zarr and encrypted PDC. [NERSC quotas](https://docs.nersc.gov/filesystems/quotas/)

Run these commands from the experiment checkout on Perlmutter. Set `NERSC_ACCOUNT` to your allocation account. The job reserves eight exclusive CPU nodes and requests all usable node memory with `--mem=0`. The regular queue supports this allocation size. [NERSC queue limits](https://docs.nersc.gov/jobs/policy/) · [Slurm memory and exclusivity options](https://slurm.schedmd.com/sbatch.html)

```bash
showquota
mkdir -p "$PSCRATCH/dml-encryption-benchmarks"
export DML_BENCH_MANIFEST
DML_BENCH_MANIFEST=$(mktemp "$PSCRATCH/dml-encryption-benchmarks/calibration-8n-aes.XXXXXX")
python3 benchmarks/plan.py matrix --nodes 8 --size-gib 128 --suite aes-256-gcm \
  > "$DML_BENCH_MANIFEST"
JOB_ID=$(sbatch --parsable --job-name=dml-calibration --nodes=8 --ntasks-per-node=64 \
  --constraint=cpu --qos=regular --exclusive --mem=0 --licenses=scratch \
  --time=01:00:00 --account="$NERSC_ACCOUNT" --chdir="$PWD" --export=ALL \
  --output="$PSCRATCH/dml-encryption-benchmarks/slurm-%j.out" \
  --wrap='exec python3 benchmarks/run.py --profile perlmutter --write-only --manifest "$DML_BENCH_MANIFEST"')
printf '%s\n' "$JOB_ID"
```

The runner invokes `srun` for each case and assigns 63 writers per node. PDC also places one server rank on each node. BP5 uses synchronous writes, and Zarr uses one worker thread and one in-flight async operation per process for its single-chunk assignments.

For an optional benchmark-specific readback check, use `python3 benchmarks/plan.py pilot` to generate the nine-case 504 MiB manifest, submit the same CPU allocation, and omit `--write-only` in the launch command. Readback above 1 GiB requires `--allow-large-readback`. Use the small readback because BP5's random-access reader loads shared step metadata on every rank, even with its metadata thread count set to one.

After the job, check Slurm accounting for the allocation and its steps. `MaxRSS` is a per-task peak. Budget full elapsed time for setup, shutdown, validation, and cleanup. A passing 64-node PDC trial at about 2 TiB took 25:45 in Slurm, of which about 4:46 was write through shutdown. Its shutdown took 57 seconds and another trial failed at a 60-second shutdown threshold. The launcher defaults to 300 seconds per PDC close and server-exit wait for cases above 1 GiB. Set `PDC_CLOSE_TIMEOUT` in the job environment to override that value.

```bash
sacct -j "$JOB_ID" -P --format=JobID,JobName,State,ExitCode,Elapsed,AllocNodes,ReqMem,MaxRSS,MaxRSSNode,MaxRSSTask
```

Expand to plaintext and ChaCha20-Poly1305 at the same size after the AES calibration passes. Increase to nominal 256 and 512 GiB by holding the node count or per-node payload fixed one step at a time. Start with one case per allocation when testing a new scale and review per-case timing, validation, inode use, and Slurm accounting before scheduling repeats. Keep the eight-node 2 TiB matrix case held pending a dedicated PDC memory check. The earlier eight-node 512 GiB diagnostic reported CXI `fi_mr_enable -28` and Mercury `NA_NOMEM` during registration. Record those errors separately from host memory exhaustion.

## Schedule the Perlmutter matrix

`benchmarks/submit.py` defaults to a dry run. The default matrix has 114 ready ADIOS2 and Zarr write-only cases across all three suites. Use the existing `ew_enc` results as the PDC baseline, or add new PDC cases with `--all-libraries` or `--library pdc` and the PDC environment described above. The eight-node 2 TiB case stays held unless you pass `--include-held` after checking memory. `--aes-repeats 3` schedules three passes for AES-256-GCM and one each for plaintext and ChaCha20-Poly1305.

```bash
python3 benchmarks/submit.py --plan
python3 benchmarks/submit.py --plan --nodes 8 --size-gib 256 --size-gib 512 --max-jobs 6
```

The dry run lists each job's requested CPU node-hours and reports the sum for the selected wave. The default walltimes are 30 minutes at nominal 128 GiB, one hour at 256 and 512 GiB, two hours at 1 TiB, and four hours at 2 TiB. The largest individual request is 256 node-hours. The full default plan's 5,928 node-hours sum the walltime limits for all 114 cases. Actual charges use elapsed time and the QoS factor. Use `--time-minutes` for a shorter limit once you have measurements. The planner, launcher, and submitter support Python 3.6 and later. Zarr runs through its separately installed Python environment. [NERSC queues and charges](https://docs.nersc.gov/jobs/policy/)

With 366 CPU node-hours available, start with the nominal 128 GiB AES-256-GCM cases for ADIOS2 and Zarr at all four node counts. The eight jobs request 120 node-hours at the default regular QoS. Compare against the existing PDC measurements at the same sizes and node counts. After reviewing the wave and checking the remaining balance, add the plaintext and ChaCha20-Poly1305 controls at eight and 64 nodes. Those eight jobs request 144 more node-hours. Preview each wave, then replace `--plan` with `--submit` to queue it. To rerun PDC as well, set the PDC paths above and preview with `--all-libraries`. The full AES wave with PDC requests 180 node-hours.

```bash
python3 benchmarks/submit.py --plan --size-gib 128 \
  --suite aes-256-gcm --max-node-hours 120
python3 benchmarks/submit.py --plan --size-gib 128 --nodes 8 --nodes 64 \
  --suite plaintext --suite chacha20-poly1305 --max-node-hours 144
```

`--max-node-hours` counts requested walltime before QoS factors. Within the selected filters it takes jobs in plan order and stops before the next job would exceed the limit. Use the printed `--offset` with the same filters and repeat count for the next wave. A job at the starting offset that exceeds the cap produces an error before submission.

Set `NERSC_ACCOUNT` or pass `--account` to select the allocation. The eight-node 256 and 512 GiB plan has 12 cases. Submit the first six, check their results and accounting, then submit the second six. Both waves use the same filters and ordering, so `--offset 6` starts at sequence 7. Each wave requests 48 CPU node-hours with the default regular QoS.

```bash
python3 benchmarks/submit.py --submit --nodes 8 --size-gib 256 --size-gib 512 --max-jobs 6
python3 benchmarks/submit.py --plan --nodes 8 --size-gib 256 --size-gib 512 --offset 6 --max-jobs 6
python3 benchmarks/submit.py --submit --nodes 8 --size-gib 256 --size-gib 512 --offset 6 --max-jobs 6
```

Each job requests exclusive CPU nodes and all available node memory. The scheduler chains jobs with Slurm `afterany` dependencies so the next case starts after the previous job finishes, including after a failed case. This also serializes the runner's incremental ADIOS2 builds. To queue another wave while an earlier one is active, use `--after-job` with the last submitted job ID from the previous wave. The dependency controls when jobs can start. Slurm admission and allocation charges depend on the site's policies.

Each submission wave gets its own `matrix.*` directory under the results parent, which you can override with `--output`. It contains `plan.tsv`, `submission.tsv` with accepted job IDs, per-case manifests and Slurm logs, and the runner's `results/` directory. An `sbatch` error stops further submission. Earlier accepted jobs remain queued, and the failed attempt's Slurm output is saved. Check the receipts and Slurm queue before using `--offset` to resume from the first unsubmitted case.

## Outputs and retention

Results default to `$PSCRATCH/dml-encryption-benchmarks` on Perlmutter and `.setup/local/benchmarks` locally. Use `--output` to select another parent directory. Each run creates a fresh batch and case directory. The runner retains manifest rows, provenance, logs, and timing records. After successful write and validation, it removes the generated BP5 or Zarr directory and records the deletion time in `cleanup-seconds.txt`. For PDC, the helper removes `pdc_data` after its own checks pass. `--keep-data` retains the datasets for inspection. The runner uses a fresh key for each encrypted case and passes it to the matching readback. Keys are ephemeral, so retained encrypted data is useful for checking file layout and size.

A failure stops the batch and identifies the logs to inspect. Driver failures before cleanup retain available dataset files. PDC failures before the helper's cleanup retain its available dataset files. An interrupted or failed deletion can leave a partial dataset. If the PDC helper completes and launcher-side timing collection fails, the native helper may already have removed the dataset. Include retained failed data in quota checks before retrying.

## Summarize and plot the comparison

Pass each completed ADIOS2 and Zarr wave directory and the PDC summaries to the same analysis command. The example uses the repeat results and optional job audit in the sibling `../test` workspace. On Perlmutter, use the wave path printed as `Submission records`. You can also use an extracted copy of the wave or a results or batch directory. Repeat `--dml` and `--pdc-summary` for additional inputs. Omit `--dml` to prepare a PDC baseline while collecting the other measurements.

```bash
python3 benchmarks/summarize.py --dml /path/to/matrix.WAVE \
  --pdc-summary ../test/repeat-summary.tsv --pdc-review ../test/repeat-review.txt \
  --output-dir comparison
python3 benchmarks/plot_comparison.py comparison/comparison.tsv \
  --output-dir comparison/figures
```

The summary writes `comparison.tsv` with the throughput, trial count, and provenance for each timing series, `coverage.tsv` with the measured and missing cases, and `cases.tsv` with the job and validation inventory. The standalone PDC helper can generate further input TSVs from the original Perlmutter PDC results. [PDC summary guide](../../test/pdc_helper_scripts/ew-enc-benchmarks/README.md)

The plotter requires Matplotlib and writes SVG figures for the Perlmutter series. Strong-scaling panels hold the exact total payload fixed. Weak scaling follows the 31.9921875 GiB-per-node diagonal and shows throughput per node alongside seconds at median throughput. Whiskers show the observed range when multiple trials and range data exist. Missing measurements leave gaps. The default `write_step` figure shows PDC client write time and the entire MPI write step for ADIOS2 and Zarr, including their output checks. Use `--metric native_complete` for return from the ADIOS2 or Zarr close path, `--metric api_return` for call-return throughput, and `--metric write_to_shutdown` for the PDC server-shutdown endpoint.

To analyze a Perlmutter wave on another machine, archive its small manifests, receipts, and timings from the Perlmutter login node. Copy the resulting archive and extract it into a directory for that wave before running the summary with `--dml`. The depth limit reaches the per-case records inside the runner's result directories.

```bash
wave="$PSCRATCH/dml-encryption-benchmarks/matrix.REPLACE_ME"
archive="$PSCRATCH/dml-results-$(basename "$wave").tar.gz"
(
  set -o pipefail
  cd "$wave" && find . -maxdepth 4 -type f \( -name plan.tsv -o -name submission.tsv \
    -o -name case.jsonl -o -name case.json -o -name provenance.json \
    -o -name status.txt -o -name timings.tsv -o -name cleanup-seconds.txt \) -print0 |
    tar --null -T - -czf "$archive"
)
```

## Timing fields

ADIOS2 and Zarr measure elapsed time within each writer and report the maximum across ranks. The clock starts after each writer prepares its payload and the MPI ranks synchronize. The launcher separately reports elapsed time for the entire MPI steps.

| Timing | Meaning |
| --- | --- |
| `api_return` | Final deferred BP5 `Put` or final Zarr chunk assignment returns. Earlier ADIOS2 windows may include a collective `PerformDataWrite`. The default window is 256 chunks. Set `DML_BENCH_ADIOS2_WINDOW` to calibrate buffer use. |
| `native_complete` | BP5 finishes `EndStep` and `Close`, or Zarr finishes its assignments and `LocalStore.close()`. |
| `readback` | A separate reader reads and compares the data. This phase is outside the write timers. |
| `write_step`, `read_step` | Wall-clock duration of each MPI invocation, including launcher overhead. |
| `pdc_*` | The existing PDC helper's phase timings. `pdc_write` includes the whole client step, while `pdc_shutdown` includes Slurm server shutdown. For a pilot with readback, shutdown is measured after that readback. `pdc_case_step` covers the entire helper invocation, including startup, placement validation, and any cleanup. |

Zarr closing its store adds no filesystem flush. The pilot verifies the data through a separate reader. Filesystem durability still needs a separate measurement.

### PDC initial-call timing

The stock PDC helper supplies client-step and shutdown timing. To capture `api_return`, check out the baseline PDC revision `3e771dde` in a separate source tree, then apply the optional patch:

```bash
patch="$PWD/benchmarks/pdc/ew-enc-api-return.patch"
git -C "$PDC_SRC" apply --check "$patch"
git -C "$PDC_SRC" apply "$patch"
cmake --build "$PDC_SRC/build" --target ew_enc --parallel 4
```

Point `PDC_BIN_DIR` at that build. The patch measures through the final `PDCregion_transfer_start`, including waits from earlier transfer batches. The runner imports the emitted line from the write log when present. It records the PDC executable hashes, uses the pinned project build of `enc_wrapper`, and prefers adjacent PDC shared libraries from the resolved `pdc_server` path when available.

For a later write-only Slurm run, filter the matrix to the allocation's node count and select `--write-only`. PDC then emits `pdc_write_to_shutdown`, which includes write launcher overhead and shutdown without an intervening read. The local PDC helper supports readback only.

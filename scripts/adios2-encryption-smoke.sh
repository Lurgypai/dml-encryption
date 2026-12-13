#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"
setup_init adios2-encryption "$@"

if [[ $setup_profile == perlmutter && -z ${SLURM_JOB_ID:-} ]]; then
    setup_error 'Request a Perlmutter CPU allocation before launching the smoke test.'
fi
dml_select_mpi || setup_error "No MPI launcher or compiler wrappers for $setup_profile."
setup_require cmake openssl "${PYTHON:-python3}"
mpi_ranks=${DML_MPI_RANKS:-2}
[[ $mpi_ranks =~ ^([2-9]|[1-9][0-9]+)$ ]] || setup_error 'DML_MPI_RANKS must be an integer of at least 2.'
build_dir=$setup_build_dir
wrapper_prefix=${DML_ENC_WRAPPER_PREFIX:-$ENCWRAPPER_ROOT_DIR}
wrapper_prefix=$(cd -- "$wrapper_prefix" && pwd -P) || setup_error 'Build enc_wrapper first.'
for wrapper_lib in "$wrapper_prefix/lib64" "$wrapper_prefix/lib"; do
    if [[ -d $wrapper_lib ]]; then
        export LD_LIBRARY_PATH="$wrapper_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
done

cmake -S "$script_dir/../adios2-encryption" -B "$build_dir" \
    -DCMAKE_BUILD_TYPE=Release -DADIOS2_ROOT="$ADIOS2_ROOT" \
    -Denc_wrapper_DIR="$wrapper_prefix/cmake" \
    -DCMAKE_C_COMPILER="$DML_MPICC" -DCMAKE_CXX_COMPILER="$DML_MPICXX"
cmake --build "$build_dir" --parallel "$setup_jobs"

export ADIOS2_PLUGIN_PATH="$build_dir${ADIOS2_PLUGIN_PATH:+:$ADIOS2_PLUGIN_PATH}"
smoke="$build_dir/adios2_encryption_smoke"
launcher=("$DML_MPIEXEC" -n "$mpi_ranks")
run_dir=$(mktemp -d -- "$build_dir/run.XXXXXX")
printf 'BP5 test fixtures and logs: %s\n' "$run_dir"

run_mpi() {
    local log=$1
    shift
    if ! "${launcher[@]}" "$smoke" "$@" </dev/null >"$run_dir/$log.log" 2>&1; then
        cat -- "$run_dir/$log.log" >&2
        setup_error "Smoke test failed: $log"
    fi
}

# Ignore any caller key and compatibility setting. Use per-case ephemeral test
# keys, passed through the environment and excluded from command lines and logs.
unset DML_ENC_KEY DML_ENC_COMPAT_SUITE
run_mpi plaintext-write write "$run_dir/plaintext.bp" none plaintext
run_mpi plaintext-read read "$run_dir/plaintext.bp"
printf 'PASS plaintext full and partial readback\n'

available=$("$smoke" available)
[[ -n $available ]] || setup_error 'enc_wrapper has no usable encryption suites.'
while read -r backend suite kind; do
    label="$backend-$suite"
    dataset="$run_dir/$label.bp"
    DML_ENC_KEY=$(openssl rand -hex 32)
    export DML_ENC_KEY
    if [[ $kind == compat ]]; then
        export DML_ENC_COMPAT_SUITE="$suite"
    fi
    run_mpi "$label-write" write "$dataset" "$backend" "$suite"
    run_mpi "$label-read" read "$dataset"
    printf 'PASS %s full and partial readback\n' "$label"

    if [[ $kind == compat ]]; then
        unset DML_ENC_COMPAT_SUITE
        run_mpi "$label-opt-in" read "$dataset" 'compatibility mode requires'
        printf 'PASS %s rejects reads without compatibility opt-in\n' "$label"
    else
        (unset DML_ENC_KEY; run_mpi "$label-missing-key" read "$dataset" 'DML_ENC_KEY is required')
        (DML_ENC_KEY=$(openssl rand -hex 32); run_mpi "$label-wrong-key" read "$dataset" \
            'authentication failed')

        # Change a ciphertext byte in a copy of our own smoke-test output. Leave
        # the BP5 metadata, plugin header, nonce, and tag intact.
        tampered="$run_dir/$label-tampered.bp"
        cp -R -- "$dataset" "$tampered"
        "${PYTHON:-python3}" - "$tampered" <<'PY'
from pathlib import Path
import sys

for path in sorted(Path(sys.argv[1]).glob("data.*")):
    data = bytearray(path.read_bytes())
    header = data.find(b"DMLE\x02")
    if header >= 0:
        data[header + 7 + 12] ^= 1  # Version 2 header plus the AEAD nonce.
        path.write_bytes(data)
        break
else:
    raise SystemExit("No encrypted BP5 payload was found for the tamper test")
PY
        run_mpi "$label-tampered" read "$tampered" 'authentication failed'
        printf 'PASS %s rejects missing keys, wrong keys, and modified ciphertext\n' "$label"
    fi
    unset DML_ENC_KEY
done <<< "$available"

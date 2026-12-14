#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"

install_only=false
if [[ ${1:-} == --install-only ]]; then
    install_only=true
    shift
fi
if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    printf 'Usage: %s [--install-only] [--profile local|perlmutter] [--clean]\n' "$0"
    exit 0
fi
setup_init zarr-encryption "$@"

package_dir="$script_dir/../zarr-encryption"
python=$DML_ZARR_PYTHON
[[ -x $python ]] || setup_error 'Set up Zarr before running the encryption smoke tests.'

install_codec() (
    local stage
    local -a build_flags=()
    stage=$(mktemp -d -- "$setup_build_dir/package.XXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    cp -- "$package_dir/pyproject.toml" "$package_dir/README.md" "$stage/"
    cp -R -- "$package_dir/src" "$stage/"
    if "$python" -c 'import setuptools, wheel; from packaging.version import Version; assert Version(setuptools.__version__) >= Version("64")' 2>/dev/null; then
        build_flags+=(--no-build-isolation)
    fi
    PIP_CACHE_DIR="$DML_SETUP_ROOT/$setup_profile/pip-cache" \
        "$python" -m pip install --no-deps --force-reinstall "${build_flags[@]}" "$stage"
)

if "$install_only"; then
    install_codec
    exit 0
elif [[ $setup_profile == local ]]; then
    install_codec
elif [[ -z ${SLURM_JOB_ID:-} ]]; then
    setup_error 'Request a Perlmutter CPU allocation before launching the smoke test.'
fi

"$python" -c 'from zarr.registry import get_codec_class; get_codec_class("dml.enc-wrapper")' || \
    setup_error 'Install the codec using --install-only with the selected profile.'
dml_select_mpi || setup_error "No MPI launcher for $setup_profile."
setup_require openssl
mpi_ranks=${DML_MPI_RANKS:-2}
[[ $mpi_ranks =~ ^([2-9]|[1-9][0-9]+)$ ]] || setup_error 'DML_MPI_RANKS must be at least 2.'

smoke="$package_dir/smoke.py"
launcher=("$DML_MPIEXEC" -n "$mpi_ranks")
run_dir=$(mktemp -d -- "$setup_build_dir/run.XXXXXX")
printf 'Zarr test fixtures and logs: %s\n' "$run_dir"

run_mpi() {
    local log=$1
    shift
    if ! "${launcher[@]}" "$python" -m mpi4py "$smoke" "$@" </dev/null >"$run_dir/$log.log" 2>&1; then
        cat -- "$run_dir/$log.log" >&2
        setup_error "Zarr smoke test failed: $log"
    fi
}

unset DML_ENC_KEY
for suite in plaintext aes-256-gcm chacha20-poly1305; do
    dataset="$run_dir/$suite.zarr"
    if [[ $suite != plaintext ]]; then
        DML_ENC_KEY=$(openssl rand -hex 32)
        export DML_ENC_KEY
    fi
    run_mpi "$suite-write" write "$dataset" "$suite"
    run_mpi "$suite-read" read "$dataset"
    printf 'PASS %s full and partial readback\n' "$suite"

    if [[ $suite != plaintext ]]; then
        (unset DML_ENC_KEY; run_mpi "$suite-missing-key" read "$dataset" \
            --expect-error 'DML_ENC_KEY is required')
        (DML_ENC_KEY=$(openssl rand -hex 32); run_mpi "$suite-wrong-key" read "$dataset" \
            --expect-error 'authentication failed')

        tampered="$run_dir/$suite-tampered.zarr"
        cp -R -- "$dataset" "$tampered"
        "$python" "$smoke" tamper "$tampered"
        run_mpi "$suite-tampered" read "$tampered" --expect-error 'authentication failed'
        printf 'PASS %s rejects missing keys, wrong keys, and modified ciphertext\n' "$suite"
    fi
    unset DML_ENC_KEY
done

#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"
setup_init zarr "$@"

python=${PYTHON:-python3}
setup_require "$python"
"$python" -c 'import ensurepip, sys, venv; sys.exit(sys.version_info < (3, 12))' || \
    setup_error "Zarr-Python 3.4.2 requires Python 3.12 or newer with venv and pip. Set PYTHON to a compatible interpreter."
setup_mpi

venv_python="$setup_install_dir/bin/python"
if [[ ! -f $setup_install_dir/pyvenv.cfg || ! -x $venv_python ]] || \
    ! "$venv_python" -m pip --version >/dev/null; then
    "$python" -m venv --system-site-packages "$setup_install_dir"
fi
base_python='import os, sys; print(os.path.realpath(sys._base_executable))'
[[ $("$venv_python" -c "$base_python") == "$("$python" -c "$base_python")" ]] || \
    setup_error 'The existing Zarr environment uses a different Python. Re-run with --clean.'

zarr_version=3.4.2
mpi4py_version=4.1.2
export PIP_CACHE_DIR="$DML_SETUP_ROOT/$setup_profile/pip-cache"
"$venv_python" -m pip install "zarr==$zarr_version"

# Reuse mpi4py when it matches the selected C MPI library.
python_mpi_version='from mpi4py import MPI; print(MPI.Get_library_version())'
if [[ $(MPI4PY_RC_INITIALIZE=0 "$venv_python" -c "$python_mpi_version" 2>/dev/null) != "$setup_mpi_version" ]]; then
    mpi4py_compiler="$DML_MPICC"
    if [[ $setup_profile == perlmutter ]]; then
        mpi4py_compiler+=" -shared"
    fi
    MPI4PY_BUILD_MPICC="$mpi4py_compiler" MPI4PY_BUILD_MPILD="$mpi4py_compiler" \
        "$venv_python" -m pip install --ignore-installed --no-binary=mpi4py --no-cache-dir "mpi4py==$mpi4py_version"
fi
[[ $(MPI4PY_RC_INITIALIZE=0 "$venv_python" -c "$python_mpi_version") == "$setup_mpi_version" ]] || \
    setup_error 'mpi4py and the selected C MPI compiler loaded different MPI libraries.'
"$venv_python" -c 'import zarr; print(f"Zarr-Python {zarr.__version__} ready")'
printf 'Use the Zarr Python interpreter at %s\n' "$venv_python"

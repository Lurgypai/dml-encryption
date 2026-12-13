# Source after setup to load the local runtime environment.

DML_SETUP_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)/.setup
DML_SOURCE_ROOT="$DML_SETUP_ROOT/sources"
DML_BUILD_ROOT="$DML_SETUP_ROOT/local/build"
DML_INSTALL_ROOT="$DML_SETUP_ROOT/local/install"
DML_DEPENDENCY_ROOT="$DML_SETUP_ROOT/local/dependencies"
export ADIOS2_ROOT="$DML_INSTALL_ROOT/adios2"
export ENCWRAPPER_ROOT_DIR="$DML_INSTALL_ROOT/enc-wrapper"
export DML_ZARR_PYTHON="$DML_INSTALL_ROOT/zarr/bin/python"

dml_prepend_path() {
    local name=$1 directory=$2 current=${!1:-}
    if [[ -d $directory && :$current: != *":$directory:"* ]]; then
        export "$name=$directory${current:+:$current}"
    fi
}

dml_select_mpi() {
    local mpicc=${MPICC:-mpicc} mpicxx=${MPICXX:-mpicxx} mpiexec=${MPIEXEC:-mpiexec}
    local prefix="$DML_DEPENDENCY_ROOT/mpich"
    if [[ -z ${MPICC:-}${MPICXX:-}${MPIEXEC:-} && -f $prefix/.complete ]]; then
        mpicc="$prefix/bin/mpicc"
        mpicxx="$prefix/bin/mpicxx"
        mpiexec="$prefix/bin/mpiexec"
    fi
    DML_MPICC=$(command -v -- "$mpicc") && DML_MPICXX=$(command -v -- "$mpicxx") && \
        DML_MPIEXEC=$(command -v -- "$mpiexec") || return 1
    if [[ $DML_MPICC == "$prefix/bin/mpicc" ]]; then
        dml_prepend_path PATH "$prefix/bin"
        dml_prepend_path LD_LIBRARY_PATH "$prefix/lib"
        dml_prepend_path LD_LIBRARY_PATH "$prefix/lib64"
    fi
    export DML_MPICC DML_MPICXX DML_MPIEXEC
}

for _dml_prefix in "$DML_DEPENDENCY_ROOT/gpg-error" "$DML_DEPENDENCY_ROOT/gcrypt" \
    "$ENCWRAPPER_ROOT_DIR" "$ADIOS2_ROOT"; do
    if [[ $_dml_prefix == "$DML_DEPENDENCY_ROOT/"* && ! -f $_dml_prefix/.complete ]]; then
        continue
    fi
    dml_prepend_path PATH "$_dml_prefix/bin"
    dml_prepend_path LD_LIBRARY_PATH "$_dml_prefix/lib"
    dml_prepend_path LD_LIBRARY_PATH "$_dml_prefix/lib64"
    dml_prepend_path CMAKE_PREFIX_PATH "$_dml_prefix"
done
unset _dml_prefix
dml_select_mpi || true

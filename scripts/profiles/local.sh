# Source after setup to load the local runtime environment.

source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh" || return 1
dml_profile_paths local || return 1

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

unset DML_MPICC DML_MPICXX DML_MPIEXEC
dml_select_mpi || true

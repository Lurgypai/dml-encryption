# Source in a Perlmutter login shell or Slurm job to load the CPU environment.

dml_perlmutter_cmake_supported() {
    local version
    version=$(cmake --version 2>/dev/null) || return 1
    [[ $version =~ ^cmake\ version\ ([0-9]+)\.([0-9]+) ]] && \
        (( BASH_REMATCH[1] > 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] >= 20) ))
}

dml_perlmutter_modules() {
    if ! type module >/dev/null 2>&1; then
        if [[ -n ${LMOD_DIR:-} && -r $LMOD_DIR/../init/bash ]]; then
            source "$LMOD_DIR/../init/bash" || return 1
        elif [[ -r /etc/profile.d/lmod.sh ]]; then
            source /etc/profile.d/lmod.sh || return 1
        fi
    fi
    if ! type module >/dev/null 2>&1; then
        printf '%s\n' 'ERROR: Perlmutter requires Lmod. Start a Perlmutter login shell and retry.' >&2
        return 1
    fi
    module load cpu PrgEnv-gnu cray-mpich || return 1

    if ! dml_perlmutter_cmake_supported; then
        module load cmake || return 1
        if ! dml_perlmutter_cmake_supported; then
            printf '%s\n' 'ERROR: Load a Perlmutter CMake module with version 3.20 or newer.' >&2
            return 1
        fi
    fi
    if [[ -z ${PYTHON:-} ]] && \
        ! python3 -c 'import ensurepip, sys, venv; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
        module load python || return 1
    fi
}

dml_select_mpi() {
    DML_MPICC=$(command -v cc) && DML_MPICXX=$(command -v CC) && \
        DML_MPIEXEC=$(command -v srun) || return 1
    export DML_MPICC DML_MPICXX DML_MPIEXEC
}

dml_perlmutter_modules || return 1
export CRAYPE_LINK_TYPE=dynamic MPICH_GPU_SUPPORT_ENABLED=0
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh" || return 1
dml_profile_paths perlmutter || return 1
unset DML_MPICC DML_MPICXX DML_MPIEXEC
if ! dml_select_mpi; then
    printf '%s\n' 'ERROR: Perlmutter requires Cray cc, Cray CC, and Slurm srun.' >&2
    return 1
fi

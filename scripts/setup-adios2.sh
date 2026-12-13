#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"
setup_init adios2 "$@"
setup_require cmake
setup_mpi

mpi_toolchain="$setup_build_dir/mpi-toolchain"
mpi_settings=$(printf '%s\n' "$DML_MPICC" "$DML_MPICXX" "$DML_MPIEXEC" \
    "$(readlink -f -- "$DML_MPICC" "$DML_MPICXX" "$DML_MPIEXEC")" "$setup_mpi_version")
if [[ -f $mpi_toolchain && $(< "$mpi_toolchain") != "$mpi_settings" ]]; then
    setup_error 'The MPI toolchain changed. Re-run ADIOS2 setup with --clean.'
fi
printf '%s\n' "$mpi_settings" > "$mpi_toolchain"

version=2.13.0
revision=ea77f928be9c685a301789e0f40e38e4bfc85509
source_dir="$DML_SOURCE_ROOT/adios2-$version"
setup_checkout https://github.com/ornladios/ADIOS2.git "refs/tags/v$version" "$revision" "$source_dir"

# Keep BP file I/O and the Plugin Operator. Disable optional engines,
# compression backends, and language bindings outside this experiment.
disabled_features=(
    AWSSDK BigWhoop Blosc2 BZip2 CURL Caliper Campaign Catalyst CUDA DAOS
    HDF5 Kokkos LIBPRESSIO MGARD MGARD_MDR OpenSSL PNG PRODM Python Fortran
    SST SZ SZ3 Sodium UCX XRootD ZFP
)
cmake_options=()
for feature in "${disabled_features[@]}"; do
    cmake_options+=("-DADIOS2_USE_$feature=OFF")
done
# FindMPI detects MPI built into Perlmutter's Cray C and C++ wrappers.
if [[ $setup_profile == local ]]; then
    cmake_options+=("-DMPI_C_COMPILER=$DML_MPICC" "-DMPI_CXX_COMPILER=$DML_MPICXX")
fi

cmake -S "$script_dir/cmake/adios2-dependencies" -B "$setup_build_dir/dependencies"
cmake -S "$source_dir" -B "$setup_build_dir" \
    -C "$setup_build_dir/dependencies/adios2-dependencies.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$setup_install_dir" \
    -DBUILD_SHARED_LIBS=ON -DBUILD_TESTING=OFF -DADIOS2_BUILD_EXAMPLES=OFF \
    -DADIOS2_USE_MPI=ON -DMPIEXEC_EXECUTABLE="$DML_MPIEXEC" \
    "${cmake_options[@]}"
cmake --build "$setup_build_dir" --parallel "$setup_jobs"
cmake --install "$setup_build_dir"
printf 'ADIOS2 %s installed at %s\n' "$version" "$setup_install_dir"

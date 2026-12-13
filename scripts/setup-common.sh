# Shared setup functions. Source from the setup entry points.

setup_error() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

setup_parse_args() {
    setup_profile=local
    setup_clean=false
    setup_jobs=${DML_JOBS:-}
    while (($#)); do
        case $1 in
            --profile) setup_profile=${2:?--profile requires a value}; shift 2 ;;
            --jobs) setup_jobs=${2:?--jobs requires a value}; shift 2 ;;
            --clean) setup_clean=true; shift ;;
            --help|-h)
                printf 'Usage: %s [--profile local|perlmutter] [--jobs N] [--clean]\n' "$0"
                printf 'Reuse the build by default. --clean recreates the selected build and install only.\n'
                exit 0
                ;;
            *) setup_error "Unknown option $1. See --help." ;;
        esac
    done
    case "$setup_profile" in
        local) setup_jobs=${setup_jobs:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || printf '1')} ;;
        perlmutter) setup_jobs=${setup_jobs:-8} ;;
        *) setup_error "Unknown setup profile: $setup_profile. Use local or perlmutter." ;;
    esac
    [[ $setup_jobs =~ ^[1-9][0-9]*$ ]] || setup_error "Build jobs must be a positive integer."
}

setup_require() {
    local tool
    for tool in "$@"; do
        command -v -- "$tool" >/dev/null || setup_error "Required command not found: $tool"
    done
}

setup_init() {
    local component=$1 directory
    shift
    setup_parse_args "$@"
    source "$script_dir/profiles/$setup_profile.sh" || setup_error "Could not load the $setup_profile profile."
    if [[ $setup_profile == perlmutter ]]; then
        export CC="$DML_MPICC" CXX="$DML_MPICXX"
    fi

    for directory in "$DML_SETUP_ROOT" "$DML_SETUP_ROOT/$setup_profile" \
        "$DML_SOURCE_ROOT" "$DML_BUILD_ROOT" "$DML_INSTALL_ROOT" "$DML_DEPENDENCY_ROOT"; do
        [[ ! -L $directory ]] || setup_error "Setup directory is a symbolic link: $directory"
        mkdir -p -- "$directory"
    done

    # Components share sources and MPI, so serialize setup writers.
    setup_require flock
    exec 9>"$DML_SETUP_ROOT/setup.lock"
    flock -x 9 || setup_error "Cannot lock $DML_SETUP_ROOT/setup.lock. Use a checkout on a filesystem that supports flock."

    if [[ -z ${TMPDIR:-} ]]; then
        export TMPDIR="$DML_SETUP_ROOT/$setup_profile/tmp"
        mkdir -p -- "$TMPDIR"
    fi
    [[ -d $TMPDIR && -w $TMPDIR ]] || setup_error "TMPDIR must be a writable directory: $TMPDIR"

    setup_build_dir="$DML_BUILD_ROOT/$component"
    setup_install_dir="$DML_INSTALL_ROOT/$component"
    if "$setup_clean"; then
        rm -rf -- "$setup_build_dir" "$setup_install_dir"
    fi
    [[ ! -L $setup_build_dir && ! -L $setup_install_dir ]] || \
        setup_error "Build and install directories must not be symbolic links."
    mkdir -p -- "$setup_build_dir"
}

setup_checkout() (
    local url=$1 ref=$2 commit=$3 directory=$4 checkout
    setup_require git
    if [[ ! -e $directory ]]; then
        checkout=$(mktemp -d "$DML_SOURCE_ROOT/.checkout.XXXXXX")
        trap 'rm -rf -- "$checkout"' EXIT
        git -C "$checkout" init --quiet
        git -C "$checkout" remote add origin "$url"
        git -C "$checkout" fetch --depth=1 origin "$ref"
        git -C "$checkout" checkout --detach FETCH_HEAD
        [[ $(git -C "$checkout" rev-parse HEAD) == "$commit" ]] || setup_error "Unexpected revision for $ref."
        mv -- "$checkout" "$directory"
    fi
    [[ $(git -C "$directory" rev-parse HEAD) == "$commit" ]] || setup_error "Expected $commit in $directory."
    [[ -z $(git -C "$directory" status --porcelain --untracked-files=all) ]] || \
        setup_error "Local source checkout has changes: $directory"
)

setup_autotools_dependency() (
    local url=$1 release=$2 prefix=$3
    shift 3
    local source_dir="$DML_SOURCE_ROOT/$release" build_dir="$DML_BUILD_ROOT/$release" download
    setup_require make
    if [[ ! -x $source_dir/configure ]]; then
        setup_require curl tar
        download=$(mktemp -d "$DML_SOURCE_ROOT/.download.XXXXXX")
        trap 'rm -rf -- "$download"' EXIT
        curl --fail --location --retry 2 --output "$download/archive" "$url"
        tar -xf "$download/archive" -C "$download"
        [[ -x $download/$release/configure ]] || setup_error "Archive lacks $release/configure."
        mv -- "$download/$release" "$source_dir"
    fi
    mkdir -p -- "$build_dir"
    cd -- "$build_dir"
    "$source_dir/configure" --prefix="$prefix" "$@"
    make -j "$setup_jobs"
    make install
)

setup_mpi() {
    if ! dml_select_mpi || ! setup_probe_mpi; then
        if [[ $setup_profile == perlmutter ]]; then
            setup_error "Cray MPI probe failed. Check the Perlmutter modules above. If a login node cannot run the probe, retry in a CPU allocation."
        fi
        if [[ -n ${MPICC:-}${MPICXX:-}${MPIEXEC:-} ]]; then
            setup_error "The requested MPI toolchain needs matching MPICC, MPICXX, and MPIEXEC commands."
        fi
        local version=5.0.2 marker="$DML_DEPENDENCY_ROOT/mpich/.complete"
        setup_autotools_dependency "https://www.mpich.org/static/downloads/$version/mpich-$version.tar.gz" \
            "mpich-$version" "$DML_DEPENDENCY_ROOT/mpich" --disable-fortran --with-device=ch3:sock
        touch -- "$marker"
        if ! dml_select_mpi || ! setup_probe_mpi; then
            rm -f -- "$marker"
            setup_error "Could not use the locally installed MPICH toolchain."
        fi
    fi
    printf 'Using MPI compiler wrappers %s and %s, launcher %s\n' "$DML_MPICC" "$DML_MPICXX" "$DML_MPIEXEC"
}

# Get_library_version can be queried without initializing MPI or launching ranks.
setup_probe_mpi() {
    local version_source="$setup_build_dir/mpi-version.c" cxx_mpi_version
    cat > "$version_source" <<'EOF' || return 1
#include <mpi.h>
#include <stdio.h>

int main(void)
{
    char version[MPI_MAX_LIBRARY_VERSION_STRING];
    int length;
    if (MPI_Get_library_version(version, &length) != MPI_SUCCESS)
        return 1;
    return fwrite(version, 1, length, stdout) != (size_t)length;
}
EOF
    "$DML_MPICC" "$version_source" -o "$setup_build_dir/mpi-version-c" || return 1
    "$DML_MPICXX" -x c++ "$version_source" -o "$setup_build_dir/mpi-version-cxx" || return 1
    setup_mpi_version=$("$setup_build_dir/mpi-version-c") || return 1
    cxx_mpi_version=$("$setup_build_dir/mpi-version-cxx") || return 1
    [[ -n $setup_mpi_version && $setup_mpi_version == "$cxx_mpi_version" ]]
}

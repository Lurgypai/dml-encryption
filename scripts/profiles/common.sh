# Shared runtime paths for the setup profiles.

dml_prepend_path() {
    local name=$1 directory=$2 current=${!1:-}
    if [[ -d $directory && :$current: != *":$directory:"* ]]; then
        export "$name=$directory${current:+:$current}"
    fi
}

dml_profile_paths() {
    local profile=$1 other_profile=local name directory prefix
    local IFS=:
    local -a entries remaining
    DML_SETUP_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P) || return 1
    DML_SETUP_ROOT+=/.setup
    DML_SOURCE_ROOT="$DML_SETUP_ROOT/sources"
    DML_BUILD_ROOT="$DML_SETUP_ROOT/$profile/build"
    DML_INSTALL_ROOT="$DML_SETUP_ROOT/$profile/install"
    DML_DEPENDENCY_ROOT="$DML_SETUP_ROOT/$profile/dependencies"
    export ADIOS2_ROOT="$DML_INSTALL_ROOT/adios2"
    export ENCWRAPPER_ROOT_DIR="$DML_INSTALL_ROOT/enc-wrapper"
    export DML_ZARR_PYTHON="$DML_INSTALL_ROOT/zarr/bin/python"

    # Drop generated paths from the other profile if both were sourced in one shell.
    if [[ $profile == local ]]; then
        other_profile=perlmutter
    fi
    for name in PATH LD_LIBRARY_PATH CMAKE_PREFIX_PATH PKG_CONFIG_PATH; do
        [[ :${!name:-}: == *":$DML_SETUP_ROOT/$other_profile/"* ]] || continue
        read -r -a entries <<< "${!name}"
        remaining=()
        for directory in "${entries[@]}"; do
            [[ $directory == "$DML_SETUP_ROOT/$other_profile/"* ]] || remaining+=("$directory")
        done
        export "$name=${remaining[*]}"
    done

    for prefix in "$DML_DEPENDENCY_ROOT/gpg-error" "$DML_DEPENDENCY_ROOT/gcrypt" \
        "$ENCWRAPPER_ROOT_DIR" "$ADIOS2_ROOT"; do
        if [[ $prefix == "$DML_DEPENDENCY_ROOT/"* && ! -f $prefix/.complete ]]; then
            continue
        fi
        dml_prepend_path PATH "$prefix/bin"
        dml_prepend_path LD_LIBRARY_PATH "$prefix/lib"
        dml_prepend_path LD_LIBRARY_PATH "$prefix/lib64"
        dml_prepend_path CMAKE_PREFIX_PATH "$prefix"
    done
}

#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"
setup_parse_args "$@"

for library in enc-wrapper adios2 zarr; do
    "$script_dir/setup-$library.sh" "$@"
done

printf '\nSetup complete for %s. Load the runtime environment with:\n  source %q\n' \
    "$setup_profile" "$script_dir/profiles/$setup_profile.sh"

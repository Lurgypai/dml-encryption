#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$script_dir/setup-common.sh"
setup_init enc-wrapper "$@"
setup_require cmake pkg-config

for prefix in "$DML_DEPENDENCY_ROOT/gpg-error" "$DML_DEPENDENCY_ROOT/gcrypt"; do
    if [[ -f $prefix/.complete ]]; then
        dml_prepend_path PKG_CONFIG_PATH "$prefix/lib/pkgconfig"
    fi
done

# Use the PDC fallback versions if compatible system development packages
# are unavailable. Libgcrypt 1.11.2 requires libgpg-error 1.49 or later.
if ! pkg-config --exists 'libgcrypt >= 1.8' gpg-error; then
    if ! pkg-config --exists 'gpg-error >= 1.49'; then
        gpg_error_version=1.56
        gpg_error_prefix="$DML_DEPENDENCY_ROOT/gpg-error"
        setup_autotools_dependency \
            "https://www.gnupg.org/ftp/gcrypt/libgpg-error/libgpg-error-$gpg_error_version.tar.bz2" \
            "libgpg-error-$gpg_error_version" "$gpg_error_prefix" --enable-install-gpg-error-config
        touch -- "$gpg_error_prefix/.complete"
        dml_prepend_path PATH "$gpg_error_prefix/bin"
        dml_prepend_path PKG_CONFIG_PATH "$gpg_error_prefix/lib/pkgconfig"
    fi
    if ! pkg-config --exists 'libgcrypt >= 1.8'; then
        gcrypt_version=1.11.2
        gcrypt_prefix="$DML_DEPENDENCY_ROOT/gcrypt"
        setup_autotools_dependency \
            "https://www.gnupg.org/ftp/gcrypt/libgcrypt/libgcrypt-$gcrypt_version.tar.bz2" \
            "libgcrypt-$gcrypt_version" "$gcrypt_prefix" \
            "--with-libgpg-error-prefix=$(pkg-config --variable=prefix gpg-error)"
        touch -- "$gcrypt_prefix/.complete"
        dml_prepend_path PKG_CONFIG_PATH "$gcrypt_prefix/lib/pkgconfig"
    fi
fi

revision=388a5bed1e3bd499231ef2a150c6a5d32b5ff738
source_dir="$DML_SOURCE_ROOT/enc-wrapper-$revision"
setup_checkout https://github.com/Lurgypai/enc_wrapper.git "$revision" "$revision" "$source_dir"

gcrypt_prefix=$(pkg-config --variable=prefix libgcrypt)
gpg_error_prefix=$(pkg-config --variable=prefix gpg-error)
printf 'Using libgcrypt %s and libgpg-error %s\n' \
    "$(pkg-config --modversion libgcrypt)" "$(pkg-config --modversion gpg-error)"
cmake -S "$script_dir/cmake/crypto-dependencies" -B "$setup_build_dir/dependencies"
GCRYPT_ROOT_DIR="$gcrypt_prefix" GPG_ERROR_ROOT_DIR="$gpg_error_prefix" \
    cmake -S "$source_dir/wrapper" -B "$setup_build_dir" \
    -C "$setup_build_dir/dependencies/crypto-dependencies.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$setup_install_dir" \
    -DCMAKE_PREFIX_PATH="$gcrypt_prefix;$gpg_error_prefix" \
    -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
    -DENC_WRAPPER_ENABLE_GCRYPT=ON -DENC_WRAPPER_ENABLE_NETTLE=OFF
cmake --build "$setup_build_dir" --parallel "$setup_jobs"
cmake --install "$setup_build_dir"
printf 'enc_wrapper %s installed at %s\n' "$revision" "$setup_install_dir"

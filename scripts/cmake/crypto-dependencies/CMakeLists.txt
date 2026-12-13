cmake_minimum_required(VERSION 3.20)
project(DmlCryptoDependencies LANGUAGES C)

# Prefer the packages selected by pkg-config, including when a locally
# built libgcrypt replaces an older system installation.
find_package(PkgConfig REQUIRED)
pkg_check_modules(GCRYPT REQUIRED libgcrypt>=1.8)
pkg_check_modules(GPG_ERROR REQUIRED gpg-error)

foreach(package IN ITEMS GCRYPT GPG_ERROR)
  unset(${package}_INCLUDE_DIR CACHE)
  unset(${package}_LIBRARY CACHE)
endforeach()
find_path(GCRYPT_INCLUDE_DIR gcrypt.h
  PATHS "${GCRYPT_INCLUDEDIR}" ${GCRYPT_INCLUDE_DIRS}
  PATH_SUFFIXES "${CMAKE_LIBRARY_ARCHITECTURE}" NO_DEFAULT_PATH REQUIRED)
find_path(GPG_ERROR_INCLUDE_DIR gpg-error.h
  PATHS "${GPG_ERROR_INCLUDEDIR}" ${GPG_ERROR_INCLUDE_DIRS}
  PATH_SUFFIXES "${CMAKE_LIBRARY_ARCHITECTURE}" NO_DEFAULT_PATH REQUIRED)
find_library(GCRYPT_LIBRARY gcrypt
  PATHS "${GCRYPT_LIBDIR}" ${GCRYPT_LIBRARY_DIRS} NO_DEFAULT_PATH REQUIRED)
find_library(GPG_ERROR_LIBRARY gpg-error
  PATHS "${GPG_ERROR_LIBDIR}" ${GPG_ERROR_LIBRARY_DIRS} NO_DEFAULT_PATH REQUIRED)

file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/crypto-dependencies.cmake" CONTENT [=[
set(GCRYPT_INCLUDE_DIR "@GCRYPT_INCLUDE_DIR@" CACHE PATH "libgcrypt include directory" FORCE)
set(GCRYPT_LIBRARY "@GCRYPT_LIBRARY@" CACHE FILEPATH "libgcrypt library" FORCE)
set(GPG_ERROR_INCLUDE_DIR "@GPG_ERROR_INCLUDE_DIR@" CACHE PATH "libgpg-error include directory" FORCE)
set(GPG_ERROR_LIBRARY "@GPG_ERROR_LIBRARY@" CACHE FILEPATH "libgpg-error library" FORCE)
]=] @ONLY)

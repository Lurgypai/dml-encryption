cmake_minimum_required(VERSION 3.20)
project(dml_adios2_encryption LANGUAGES C CXX)

find_package(ADIOS2 2.13.0 EXACT CONFIG REQUIRED COMPONENTS CXX MPI)
find_package(enc_wrapper CONFIG REQUIRED)

add_library(dml_adios2_encryption SHARED encryption_operator.cpp)
target_compile_features(dml_adios2_encryption PRIVATE cxx_std_17)
target_link_libraries(dml_adios2_encryption PRIVATE adios2::cxx enc_wrapper::enc_wrapper)

add_executable(adios2_encryption_smoke smoke.cpp)
target_compile_features(adios2_encryption_smoke PRIVATE cxx_std_17)
target_link_libraries(adios2_encryption_smoke PRIVATE adios2::cxx_mpi enc_wrapper::enc_wrapper)

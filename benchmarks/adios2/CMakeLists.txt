cmake_minimum_required(VERSION 3.20)
project(dml_adios2_benchmark LANGUAGES C CXX)

find_package(ADIOS2 2.13.0 EXACT CONFIG REQUIRED COMPONENTS CXX MPI)
find_package(enc_wrapper CONFIG REQUIRED)

add_subdirectory(../../adios2-encryption plugin EXCLUDE_FROM_ALL)
set_target_properties(dml_adios2_encryption PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")

add_executable(adios2_benchmark benchmark.cpp)
target_compile_features(adios2_benchmark PRIVATE cxx_std_17)
target_include_directories(adios2_benchmark PRIVATE ../../adios2-encryption)
target_link_libraries(adios2_benchmark PRIVATE adios2::cxx_mpi enc_wrapper::enc_wrapper)
add_dependencies(adios2_benchmark dml_adios2_encryption)

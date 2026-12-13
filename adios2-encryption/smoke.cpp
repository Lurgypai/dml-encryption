#include "encryption_config.hpp"

#include <adios2.h>
#include <mpi.h>

#include <cstdint>
#include <iostream>
#include <numeric>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace
{

constexpr size_t RowsPerRank = 2;
constexpr size_t Columns = 32;

void Write(const std::string &path, std::string_view backend, std::string_view suite)
{
    int rank = 0;
    int ranks = 0;
    MPI_Comm_rank(MPI_COMM_WORLD, &rank);
    MPI_Comm_size(MPI_COMM_WORLD, &ranks);
    const auto firstRow = static_cast<size_t>(rank) * RowsPerRank;
    const auto rows = static_cast<size_t>(ranks) * RowsPerRank;
    std::vector<uint32_t> values(RowsPerRank * Columns);
    std::iota(values.begin(), values.end(), static_cast<uint32_t>(firstRow * Columns));

    adios2::ADIOS adios(MPI_COMM_WORLD);
    auto io = adios.DeclareIO("write");
    io.SetEngine("BP5");
    io.SetParameter("StatsLevel", "0");
    auto var = io.DefineVariable<uint32_t>("data", {rows, Columns}, {firstRow, 0},
                                          {RowsPerRank, Columns}, adios2::ConstantDims);
    if (suite != "plaintext")
    {
        var.AddOperation("plugin", {{"PluginName", std::string(dml::PluginName)},
                                    {"PluginLibrary", std::string(dml::PluginLibrary)},
                                    {"backend", std::string(backend)},
                                    {"suite", std::string(suite)}});
    }

    auto writer = io.Open(path, adios2::Mode::Write);
    writer.BeginStep();
    writer.Put(var, values.data(), adios2::Mode::Deferred);
    writer.EndStep();
    writer.Close();
}

void VerifySelection(adios2::Engine &reader, adios2::Variable<uint32_t> &var,
                     const adios2::Dims &start, const adios2::Dims &count)
{
    var.SetSelection({start, count});
    std::vector<uint32_t> actual(count[0] * count[1]);
    reader.Get(var, actual.data(), adios2::Mode::Sync);
    for (size_t row = 0; row < count[0]; ++row)
    {
        for (size_t column = 0; column < count[1]; ++column)
        {
            const auto expected = (start[0] + row) * Columns + start[1] + column;
            if (actual[row * count[1] + column] != expected)
                throw std::runtime_error("incorrect BP5 readback");
        }
    }
}

void Read(const std::string &path, std::string_view expectedFailure)
{
    adios2::ADIOS adios(MPI_COMM_WORLD);
    auto io = adios.DeclareIO("read");
    io.SetEngine("BP5");
    // Keep exceptions from negative tests on the caller thread.
    io.SetParameter("Threads", "1");
    auto reader = io.Open(path, adios2::Mode::ReadRandomAccess);
    auto var = io.InquireVariable<uint32_t>("data");
    if (!var)
        throw std::runtime_error("BP5 variable is missing");
    const auto shape = var.Shape();
    if (shape.size() != 2 || shape[0] < RowsPerRank || shape[1] != Columns)
        throw std::runtime_error("unexpected BP5 array shape");

    try
    {
        // With multiple writers this selection spans two original blocks.
        VerifySelection(reader, var, {1, 3}, {shape[0] > RowsPerRank ? 2u : 1u, 5});
        VerifySelection(reader, var, {0, 0}, shape);
    }
    catch (const std::exception &error)
    {
        if (expectedFailure.empty() || std::string_view(error.what()).find(expectedFailure) ==
                                           std::string_view::npos)
            throw;
        reader.Close();
        return;
    }
    reader.Close();
    if (!expectedFailure.empty())
        throw std::runtime_error("BP5 read unexpectedly accepted invalid encrypted data");
}

void PrintAvailableConfigurations()
{
    for (const auto &backend : dml::Backends)
    {
        for (const auto &suite : dml::Suites)
        {
            enc_suite_info info{};
            if (enc_query_suite(backend.value, suite.value, &info) == ENC_OK)
            {
                std::cout << backend.name << ' ' << suite.name << ' '
                          << (info.tag_size == 0 ? "compat" : "aead") << '\n';
            }
        }
    }
}

} // namespace

int main(int argc, char **argv)
{
    if (argc == 2 && std::string_view(argv[1]) == "available")
    {
        PrintAvailableConfigurations();
        return 0;
    }

    MPI_Init(&argc, &argv);
    try
    {
        if (argc == 5 && std::string_view(argv[1]) == "write")
            Write(argv[2], argv[3], argv[4]);
        else if ((argc == 3 || argc == 4) && std::string_view(argv[1]) == "read")
            Read(argv[2], argc == 4 ? argv[3] : "");
        else
            throw std::invalid_argument("use available, write PATH BACKEND SUITE, or read PATH [ERROR]");
    }
    catch (const std::exception &error)
    {
        int rank = 0;
        MPI_Comm_rank(MPI_COMM_WORLD, &rank);
        std::cerr << "rank " << rank << ": " << error.what() << '\n';
        MPI_Abort(MPI_COMM_WORLD, 1);
    }
    MPI_Finalize();
    return 0;
}

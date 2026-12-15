#include "encryption_config.hpp"

#include <adios2.h>
#include <mpi.h>

#include <charconv>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace
{

constexpr size_t ChunkSide = 512;
constexpr size_t ChunkElements = ChunkSide * ChunkSide;
constexpr size_t DefaultWriteWindow = 256;
const adios2::Dims ChunkShape{ChunkSide, ChunkSide};

size_t PositiveSize(std::string_view value, const char *name)
{
    size_t size = 0;
    const auto end = value.data() + value.size();
    const auto parsed = std::from_chars(value.data(), end, size);
    if (parsed.ec != std::errc{} || parsed.ptr != end || size == 0)
        throw std::invalid_argument(std::string(name) + " must be a positive integer");
    return size;
}

struct Workload
{
    Workload(std::string_view widthArg, std::string_view heightArg)
    {
        const size_t width = PositiveSize(widthArg, "WIDTH_K");
        const size_t height = PositiveSize(heightArg, "HEIGHT_K");
        constexpr size_t ElementsPerKiB = 1024 / sizeof(int32_t);
        constexpr size_t MaxKiB = std::numeric_limits<size_t>::max() / ElementsPerKiB;
        if (width > MaxKiB || height > MaxKiB || width % 2 || height % 2)
            throw std::invalid_argument("WIDTH_K and HEIGHT_K must fit whole 512-element chunks");

        int ranks = 0;
        MPI_Comm_rank(MPI_COMM_WORLD, &rank);
        MPI_Comm_size(MPI_COMM_WORLD, &ranks);
        const size_t chunkRows = height / 2;
        chunkColumns = width / 2;
        constexpr uintmax_t MaxChunks = std::numeric_limits<uintmax_t>::max() /
                                        (ChunkElements * sizeof(int32_t));
        if (chunkColumns > MaxChunks / chunkRows)
            throw std::overflow_error("logical dataset size exceeds uintmax_t");
        logicalBytes = uintmax_t{chunkRows} * chunkColumns * ChunkElements * sizeof(int32_t);
        if (chunkRows % static_cast<size_t>(ranks) != 0)
            throw std::invalid_argument("chunk rows must divide evenly across MPI ranks");
        const size_t rankRows = chunkRows / static_cast<size_t>(ranks);
        if (chunkColumns > std::numeric_limits<size_t>::max() / rankRows)
            throw std::overflow_error("rank chunk count exceeds size_t");
        firstChunkRow = static_cast<size_t>(rank) * rankRows;
        rankChunks = rankRows * chunkColumns;
        shape = {height * ElementsPerKiB, width * ElementsPerKiB};
    }

    adios2::Dims Start(size_t chunk) const
    {
        return {(firstChunkRow + chunk / chunkColumns) * ChunkSide,
                (chunk % chunkColumns) * ChunkSide};
    }

    int rank = 0;
    size_t firstChunkRow = 0;
    size_t chunkColumns = 0;
    size_t rankChunks = 0;
    uintmax_t logicalBytes = 0;
    adios2::Dims shape;
};

void Report(int rank, const char *phase, double elapsed)
{
    double longest = 0;
    MPI_Reduce(&elapsed, &longest, 1, MPI_DOUBLE, MPI_MAX, 0, MPI_COMM_WORLD);
    if (rank == 0)
        std::cout << phase << '\t' << std::fixed << std::setprecision(9) << longest << '\n';
}

void CheckWrittenFiles(const std::filesystem::path &path, uintmax_t logicalBytes)
{
    for (const char *name : {"md.0", "mmd.0", "md.idx"})
    {
        if (std::filesystem::file_size(path / name) == 0)
            throw std::runtime_error(std::string("empty BP5 metadata file: ") + name);
    }

    uintmax_t dataBytes = 0;
    for (const auto &entry : std::filesystem::directory_iterator(path))
    {
        if (entry.path().stem() == "data")
        {
            const auto bytes = entry.file_size();
            if (bytes == 0)
                throw std::runtime_error("empty BP5 data subfile: " + entry.path().string());
            dataBytes += bytes;
        }
    }
    // Uncompressed data subfiles may include operator headers and alignment padding.
    if (dataBytes < logicalBytes)
        throw std::runtime_error("BP5 data subfiles are smaller than the logical dataset");
}

void Write(const char *path, std::string_view suite, const Workload &work,
           const std::vector<int32_t> &payload)
{
    const char *windowSetting = std::getenv("DML_BENCH_ADIOS2_WINDOW");
    const size_t window = windowSetting
                              ? PositiveSize(windowSetting, "DML_BENCH_ADIOS2_WINDOW")
                              : DefaultWriteWindow;
    adios2::ADIOS adios(MPI_COMM_WORLD);
    auto io = adios.DeclareIO("benchmark");
    io.SetEngine("BP5");
    io.SetParameter("StatsLevel", "0");
    io.SetParameter("AsyncWrite", "false");
    auto var = io.DefineVariable<int32_t>("data", work.shape, work.Start(0), ChunkShape);
    if (suite != "plaintext")
        var.AddOperation("plugin", {{"PluginName", std::string(dml::PluginName)},
                                    {"PluginLibrary", std::string(dml::PluginLibrary)},
                                    {"backend", "gcrypt"},
                                    {"suite", std::string(suite)}});

    auto writer = io.Open(path, adios2::Mode::Write);
    writer.BeginStep();
    MPI_Barrier(MPI_COMM_WORLD);
    const double start = MPI_Wtime();
    for (size_t chunk = 0; chunk < work.rankChunks; ++chunk)
    {
        var.SetSelection({work.Start(chunk), ChunkShape});
        writer.Put(var, payload.data(), adios2::Mode::Deferred);
        // The immutable payload outlives every deferred Put. Equal rank
        // workloads ensure each rank enters the same collective flushes.
        const size_t completed = chunk + 1;
        if (completed % window == 0 && completed < work.rankChunks)
            writer.PerformDataWrite();
    }
    const double apiReturn = MPI_Wtime() - start;
    writer.EndStep();
    writer.Close();
    const double nativeComplete = MPI_Wtime() - start;

    MPI_Barrier(MPI_COMM_WORLD);
    if (work.rank == 0)
    {
        CheckWrittenFiles(path, work.logicalBytes);
        std::cout << "phase\telapsed_seconds\n";
    }
    Report(work.rank, "api_return", apiReturn);
    Report(work.rank, "native_complete", nativeComplete);
}

void Read(const char *path, const Workload &work, const std::vector<int32_t> &payload)
{
    adios2::ADIOS adios(MPI_COMM_WORLD);
    auto io = adios.DeclareIO("benchmark");
    io.SetEngine("BP5");
    io.SetParameter("MetadataThreads", "1");
    auto reader = io.Open(path, adios2::Mode::ReadRandomAccess);
    auto var = io.InquireVariable<int32_t>("data");
    if (!var || var.Shape() != work.shape || var.Steps() != 1)
        throw std::runtime_error("unexpected BP5 array or step count");
    std::vector<int32_t> actual(ChunkElements);

    MPI_Barrier(MPI_COMM_WORLD);
    const double start = MPI_Wtime();
    for (size_t chunk = 0; chunk < work.rankChunks; ++chunk)
    {
        var.SetSelection({work.Start(chunk), ChunkShape});
        reader.Get(var, actual.data(), adios2::Mode::Sync);
        if (actual != payload)
            throw std::runtime_error("incorrect BP5 data in rank-local chunk " +
                                     std::to_string(chunk));
    }
    const double readback = MPI_Wtime() - start;
    reader.Close();

    if (work.rank == 0)
        std::cout << "phase\telapsed_seconds\n";
    Report(work.rank, "readback", readback);
}

} // namespace

int main(int argc, char **argv)
{
    const std::string_view operation = argc > 1 ? argv[1] : "";
    const std::string_view suite = argc > 3 ? argv[3] : "";
    if (argc != 6 || (operation != "write" && operation != "read") ||
        (suite != "plaintext" && suite != "aes-256-gcm" && suite != "chacha20-poly1305"))
    {
        std::cerr << "Usage: adios2_benchmark write|read DATASET SUITE WIDTH_K HEIGHT_K\n";
        return 2;
    }

    MPI_Init(&argc, &argv);
    try
    {
        const Workload work(argv[4], argv[5]);
        std::vector<int32_t> payload(ChunkElements);
        std::iota(payload.begin(), payload.end(), int32_t{0});
        if (operation == "write")
            Write(argv[2], suite, work, payload);
        else
            Read(argv[2], work, payload);
    }
    catch (const std::exception &error)
    {
        int rank = 0;
        MPI_Comm_rank(MPI_COMM_WORLD, &rank);
        std::cerr << "rank " << rank << ": " << error.what() << '\n';
        MPI_Abort(MPI_COMM_WORLD, 1);
        return 1;
    }
    MPI_Finalize();
    return 0;
}

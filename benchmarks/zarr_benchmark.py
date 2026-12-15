"""Run the ew_enc chunk workload through Zarr format 3 LocalStore."""

import argparse
from pathlib import Path

import numpy as np
import zarr
from mpi4py import MPI
from zarr.storage import LocalStore

CHUNK_SIDE = 512
CHUNK_SHAPE = (CHUNK_SIDE, CHUNK_SIDE)
DTYPE = np.dtype("int32")
CHUNK_BYTES = CHUNK_SIDE * CHUNK_SIDE * DTYPE.itemsize
ELEMENTS_PER_KIB = 1024 // DTYPE.itemsize
SUITES = ("plaintext", "aes-256-gcm", "chacha20-poly1305")
CONFIG = {"write_empty_chunks": True}


def chunk_coordinates(rank, rank_rows, columns):
    """Yield whole chunks in row-major order, as in ew_enc."""
    for row in range(rank * rank_rows, (rank + 1) * rank_rows):
        for column in range(columns):
            yield row, column


def selection(row, column):
    return (
        slice(row * CHUNK_SIDE, (row + 1) * CHUNK_SIDE),
        slice(column * CHUNK_SIDE, (column + 1) * CHUNK_SIDE),
    )


def report(comm, *phases):
    if comm.rank == 0:
        print("phase\telapsed_seconds")
    for name, elapsed in phases:
        longest = comm.reduce(elapsed, op=MPI.MAX, root=0)
        if comm.rank == 0:
            print(f"{name}\t{longest:.9f}")


def write(path, suite, shape, rank_rows, columns, payload, comm):
    store = LocalStore(path)
    try:
        if comm.rank == 0:
            codecs = None
            if suite != "plaintext":
                from dml_zarr_encryption.codec import EncryptionCodec

                codecs = [EncryptionCodec(suite)]
            zarr.create_array(
                store, shape=shape, chunks=CHUNK_SHAPE, dtype=DTYPE,
                zarr_format=3, compressors=codecs, config=CONFIG,
            )
        comm.Barrier()
        array = zarr.open_array(store=store, mode="r+", config=CONFIG)

        comm.Barrier()
        start = MPI.Wtime()
        for row, column in chunk_coordinates(comm.rank, rank_rows, columns):
            array[selection(row, column)] = payload
        api_return = MPI.Wtime() - start
    finally:
        store.close()
    native_complete = MPI.Wtime() - start

    # Validate only the files this rank wrote, after both timing endpoints.
    stored_size = CHUNK_BYTES if suite == "plaintext" else CHUNK_BYTES + 28
    for row, column in chunk_coordinates(comm.rank, rank_rows, columns):
        chunk = path / "c" / str(row) / str(column)
        if chunk.stat().st_size != stored_size:
            raise ValueError(f"unexpected Zarr file size for chunk ({row}, {column})")
    report(comm, ("api_return", api_return), ("native_complete", native_complete))


def read(path, shape, rank_rows, columns, payload, comm):
    store = LocalStore(path, read_only=True)
    try:
        # Read metadata through standard Zarr entry-point discovery.
        array = zarr.open_array(store=store, mode="r")
        if array.shape != shape or array.chunks != CHUNK_SHAPE or array.dtype != DTYPE:
            raise ValueError("unexpected Zarr array shape, chunk grid, or dtype")

        comm.Barrier()
        start = MPI.Wtime()
        for row, column in chunk_coordinates(comm.rank, rank_rows, columns):
            if not np.array_equal(array[selection(row, column)], payload):
                raise ValueError(f"incorrect Zarr data in chunk ({row}, {column})")
        readback = MPI.Wtime() - start
    finally:
        store.close()
    report(comm, ("readback", readback))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("write", "read"))
    parser.add_argument("dataset", type=Path)
    parser.add_argument("suite", choices=SUITES)
    parser.add_argument("width_k", type=int)
    parser.add_argument("height_k", type=int)
    args = parser.parse_args()

    if any(value <= 0 or value % 2 for value in (args.width_k, args.height_k)):
        parser.error("width_k and height_k must be positive multiples of 2")

    comm = MPI.COMM_WORLD
    chunk_rows = args.height_k // 2
    columns = args.width_k // 2
    if chunk_rows % comm.size != 0:
        parser.error("chunk rows must divide evenly across MPI ranks")
    rank_rows = chunk_rows // comm.size
    shape = (args.height_k * ELEMENTS_PER_KIB, args.width_k * ELEMENTS_PER_KIB)
    # Every synchronous operation touches one chunk, so use one I/O worker per rank.
    zarr.config.set({"async.concurrency": 1, "threading.max_workers": 1})
    payload = np.arange(CHUNK_SIDE * CHUNK_SIDE, dtype=DTYPE).reshape(CHUNK_SHAPE)
    if args.operation == "write":
        write(args.dataset, args.suite, shape, rank_rows, columns, payload, comm)
    else:
        read(args.dataset, shape, rank_rows, columns, payload, comm)


if __name__ == "__main__":
    main()

"""Write and read complete chunks through Zarr LocalStore using MPI ranks."""

import argparse
from pathlib import Path

import numpy as np
import zarr
from zarr.storage import LocalStore

_ROWS = 512
_CHUNK_COLUMNS = 512
_COLUMNS = 2 * _CHUNK_COLUMNS
_DTYPE = np.dtype("uint32")
_ARRAY_CONFIG = {"write_empty_chunks": True}


def _rows(first: int, stop: int) -> np.ndarray:
    return np.arange(first * _COLUMNS, stop * _COLUMNS, dtype=_DTYPE).reshape(-1, _COLUMNS)


def _write(path: Path, suite: str, comm) -> None:
    store = LocalStore(path)
    if comm.rank == 0:
        codecs = None
        if suite != "plaintext":
            from dml_zarr_encryption.codec import EncryptionCodec

            codecs = [EncryptionCodec(suite)]
        zarr.create_array(
            store=store,
            shape=(comm.size * _ROWS, _COLUMNS),
            chunks=(_ROWS, _CHUNK_COLUMNS),
            dtype=_DTYPE,
            zarr_format=3,
            compressors=codecs,
            config=_ARRAY_CONFIG,
        )

    comm.Barrier()
    array = zarr.open_array(store=store, mode="r+", config=_ARRAY_CONFIG)
    first = comm.rank * _ROWS
    stop = first + _ROWS
    array[first:stop, :] = _rows(first, stop)
    store.close()
    comm.Barrier()

    if comm.rank == 0:
        size = _ROWS * _CHUNK_COLUMNS * _DTYPE.itemsize
        if suite != "plaintext":
            size += 28
        chunks = list((path / "c").glob("*/*"))
        if len(chunks) != 2 * comm.size or any(chunk.stat().st_size != size for chunk in chunks):
            raise AssertionError("unexpected Zarr chunk count or file size")


def _read(path: Path, expected_error: str | None, comm) -> None:
    store = LocalStore(path, read_only=True)
    try:
        # Import only Zarr before opening so the reader exercises entry-point discovery.
        array = zarr.open_array(store=store, mode="r")
        if expected_error is not None:
            try:
                array[:1, :1]
            except ValueError as error:
                if expected_error not in str(error):
                    raise
                return
            raise AssertionError(f"reading an encrypted chunk did not raise {expected_error!r}")

        if array.shape != (comm.size * _ROWS, _COLUMNS):
            raise AssertionError("unexpected Zarr array shape")
        first = comm.rank * _ROWS
        stop = first + _ROWS
        np.testing.assert_array_equal(array[first:stop, :], _rows(first, stop))

        # Span the column chunk boundary and the boundary between ranks 0 and 1.
        row_start = _ROWS - 2
        row_stop = _ROWS + 2
        columns = slice(_CHUNK_COLUMNS - 2, _CHUNK_COLUMNS + 2)
        np.testing.assert_array_equal(
            array[row_start:row_stop, columns], _rows(row_start, row_stop)[:, columns]
        )
    finally:
        store.close()


def _tamper(path: Path) -> None:
    chunk = path / "c" / "0" / "0"
    with chunk.open("r+b") as stream:
        stream.seek(12)  # Skip the nonce and change the first ciphertext byte.
        byte = stream.read(1)
        if not byte:
            raise ValueError("encrypted fixture has no ciphertext to change")
        stream.seek(12)
        stream.write(bytes([byte[0] ^ 1]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    write = modes.add_parser("write")
    write.add_argument("path", type=Path)
    write.add_argument("suite", choices=["plaintext", "aes-256-gcm", "chacha20-poly1305"])
    read = modes.add_parser("read")
    read.add_argument("path", type=Path)
    read.add_argument("--expect-error")
    tamper = modes.add_parser("tamper")
    tamper.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.mode == "tamper":
        _tamper(args.path)
        return

    from mpi4py import MPI

    comm = MPI.COMM_WORLD
    if comm.size < 2:
        raise ValueError("run the Zarr smoke write and read with at least two MPI ranks")
    if args.mode == "write":
        _write(args.path, args.suite, comm)
    else:
        _read(args.path, args.expect_error, comm)


if __name__ == "__main__":
    main()

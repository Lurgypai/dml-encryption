"""Zarr format 3 bytes-to-bytes codec with authenticated chunk encryption."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from zarr.abc.codec import BytesBytesCodec

from . import _enc_wrapper

if TYPE_CHECKING:
    from zarr.abc.buffer import Buffer
    from zarr.core.array_spec import ArraySpec

_CODEC = "dml.enc-wrapper"


@dataclass(frozen=True)
class EncryptionCodec(BytesBytesCodec):
    """Store nonce, ciphertext, and tag for each serialized chunk."""

    suite: str
    version: int = 1
    is_fixed_size = True

    def __post_init__(self) -> None:
        if self.version != 1:
            raise ValueError(f"unsupported {_CODEC} format version {self.version}")
        if self.suite not in _enc_wrapper.SUITES:
            raise ValueError(f"unsupported {_CODEC} suite {self.suite}")

    @classmethod
    def from_dict(cls, data: dict) -> EncryptionCodec:
        if data["name"] != _CODEC:
            raise ValueError(f"expected {_CODEC} codec metadata")
        return cls(**data["configuration"])

    def to_dict(self) -> dict:
        return {"name": _CODEC, "configuration": {"suite": self.suite, "version": self.version}}

    def compute_encoded_size(self, input_byte_length: int, chunk_spec: ArraySpec) -> int:
        return input_byte_length + _enc_wrapper.OVERHEAD

    def _associated_data(self) -> bytes:
        return f"{_CODEC}:{self.version}:{self.suite}".encode("ascii")

    async def _encode_single(self, chunk_data: Buffer, chunk_spec: ArraySpec) -> Buffer:
        encoded = await asyncio.to_thread(
            _enc_wrapper.seal, self.suite, self._associated_data(), chunk_data.to_bytes()
        )
        return chunk_spec.prototype.buffer.from_bytes(encoded)

    async def _decode_single(self, chunk_data: Buffer, chunk_spec: ArraySpec) -> Buffer:
        decoded = await asyncio.to_thread(
            _enc_wrapper.open_chunk, self.suite, self._associated_data(), chunk_data.to_bytes()
        )
        return chunk_spec.prototype.buffer.from_bytes(decoded)

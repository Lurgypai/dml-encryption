"""Bindings for the AEAD context API in the enc_wrapper revision pinned by setup."""

import ctypes as ct
import os
from contextlib import contextmanager
from functools import cache
from pathlib import Path

# Values from enc_config.h and enc_context.h at the pinned revision.
_LIBGCRYPT = 2
_OK = 0
_AUTHENTICATION_FAILED = 6
SUITES = {"aes-256-gcm": 2, "chacha20-poly1305": 3}
_KEY_SIZE = 32
NONCE_SIZE = 12
TAG_SIZE = 16
OVERHEAD = NONCE_SIZE + TAG_SIZE


class _SuiteInfo(ct.Structure):
    _fields_ = [
        ("key_size", ct.c_size_t),
        ("nonce_size", ct.c_size_t),
        ("block_size", ct.c_size_t),
        ("tag_size", ct.c_size_t),
    ]


@cache
def _load_library(prefix: str) -> ct.CDLL:
    candidates = [Path(prefix) / name / "libenc_wrapper.so" for name in ("lib", "lib64")]
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        raise RuntimeError(f"libenc_wrapper.so was not found under {prefix}")
    library = ct.CDLL(str(path))

    pointer, size = ct.c_void_p, ct.c_size_t
    library.enc_query_suite.argtypes = (ct.c_int, ct.c_int, ct.POINTER(_SuiteInfo))
    library.enc_query_suite.restype = ct.c_int
    library.enc_ctx_create.argtypes = (ct.c_int, ct.c_int, pointer, size, ct.POINTER(pointer))
    library.enc_ctx_create.restype = ct.c_int
    library.enc_ctx_destroy.argtypes = (pointer,)
    library.enc_ctx_destroy.restype = None
    aead_args = (pointer,) + (pointer, size) * 5
    library.enc_ctx_seal.argtypes = aead_args
    library.enc_ctx_seal.restype = ct.c_int
    library.enc_ctx_open.argtypes = aead_args
    library.enc_ctx_open.restype = ct.c_int
    return library


@cache
def _check_suite(library: ct.CDLL, suite: int) -> None:
    info = _SuiteInfo()
    status = library.enc_query_suite(_LIBGCRYPT, suite, ct.byref(info))
    if status != _OK:
        raise RuntimeError(f"enc_wrapper cannot configure this Libgcrypt suite (status {status})")
    if (info.key_size, info.nonce_size, info.block_size, info.tag_size) != (
        _KEY_SIZE, NONCE_SIZE, 1, TAG_SIZE
    ):
        raise RuntimeError("enc_wrapper reports unexpected AEAD sizes for this codec version")


def _read_key() -> bytes:
    encoded = os.environ.get("DML_ENC_KEY")
    if encoded is None:
        raise ValueError("DML_ENC_KEY is required")
    try:
        key = bytes.fromhex(encoded)
    except ValueError:
        raise ValueError("DML_ENC_KEY must be 64 hexadecimal digits") from None
    if len(encoded) != 2 * _KEY_SIZE or len(key) != _KEY_SIZE:
        raise ValueError("DML_ENC_KEY must be 64 hexadecimal digits")
    return key


@contextmanager
def _context(suite: str):
    key = _read_key()
    prefix = os.environ.get("ENCWRAPPER_ROOT_DIR")
    if not prefix:
        raise RuntimeError("ENCWRAPPER_ROOT_DIR is required. Source the setup profile.")
    library = _load_library(prefix)
    suite_id = SUITES[suite]
    _check_suite(library, suite_id)
    context = ct.c_void_p()
    status = library.enc_ctx_create(_LIBGCRYPT, suite_id, key, len(key), ct.byref(context))
    if status != _OK:
        raise RuntimeError(f"enc_wrapper could not create an AEAD context (status {status})")
    try:
        yield library, context
    finally:
        library.enc_ctx_destroy(context)


def seal(suite: str, aad: bytes, plaintext: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    size = len(plaintext)
    encoded = ct.create_string_buffer(size + OVERHEAD)
    ct.memmove(encoded, nonce, NONCE_SIZE)
    with _context(suite) as (library, context):
        status = library.enc_ctx_seal(
            context, nonce, len(nonce), aad, len(aad), plaintext, size,
            ct.byref(encoded, NONCE_SIZE), size, ct.byref(encoded, NONCE_SIZE + size), TAG_SIZE,
        )
    if status != _OK:
        raise RuntimeError(f"enc_wrapper could not encrypt the chunk (status {status})")
    return encoded.raw


def open_chunk(suite: str, aad: bytes, encoded: bytes) -> bytes:
    if len(encoded) < OVERHEAD:
        raise ValueError("encrypted chunk is shorter than its nonce and tag")
    nonce = encoded[:NONCE_SIZE]
    ciphertext = encoded[NONCE_SIZE:-TAG_SIZE]
    tag = encoded[-TAG_SIZE:]
    size = len(ciphertext)
    plaintext = ct.create_string_buffer(size)
    with _context(suite) as (library, context):
        status = library.enc_ctx_open(
            context, nonce, len(nonce), aad, len(aad), ciphertext, size,
            tag, len(tag), plaintext, size,
        )
    if status == _AUTHENTICATION_FAILED:
        raise ValueError("encrypted chunk authentication failed")
    if status != _OK:
        raise RuntimeError(f"enc_wrapper could not decrypt the chunk (status {status})")
    return plaintext.raw

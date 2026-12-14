# Zarr format 3 encryption experiment

The `dml.enc-wrapper` codec is a Zarr-Python 3.4.2 bytes-to-bytes codec for fixed-width array chunks. It calls the pinned `enc_wrapper` context API through ctypes. This prototype uses Libgcrypt with `aes-256-gcm` or `chacha20-poly1305`.

## Install and use

After running the local or Perlmutter dependency setup, install the codec into that profile's Zarr environment. On Perlmutter, install on the login node before starting the Slurm job.

```bash
./scripts/zarr-encryption-smoke.sh --install-only --profile local
source scripts/profiles/local.sh
DML_ENC_KEY=$(openssl rand -hex 32)
export DML_ENC_KEY
"$DML_ZARR_PYTHON" - <<'PY'
import numpy as np
import zarr
from dml_zarr_encryption.codec import EncryptionCodec

array = zarr.create_array(
    store="example.zarr",
    shape=(512, 512),
    chunks=(512, 512),
    dtype="uint32",
    zarr_format=3,
    compressors=[EncryptionCodec("aes-256-gcm")],
)
array[:] = np.arange(512 * 512, dtype="uint32").reshape(512, 512)
PY
"$DML_ZARR_PYTHON" -c 'import zarr; print(zarr.open_array("example.zarr", mode="r")[0, :4])'
```

The second Python process opens the store through Zarr's `zarr.codecs` entry point. Both processes need the same 64-character hexadecimal `DML_ENC_KEY`. The setup profile supplies `ENCWRAPPER_ROOT_DIR` to locate the shared library.

The suite and format version are stored in `zarr.json`. Each chunk contains a 12-byte random nonce, ciphertext, and a 16-byte authentication tag. The codec name, version, and suite are authenticated as associated data. Array metadata and chunk locations remain visible. Chunk contents are authenticated individually, with chunk position and dataset identity outside that scope.

## Run the smoke tests

```bash
./scripts/zarr-encryption-smoke.sh --profile local
```

In a Perlmutter CPU allocation, run `./scripts/zarr-encryption-smoke.sh --profile perlmutter`. Both commands use two MPI ranks by default. Set `DML_MPI_RANKS` to use more. Each writer owns two complete 1 MiB chunks. A separate MPI invocation reads back the rank-owned data and a slice crossing chunk and writer boundaries. The plaintext control disables compression, and all modes write fill-valued chunks. The launcher also checks missing keys, wrong keys, and a modified ciphertext byte. It prints the path to each run's fixtures and per-invocation logs.

The local launcher installs the codec before testing. The Perlmutter launcher finds the codec in the environment installed on the login node. `LocalStore.close()` ends store use without a filesystem durability flush.

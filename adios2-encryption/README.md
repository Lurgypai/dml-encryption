# ADIOS2 BP5 encryption experiment

The shared library implements the ADIOS2 2.13.0 Plugin Operator interface and links to `enc_wrapper`. It operates on nonempty, fixed-width host-memory array blocks. BP5 places scalar values and attributes in its metadata, and variable names and shapes remain visible. Use `StatsLevel=0` when min/max should also be omitted from BP5 metadata.

## Configure the operator

Add `plugin` to the variable with these parameters:

| Parameter | Value |
| --- | --- |
| `PluginName` | `dml-adios2-encryption` |
| `PluginLibrary` | `dml_adios2_encryption` |
| `backend` | `gcrypt` (default) or `nettle` |
| `suite` | `aes-256-gcm` (default), `chacha20-poly1305`, `aes-256-cbc`, or `chacha20` |

Include the library's build directory in `ADIOS2_PLUGIN_PATH` for both writing and reading. Both processes obtain the 32-byte key from `DML_ENC_KEY` as 64 hexadecimal digits. Set the writer configuration and key before first use. Each operator instance keeps its first writer configuration and decoded key. The default setup provides Libgcrypt. Nettle supplies the two authenticated suites when enabled in `enc_wrapper`. The Libgcrypt compatibility suites provide no authentication and require `DML_ENC_COMPAT_SUITE` set to the exact suite name on both write and read. AES-256-CBC requires block sizes divisible by 16 bytes.

The seven-byte version 2 block header identifies the format version, suite, and writer backend. The reader derives the plaintext length from the encoded block size after accounting for the header, nonce, and tag. Regenerate version 1 fixtures to use the current format. Readers need the backend used by the writer. A fresh OS-generated nonce or IV precedes the ciphertext, and authenticated suites append a tag that also covers the header. Use a fresh key for each experimental dataset. Authentication covers each block's payload and plugin header. The BP5 variable, position, and step remain outside that scope. Use datasets with trusted BP5 metadata because the plugin API supplies the read destination as a pointer without its capacity.

## Smoke test

After the dependency setup, run from the repository root:

```bash
./scripts/adios2-encryption-smoke.sh --profile local --jobs 4
```

On Perlmutter, run the same command with `--profile perlmutter` from an active CPU allocation with at least two Slurm tasks. Set `DML_MPI_RANKS` to change the rank count from its default of two. The launcher writes small fixtures and logs under a unique `run.*` directory in the profile's `build/adios2-encryption` directory. It uses fresh test keys and checks plaintext and each available backend and suite, full and partial array readback, missing and wrong keys, modified ciphertext, and compatibility opt-in. `DML_ENC_WRAPPER_PREFIX` selects a different installed wrapper for testing, such as a build with Nettle enabled.

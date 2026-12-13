# DML encryption experiment findings

The Supervisor maintains this record as implementation and testing progress. Record the release, extension API, engine or store, configuration, and evidence for each finding. Capture implementation effort, usability, limitations, correctness results, and performance findings for the final summary.

## Environment setup

- The user confirmed that the local MPI setup completed successfully with the scripts published in `c209ba8`. Those scripts pin ADIOS2 2.13.0, Zarr-Python 3.4.2, and the PDC `enc_wrapper` revision `388a5bed1e3bd499231ef2a150c6a5d32b5ff738`. Encryption I/O validation is a later milestone.
- The Perlmutter CPU profile passed offline checks for Cray MPICH and `srun` selection, the `mpi4py` source-build configuration, and build-directory isolation. The user reported successful Perlmutter setup and testing with the profile published in `a5c4ad7`.

## I/O completion

- **ADIOS2 BP5.** A deferred `Put` can return before ADIOS2 consumes the buffer. `Close` ends an open step and completes the engine's data transport. The interface documentation describes engine completion. Verify storage durability separately for the exact file transport used on Perlmutter. [ADIOS2 interface documentation](https://adios2.readthedocs.io/en/v2.13.0/components/components.html)
- **ADIOS2 2.13.0 Plugin Operator buffer sizing.** The BP5 array-write path allocates the operator's estimate, which includes ADIOS2's outer plugin header. On read, BP5 allocates a temporary buffer for the full original writer block using its element size and block dimensions. The plugin receives the destination pointer and encoded input size. Neither the callback nor its extra parameters convey the destination capacity, and BP5 does not check the returned decoded length against that capacity. Use length-preserving encryption and trusted BP5 metadata for the prototype. [BP5 write allocation](https://github.com/ornladios/ADIOS2/blob/v2.13.0/source/adios2/toolkit/format/bp5/BP5Serializer.cpp#L852-L878) · [BP5 read allocation](https://github.com/ornladios/ADIOS2/blob/v2.13.0/source/adios2/toolkit/format/bp5/BP5Deserializer.cpp#L2968-L3032) · [Operator parameters](https://github.com/ornladios/ADIOS2/blob/v2.13.0/source/adios2/operator/OperatorFactory.cpp#L236-L268)
- **Zarr-Python LocalStore.** The store awaits the filesystem write in `set`. The inherited `close` method only updates the store's open state, so it adds no flush or durability guarantee. Confirm this behavior for the pinned release and chosen store. [Zarr-Python storage API and source](https://zarr.readthedocs.io/en/stable/api/zarr/storage/#zarr.storage.LocalStore)

Record the exact calls used for both benchmark timings. Verify the PDC transfer and shutdown path and check when each configuration is readable by a fresh process. Establish the durability guarantees separately for the selected Perlmutter configurations.

## ADIOS2 Plugin Operator prototype

- The out-of-tree operator built against unmodified ADIOS2 2.13.0 and the pinned `enc_wrapper`. Configuration requires attaching the plugin to each array variable and making the shared library and runtime key available to each process. The plugin protects fixed-width, nonempty host-memory array blocks. BP5 metadata, scalar values, and attributes remain visible. Block authentication covers the plugin header and payload. BP5 variable identity, block position, and step remain outside that scope.
- The default Libgcrypt build passed two-rank BP5 write and full/partial readback for plaintext and all four supported suites. A separate dual-backend wrapper build passed the four-rank suite, including both Nettle modes. All four authenticated backend/suite pairs rejected missing keys, wrong keys, and modified ciphertext. Both compatibility modes rejected reads without explicit opt-in, and an AES-256-CBC write without opt-in was rejected.
- Local MPI testing used `UCX_TLS=self,sysv MPIR_CVAR_NOLOCAL=1` because this workspace restricts shared-memory and system topology access. The Perlmutter smoke-test launcher is available. A live Perlmutter operator run remains pending.
- Format version 2 reduces the plugin header from 16 to 7 bytes and derives plaintext length from the encoded size. The operator caches writer configuration and the decoded key on first use and delegates CBC alignment and key-size checks to `enc_wrapper`. The two-rank Libgcrypt and four-rank Libgcrypt/Nettle smoke matrices passed again. Separate reads rejected a version 1 fixture and a malformed key with the expected diagnostics.

# DML encryption experiment

Evaluate how readily ADIOS2 and Zarr can add authenticated encryption for HPC I/O and compare their performance with the PDC `ew_enc` workload. Keep implementation and testing focused on that experiment.

## Supervisor and Worker

- The Supervisor owns design, task assignment, review, and acceptance. Delegate every code and script change to a Worker. The Supervisor may directly edit project guidance and maintain [FINDINGS.md](FINDINGS.md).
- The Worker implements the assigned change, verifies it through the relevant build or I/O entry point, and hands it back with the changed files, verification commands and results, and any open issues.
- The Supervisor reviews the changes and independently checks acceptance before calling the task complete. The Supervisor records verified findings, including implementation effort, usability, extension limitations, and benchmark behavior.

## Upstream libraries and encryption

- Use the latest stable upstream versions at setup, pin them for the experiment, and use the standard Zarr-Python distribution. Keep ADIOS2 and Zarr core source unmodified, including in local builds. Implement encryption through their supported plugin, filter, or codec APIs. Record limitations of the selected releases in [FINDINGS.md](FINDINGS.md).
- Start ADIOS2 design with the Plugin Operator and the upstream `examples/plugins/` directory. Check the documentation and examples for the pinned release. [ADIOS2 Plugin Operator](https://adios2.readthedocs.io/en/v2.13.0/operators/operators.html#plugin-operator) · [ADIOS2 plugin interface and migration notes](https://adios2.readthedocs.io/en/v2.13.0/introduction/whatsnew.html#plugin-interface-v2-breaking-change)
- Start Zarr design with the custom codec interface. For Zarr format 3, review `BytesBytesCodec` and the `zarr.codecs` entry point. [Extending Zarr-Python](https://zarr.readthedocs.io/en/stable/user-guide/extending/#custom-codecs)
- Use `enc_wrapper` for AES-256-GCM and ChaCha20-Poly1305. Match the revision and build configuration used by the PDC comparison and follow PDC conventions where applicable. Keep the prototypes to the encryption and readback needed for the experiment.

## Setup, validation, and benchmarks

- Agree on the setup script layout before implementing it. Provide entry points for local MPI and Perlmutter Slurm. Use compatible installed dependencies where available and install missing dependencies locally.
- The first milestone requires verified local write and readback for plaintext, AES-256-GCM, and ChaCha20-Poly1305 in both libraries, plus Perlmutter-ready scripts.
- Use `../test/pdc_helper_scripts/ew-enc-benchmarks` as the benchmark reference. Match the logical I/O pattern, array dimensions, 1 MiB chunks, and payloads across the full PDC matrix. Allow library-specific process layouts and record them. Include plaintext and both cipher modes.
- Time return from the initial I/O calls and completion through the flush or close path. Document the exact calls and what each endpoint guarantees for the chosen engine, store, and filesystem. Record any differences in read visibility and durability in [FINDINGS.md](FINDINGS.md) for the final comparison.

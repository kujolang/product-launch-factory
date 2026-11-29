# Product Launch Factory performance hardening, round three

## Repository and baseline

Branch `main` in `kujolang/product-launch-factory`. Baseline `15dbf37e5810b7e0ce2c36412f652fb850f4d46a`. Implementation `cff6de8504d889d0f63834382b99560f6fde95c0`.

Resumable launch handoffs and exact package review and export across the pinned child factories.

The preceding main revision passed the full repository verification. Its focused checks were repeated before the third pass.

## Finding and change

| ID | Priority | Finding | Implemented |
| --- | --- | --- | --- |
| PERF-3 | P2 | Export hashed and copied the source package before discovering an already occupied destination. | Reject existing destinations, including dangling symlinks, under the run lock before reading the package. Retain the exclusive directory claim immediately before publishing staged output. |

## Measurement

The same macOS x86-64 host ran both revisions with Node 26.12.1 and Python 3.10.5.

Seven alternating attempts per revision used a sealed synthetic 48 MiB launch and an existing destination file. Every attempt returned the same error and preserved that file. Median 920.0 ms (range 816.9–1,226.9 ms) before and 0.7 ms (range 0.4–1.3 ms) after. This measures rejected exports.

## Compatibility and security

The destination collision message stays compatible. Known collisions now take precedence over evidence errors on that invocation. Exports still independently verify the source and stage, and leave approval local.

Existing dependency pins, environment variables, configuration and sibling contracts remain compatible.

## Audit scope

| Checklist phases | Evidence |
| --- | --- |
| 0, 10, 11 | Repository instructions, prior audits, runtime source, public contracts, package pins and CI. |
| 2, 3, 4, 16 | Repeated work and allocations in the affected execution path. Retained distinct authority and integrity checks. |
| 5, 6, 15 | Reviewed archive copy, approval boundaries, runner locking, staging, child evidence, replay and manifest validation. Scope is rejected export latency. |
| 7, 8, 9 | Checked the affected failure paths, byte identity, resource ceilings and relevant locking or state assumptions. |
| 1, 12, 13, 14, 17, 18 | Prior exact baseline and rerun coverage, targeted regression tests and equivalent measured workloads. |

## Verification

The collision regression makes any source verification a failure, then checks preservation of occupied files and dangling symlinks. Existing integration tests verify successful export and exclude approval.

Commands include `npm run verify`, `python3 scripts/check_docs.py`, and `git diff --check`.

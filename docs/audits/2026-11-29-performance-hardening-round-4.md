# Product Launch Factory performance hardening, round four

## Repository and baseline

Branch `main` in `kujolang/product-launch-factory`. Baseline `fa4a67982d408c6b8897dea878425421fa2dd265`. Implementation `f949900263ca5b8eb7dc76c1503b29eb6f174689`.

The preceding main revision passed repository verification and GitHub CI. The focused baseline tests were repeated locally before editing. Measurements used the same macOS x86-64 host and Node 26.12.1 or Python 3.10.5. Python memory figures use tracemalloc.

## Finding and change

| ID | Priority | Finding | Implemented |
| --- | --- | --- | --- |
| PERF-4 | P1 | Successful package assembly computed hashes while copying every delivery artifact, discarded those checksums, then reread the candidate to generate its manifest. | Build the same ordered package manifest from copy-time checksums and directly generated file hashes. Retain a separate exact verification before publishing the candidate. |

## Measurement

Five alternating assemblies per revision staged a synthetic 36 MiB video and the normal editorial, website and evidence layout. Exact package hashes and verification results matched. Median 547.4 ms (range 530.0–565.5 ms) before and 418.9 ms (range 409.3–505.2 ms) after.

## Compatibility and security

The fixture confirms the copy-built manifest matches a full reseal byte for byte. It also corrupts the staged video after the new manifest is built and checks that publication fails and the prior package still verifies.

Existing configuration, environment settings, dependency pins and sibling interfaces remain compatible.

## Audit scope

| Checklist phases | Evidence |
| --- | --- |
| 0, 10, 11 | Repository guides and prior audits, runtime implementation, pinned dependencies and verification workflows. |
| 2, 3, 4, 16 | Traced repeat work, file access and memory through the measured path before changing it. |
| 5, 6, 15 | Review fresh package creation, run locking, child evidence handoffs, input seals, prior package preservation, and authority and exact-byte checks. Resume and export continue to verify their own inputs. |
| 7, 8, 9 | Inspected mutation handling, file bounds, byte identity and relevant publication or authority checks. |
| 1, 12, 13, 14, 17, 18 | Exact baseline, focused implementation, behavioral regression and equivalent before-and-after workloads. |

## Verification

`npm run verify` passed 25 Python tests, 12 Node tests and Markdown checks. `python3 scripts/check_docs.py` and `git diff --check` passed.

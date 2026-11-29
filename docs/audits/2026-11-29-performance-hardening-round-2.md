# Product Launch Factory performance hardening, round two

## Repository and baseline

Branch `main` in `kujolang/product-launch-factory`. Baseline `eeb4047d94f7afb0dc67022b96cd2b70c5623cc2`. Verified implementation `efb722a0bd950f887a3cef155d9bdef9c2ad2e47`.

Local coordination of pinned child factories, sealed handoffs, package review and exact approval invalidation.

The previous main SHA passed 22 Python tests, 12 Node tests and Markdown checks. Overlapping local suites reproduced a loopback fixture startup failure on both the baseline and the patch.

## Finding and change

| ID | Priority | Finding | Implemented |
| --- | --- | --- | --- |
| PERF-2 | P2 | Tiny JSON reads requested buffers sized at the configured ceiling. Inventory sorting constructed a transient pathlib object per artifact. | Allocate reads from the verified descriptor size plus one byte, then verify size and file identity. Sort inventory entries by POSIX path components with the established ordering. |

## Measurement

The same macOS x86-64 host ran before and after workloads using Node 26.12.1 and Python 3.10.5.

Python tracemalloc measured 8,398,282 bytes of peak traced allocation before and 8,639 bytes after for 30 reads of a two-byte JSON file with the normal 8 MiB limit. This is Python allocation, rather than process RSS. Seven alternating inventories per revision checked the same ordered 3,000-file result. The median moved from 1,079.1 ms (range 888.3–1,634.9 ms) to 874.3 ms (range 807.4–1,153.7 ms). Timing ranges overlap.

## Compatibility and security

Public CLI and preview contracts, serialized ordering, digest cache semantics, file limits, and approval binding remain compatible. Size and identity verification remain descriptor-based.

Existing dependency pins, environment settings and sibling contracts remain compatible.

## Audit scope

| Checklist phases | Evidence |
| --- | --- |
| 0, 10, 11 | Repository instructions, architecture and primary code paths, prior audit, npm or native source pins, and the existing verification workflow. |
| 2, 3, 4, 16 | Inspected repeated work and resource cost in the affected path. Kept deterministic evidence and public handlers used by existing runs. |
| 5, 6, 15 | Read inventory, exact approval, child handoffs, resume, preview cache, staging, replay, live speech authority and source pins. Model and renderer costs were outside the measured artifact path. |
| 7, 8, 9 | Inspected failure behavior, resource bounds and the authority and byte-binding checks described above. |
| 1, 12, 13, 14, 17, 18 | Baseline and equivalent fixtures, focused implementation, regression and repository verification. Measurements use offline fixtures. |

## Verification

The regression covers nested and non-ASCII path ordering plus exact-limit and oversize reads. Existing integrity checks cover symlinks, drift, approval and bounded export.

Passed `python3 -m unittest discover -s tests -p test_integrity.py` and `npm run verify`. `git diff --check` passed.

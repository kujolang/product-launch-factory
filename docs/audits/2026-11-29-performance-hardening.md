# Product Launch Factory performance hardening

## Scope and baseline

Repository `kujolang/product-launch-factory`, branch `main`. Baseline `166b67d145d949f3c4bb26bd622f8401dac4a1fc`. Verified code `b231b0b14b75b2d8ba4e6f55f82795880e086ddd`.

A resumable coordinator for pinned Software, Publishing House, WebOps and VideoOps Factory contracts, with exact-hash launch review.

The aligned main checkout passed `npm run verify` (21 Python tests, 12 Node tests and Markdown checks). The benchmark enters the normal resume controller with synthetic sealed handoffs. Before and after measurements used the same macOS x86-64 host with Node 26.12.1 and Python 3.10.5.

## Finding and change

| ID | Priority | Area | Evidence | Action | Status |
| --- | --- | --- | --- | --- | --- |
| PERF-1 | P1 | Duplicate finished-package verification on resume | The resume controller verified the whole package inside the package handoff branch and again immediately before returning the same hash. | Verify at completion and emit the package reuse event only after that verification succeeds. | Fixed |

The resume regression exercises the real verifier, counts one invocation, checks the exact package hash, and confirms a drifted artifact blocks without another package reuse receipt. Existing tests retain local approval invalidation coverage.

## Performance

7 alternating resumes per revision verified a completed synthetic launch with a 96 MiB video file and five sealed handoffs. The median moved from 869.9 ms (range 852.4–903.3 ms) to 436.7 ms (range 427.8–451.3 ms). Every resume returned the exact package hash `89c963a7249d1161e3ccd09397c08396de88a275374a5aab9168f241980a1113`.

## Compatibility and security

Every stage inventory, handoff signature and frozen input check still runs. The package scan stays uncached on resume, and a changed artifact still blocks. Child calls, package schemas and local approval stay compatible.

Existing dependency pins, configuration files and environment variables remain compatible.

## Coverage

| Checklist phases | Evidence |
| --- | --- |
| 1, 17, 18 | Aligned baseline, focused implementation and equivalent before and after workload. See verification below. |
| 0, 10, 11 | Read setup, security, architecture and the prior hardening report. Inspected the runner, handoff schemas, source pins, approval and CI. |
| 2, 3, 4, 16 | Traced exact-byte inventory reads, child output publication, verification, resume and the unrelated dashboard digest cache. |
| 5, 6, 15 | Reviewed stage-specific handoffs, provider readiness, replay, concise status and retained child logs. Finished resume does not repeat child or provider work. |
| 7, 8, 9 | Reviewed the runner lock, exact hash checks, provenance and drift failures, child confinement and approval invalidation. |
| 12, 13, 14 | Extended the existing integrity suite for resume and blocked receipts. The exact verify-call count serves as the regression gate. |

## Verification and limits

Passed `python3 -m unittest discover -s tests -p test_integrity.py` and `npm run verify`. `git diff --check` passed.

Benchmark timings cover completed resume on a synthetic embedded video file. Live children, speech acquisition and human review were outside the performance change. Sibling repositories can continue using their existing interfaces.

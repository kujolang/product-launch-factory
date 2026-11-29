# Product Launch Factory pre-release hardening

## Repository and baseline

Branch `main` in `kujolang/product-launch-factory`. Baseline `2c6cee8faa2ffdf5df3155ebd06577c65321d498`. Implementation `796f13e51df3f7a8ccd59ee0e048da8489452c47`.

Local launch orchestration chains pinned Software, VideoOps, Publishing House and WebOps factories and ships a verified recorded example.

The previous exact main revision passed its repository and CI checks. The new regression reproduced the issue on that revision before implementation.

## Finding and fix

| ID | Priority | Area | Finding | Action | Status |
| --- | --- | --- | --- | --- | --- |
| REL-1 | P0 | Correctness and integrity | The repeated demo import accepted a locally modified package if it had been resealed. A campaign marked recorded could acquire and display local approval. | Require the shipped manifest identity on repeat import. Verify a fresh copy privately and publish its recorded state last. Refuse approval for recorded runs and exclude old approval from recorded proof. | Fixed |

The regressions reject a resealed alternate package and prove a recorded campaign cannot acquire approval or display a prior valid approval. The real shipped 200-file example imported twice into a fresh temporary runs root with the expected package hash and false approval.

## Compatibility and security

Live approval and the portable package format remain compatible. Recorded demos can verify and export as evidence with no approval. A changed local replay remains intact when the import refuses it.

Existing dependency versions, configuration and environment variables remain compatible.

## Audit scope

| Checklist phases | Evidence |
| --- | --- |
| 0, 10, 11 | Repository instructions, previous performance audits, actual entry points, public contracts, dependency pins and existing CI. |
| 2, 3, 4, 16 | Reviewed the affected path for duplicate work, retained buffers and intentional validation. Timing and memory were outside this correctness change. |
| 5, 6, 15 | Reviewed run-mode authority, the exact release example, package and input hashes, private staging, child handoffs and version pins, provider readiness, resume and failure-state boundaries. |
| 7, 8, 9 | Reviewed the affected trust boundary, failure propagation and state or byte identity guarantees. |
| 1, 12, 13, 14, 17, 18 | Reproduced on baseline, implemented a narrow fix, checked normal and rejected paths, and reran applicable verification. |

## Cross-repository and release qualification

The coordinator still uses the four existing qualified child commits below. The updated child repositories can ship independently. A coordinated release that includes their fixes in Product Launch needs a deliberate pin update, fresh onboarding and an end-to-end launch qualification. Existing incomplete runs have frozen child identities and need compatible pinned installations.

- publishing-house-factory at `38e7900a16f8482d12ad6b8b6a15f538d7ee3099`
- webops-factory at `a2aba2c63777f37bf47d64dc93748949658b977b`
- videoops-factory at `dcf2dc4fa7311f59ba3dd16f58a227439a155979`
- software-factory at `259aff26e3ca627873eec6b40a89d6942b039d7c`

The evidence in this report covers deterministic and local qualification. Provider-backed mission qualification is a separate release activity.

## Verification

`npm run verify` passed 27 Python tests, 12 Node tests and Markdown checks. A temporary-root invocation imported the built-in example twice and confirmed bundled package SHA-256 `a92b94a045a1e916ea97a7e392405aafd9448d952e2b87290959e6efaa69d8c7`. `python3 scripts/check_docs.py` and `git diff --check` passed.

# Changes

## 0.1.0rc2 · 17 December 2026

- Treat invalid printer responses as uncertain and require a real boolean confirmation before retrying.
- Let an operator confirm an existing paper slip without resending it. Add a review list that omits receipt contents.
- Roll back a checkout if a deferred constraint fails during commit. Protect new attempts from stale driver acknowledgements.
- Add an installable Python module, a simulated lost acknowledgement and crash recovery tests.
- Run 27 tests on Python 3.12 and 3.13 locally. No live printer was used.

## First preview · 17 December 2026

- Queue a customer receipt and a kitchen slip in the sale transaction. Claim jobs atomically across workers and require review after interrupted dispatch.

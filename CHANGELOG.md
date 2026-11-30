# Changelog

All notable changes to NovaBank. Dates are when the work was done.

## [1.2.2] - 2026-11-30

### Fixed
- **The order of a customer's accounts no longer changes with the seed date.** Accounts are listed by opening time, and the time of day still came from the statements' random generator, so 1.2.1 fixed the IBANs but Lina's accounts could appear in a different order each day. Opening times now use the identities generator too. The regression test now compares accounts in the order the app lists them, with their opening time of day.

Found the same way: reviewing the visual baselines retaken for 1.2.1.

## [1.2.1] - 2026-11-30

### Fixed
- **Demo IBANs no longer change with the day the data is seeded.** Account numbers and employers came from the same random generator as the statements, and the number of statement rows depends on the date, so every account number after the first shifted from day to day. Identities now have their own generator (`seed.py`), so the same seed gives the same customers, IBANs and employers on any day; statements still cover the last 90 days. Every demo IBAN changes once with this release. New test: `test_ibans_do_not_depend_on_the_day_the_data_is_seeded`.

Found by reviewing the first visual-regression baselines of the Playwright suite (playwright-ts-sdet-framework): CI and a laptop, seeded on different days, showed different IBANs for the same customer.

## [1.2.0] - 2026-11-25

### Fixed
- **An expired session now returns the customer to the page they opened.** The app's first call (`/api/auth/me/`) can fail before the router has finished its first navigation, when `router.url` is still `/`, so the customer landed on Accounts after logging in again. The interceptor now uses the navigation in progress, or the browser address before the first navigation (`currentPlace()`). A race: it happened about 15 times in 16.
- **"Total balance (1 account)"**, not "(1 accounts)".

Both found by the Playwright suite (playwright-ts-sdet-framework), which kept them as `test.fail()` until this release.

## [1.1.0] - 2026-11-25

### Changed
- **Renamed from Ledgerly Bank to NovaBank** (repo `ledgerly-bank` → `novabank`; the chatbot "Ask Ledgerly" is now NovaAsk). Settings `LEDGERLY_*` → `NOVABANK_*`, demo password `NovaBank-Demo-2026`, browser storage key `novabank.auth`, fictional BIC `NOVAAEADXXX`, emails from `no-reply@novabank.example`, Compose project and database `novabank`. No behaviour changes.

### Fixed
- Stack smoke test: the limit check now uses the richest account and states its precondition, instead of assuming the first account holds more than AED 10,000.01.

## [1.0.0] - 2026-11-24

The first complete version: a fictional bank you can run with one command, built to be the system under test for the rest of the portfolio.

### API (Django 5.2 LTS + DRF)
- Email login with JWTs: rotating refresh tokens, blacklisted after use; rate-limited login; no user enumeration.
- Accounts and statements: owner-only access (another customer's account is a 404), filters, pagination, immutable ledger with running balance, deterministic demo data (UAE IBANs with valid check digits).
- Beneficiaries confirmed with an emailed 6-digit code (hashed at rest, 5-minute expiry, locked after 3 wrong codes).
- Transfers between own accounts, to other NovaBank customers and to other UAE banks, with the bank's published limits (AED 50,000 a day, AED 10,000 to a new beneficiary in the first 24 hours, 100 beneficiaries), idempotency keys and row locking.
- ISO 20022 `pacs.008.001.08` messages for transfers to other banks: schema-validated, golden-file tested, 2 PM cut-off and Saturday-Sunday weekend, DOCTYPE refused (XXE).
- OpenAPI 3 spec committed and checked in CI; secure by default (a test walks the schema).

### Web (Angular 21)
- Login with silent, shared token refresh and safe return URLs; route guards.
- Dashboard with exact totals (whole cents, per currency).
- Statement with filters kept in the URL, pagination, Dubai time.
- Beneficiaries with the emailed code; transfers with a review step and idempotent retries ("we can't tell whether it went through; trying again is safe").
- `data-testid` on everything tests need; every state has its own id.

### Running it
- Docker Compose: Postgres 17, the API under gunicorn (DEBUG off, non-root), nginx with a strict Content Security Policy, Mailpit for emails. Health-checked start order; ports bound to localhost.

### Testing
- 161 API tests (SQLite and Postgres; 3 concurrency tests need Postgres), 134 Angular unit tests (in UTC), a 29-check smoke test against the running containers. CI runs all of them, plus lint, migration and OpenAPI drift checks, on every push.

### Fixed along the way
- A race let two simultaneous transfers exceed the daily limit (caught by the Postgres CI job).
- `seed --reset` failed once demo customers had made transfers.
- The README quick start didn't read `backend/.env`.
- Limit messages showed `AED 10000.00` instead of `AED 10,000.00`.
- Critical-CSS inlining was blocked by the CSP, leaving pages half-styled in production builds.
- A failed code email left an unconfirmable beneficiary behind; server errors weren't logged with DEBUG off.

# Changelog

All notable changes to NovaBank. Dates are when the work was done.

## [1.5.0] - 2026-12-20

### Added
- **UI refresh, part 2 (U2): Accounts and Payments.** Accounts has a total-balance band, a tile per account with "Send from this account" (active accounts only; it opens Send money with that account picked), and a Recent payments panel with the 5 newest, loaded on its own so a failure there never hides the accounts, and reloaded by "Try again". Payments has filters for All, On its way, Completed and Not accepted, refunded; the filter stays in the URL and while paging, and an unknown value shows All.
- **UI refresh, part 3 (U3): Send money.** The form and a live summary (From, To, Amount, Fee, Total) sit side by side from 1200px, with Review under the summary; the review step uses the same summary. "To" is drawn as a segmented control over its two real radios, which now share a name, so they are one Tab stop and arrow keys switch them (before, each radio was its own Tab stop). The amount shows "AED" inside the field.
- **UI refresh, part 4 (U4): Statement, Beneficiaries and Log in.** The statement has the account's balance band; its filters sit in one row on wide screens (from 1200px), wrap below that, and hide behind a "Filters" button on phones (open from the start when the address already has a filter); rows are grouped by Dubai day, one table body per day under a row-group heading, with the time on the row and the full date kept for screen readers; the table header stays in view while scrolling; long references wrap so the table fits a phone. Beneficiaries has "Add beneficiary" in the page header, opening the form in a panel at the top with the cursor in Full name; the panel is open from the start when there is nobody yet, and closes after an add, moving the cursor to the code box; "Remove" is a quiet text button. Log in is a split screen: a Gulf panel with the name and one line, the form on the right (stacked on phones), and the demo hint kept.
- `GET /api/transfers/?status=PENDING|COMPLETED|REJECTED` filters the customer's own payments; any other value is a 400.

### Changed (demo data)
- **New demo customers:** Priya Deshpande (`priya@example.com`, 2 accounts), Aniket Kulkarni (`aniket@example.com`, 1) and Snehal Joshi (`snehal@example.com`, 3) replace Sara Khan, Omar Ali and Lina Haddad. Same password, accounts and IBANs. Test payees renamed too (for example Rohit Patil). An existing local database needs the old demo customers removed before the new ones can be seeded, because the IBANs are the same.

### Fixed
- Send money: choosing the "To" account as "From" left "To" blank on screen but still set, so the review showed a payment to the same account. "To" now moves to another account.
- Send money: from 1200px up, the payee's IBAN ran past the edge of the summary panel. It now wraps into two even lines.

### Changed
- **UI refresh, part 1 (U1): design tokens and the app frame.** One set of colour, type, spacing and radius tokens in `styles.css` (Gulf, Ink, Slate, Line, Mist, and In / Wait / Stop used only for meaning). Controls are 44 px tall with a 2 px focus ring; input borders are 3:1 against white; status pills use the tokens. A sidebar from 1024 px (Accounts, Payments, Send money, Beneficiaries, Limits, then the customer and Log out); below that, a top bar with a menu button that says whether it is open, and closes on Escape or after moving to another page. A "Skip to content" link. IBM Plex Sans (400, 600, 700) and Plex Mono (400), self-hosted: Latin subset only, about 85 KB, SIL Open Font License, with the system font as fallback. Every `data-testid`, accessible name and text the tests read is unchanged.

## [1.4.0] - 2026-12-12

### Added
- **Limits page (`/settings/limits`, "Limits" in the menu).** Shows the daily limit, what was used today and what is left (payments between your own accounts don't count), and a raise that hasn't started yet with its start in Dubai time and a button to cancel it. One form for both directions: it checks the amount first (whole dirhams, up to the maximum, not the present limit), then opens the code box with "Your limit is still AED x until you enter the code" and says when the new limit starts. A wrong code keeps the box open; a locked, expired or outdated request closes it, says why and shows the limit as it is now.
- **The transfer form's hint shows the customer's own limit and what is left today**, from its own request: if that fails, only the hint goes, never the form. The fixed "AED 50,000" text is gone.
- On phones the menu wraps onto two lines, so the fifth link fits.
- The smoke test registers a customer for each run, reads their limit and lowers it with the code from Mailpit, and checks Sara's limit stays AED 50,000 (42 checks).
- **Customers can change their own daily limit, from AED 0 to 250,000.** Every change needs the emailed 6-digit code (approved 2026-12-03, "OTP always"). A raise starts exactly 12 hours after its code is confirmed; a lowering applies the moment it is confirmed and cancels a raise that hasn't started. A newly confirmed raise replaces one still waiting, and a waiting raise can be cancelled without a code. At confirmation the direction is checked again against the limit in force, so an old code can't undo a newer change (`limit_request_outdated`). At most 5 raise and, separately, 5 lowering requests per customer per Dubai day (`too_many_requests`); a request whose code email failed isn't kept or counted. Codes for a limit and for a payee never work for each other. Each change is a `LimitChange` row (`payments/0008`) that is never deleted; the limit in force is worked out from the rows and the time, so nothing runs when a raise starts. Endpoints: `GET /api/limits/` (limit, used today, left, maximum, scheduled raise), `POST /api/limits/changes/`, `POST /api/limits/changes/{id}/confirm/`, `POST /api/limits/changes/{id}/cancel/`. Someone else's request is "not found". Emails after a confirmed raise (when it starts), a lowering (the new limit) and a cancelled raise (it was done without a code, so the customer is told), sent after the commit. Two lowerings confirmed at almost the same moment: the one confirmed last is the one in force.

### Fixed
- **Two lowerings confirmed at almost the same moment: the one confirmed last now always wins.** It was stamped with the same time as the other, and the tie went to the newer request, so a customer could be told AED 30,000 while AED 40,000 stayed in force. Now stamped strictly after it (found in review, with a test for each order).
- **Five wrong payee codes sent at once could all be checked.** Confirming a payee now locks it, and each wrong attempt is committed before the answer, so at most 3 codes are compared before it locks.
- **"You can send AED -x more today" can no longer appear.** A limit lowered below today's payments leaves AED 0.00.
- A payee deleted while its code was being confirmed gave a server error; it is now "not found".

### Changed
- `EMAIL_TIMEOUT` is 5 seconds (was 10): a limit request emails its code while holding the customer lock.

### Rollback note
- Code before this release ignores `LimitChange`: a customer who lowered their limit would be back at AED 50,000. Fix forward rather than rolling back.

## [1.3.0] - 2026-12-10

### Added
- **The bank keeps the exact pacs.008 it sent.** Every payment to another bank stores its message bytes, with a SHA-256, in a new `NetworkMessage` table, in the same database transaction as the payment. `GET /api/transfers/{id}/pacs008/` returns those bytes, so editing a name or IBAN later no longer changes the message shown; payments made before this release are still built when asked for.
- **Each payment to another bank keeps its settlement date** (`settlement_date`), fixed when it is sent. A data migration (`payments/0005`) gives earlier payments the date their message already carried, from a frozen copy of the cut-off rule.
- **A reader for the other bank's answer, ISO 20022 `pacs.002.001.16`** (`parse_pacs002`), and a builder for tests and the coming simulated bank (`build_pacs002`). It reads bytes only, refuses anything over 64 KB before parsing, any DOCTYPE, any message the subset schema rejects (exactly one transaction, UETR and status required; codes are 4 upper-case letters or digits; the message id is printable ASCII without spaces), a creation time Python can't hold or without a time zone, and a rejection without a reason code. Refusals leave out the values sent, and their details are capped. Comments and processing instructions are dropped while parsing, so the schema and the code read the same status. The subset schema was checked against the official pacs.002.001.16 file from iso20022.org; messages built here are valid against both.
- For rejections: payment status `REJECTED`, statement category `REFUND`, and `reason_code`, `rejection_cause`, `refund` and `status_changed_at` on payments. The database refuses a rejected payment without its refund line and a known cause, a rejected payment that never went to another bank, a refund that is the payment's own debit or credit, an unknown status, and a refund or cause on any other payment. An incoming message id is stored once per direction; a refused message never blocks its corrected copy.
- **The other bank's answer is applied (`payments/network.py`, `receive_pacs002`), once.** ACSC or ACCC completes a payment; RJCT gives the whole amount back as a REFUND statement line, in the same database transaction as the status change, even to an account frozen since; ACTC, ACCP, ACSP, ACWP and PDNG are recorded and the payment stays pending. Every message is kept. The same message again has no second effect; the same MsgId with other content, a message for no payment to another bank (UETR, EndToEndId, original MsgId or message name don't match) and an invalid message are refused and kept for staff; an unknown status, the opposite result after a final one, and a second rejection on the other side of "system failure" are flagged and change nothing.
- **Rejection causes (`payments/reasons.py`):** the BA's table, with BE04 and RC01 as system failures. A code not in it is `UNCLASSIFIED`, refunded all the same. The cause is stored with the rejection; customers will see one of five neutral reasons, and RR04 (compliance) can't be told apart from MS03 or an unknown code.
- **A rejected payment no longer counts towards the daily limit or the new-payee limit.**
- `python manage.py simulate_other_bank <reference> --status RJCT --reason AC04` answers a payment as the other bank would, through the same door. It never runs by itself, needs `NOVABANK_SIMULATOR=true` (on in Docker Compose and with DEBUG) and records who ran it.
- **`POST /api/network/pacs002/` takes another bank's answer as `application/xml`**, for an operator with the `deliver_pacs002` permission only (anonymous 401, customers 403), never for their own payment. Answers: 200 `applied`, `noted`, `duplicate` or `no_effect`; 409 `contradicts_final_status`, `reason_conflict`, `msg_id_reused`; 400 `unknown_status`, `unknown_payment`, `message_invalid`; 413 over 64 KB, checked before the body is read; 415 for anything but XML. A repeated message gets its first answer again.
- **The operator account** (`operator@novabank.example`) is created at start-up by `create_operator` only if `NOVABANK_OPERATOR_PASSWORD` is set, with Django's password rules; it can deliver answers and view payments and messages, nothing else, and is never a superuser or staff (so no admin site, which has no login limit). Removing the password switches it off and ends its sessions; a new password, or switching it on again, ends any left. There is no default password. If a customer already holds that address, the command leaves them alone and the bank still starts, with no operator.
- **The payment API shows `settlement_date`, `status_changed_at` and `rejection`**: one of `account_not_found`, `account_closed`, `account_blocked`, `technical_problem` or `not_accepted`. Never the raw code: a compliance rejection (RR04) looks exactly like MS03 or an unknown code, in the detail, the list and a replay.
- **Payments page (`/payments`, nav link "Payments"):** every payment, newest first, in pages of 20: Dubai date and time, payee, reference, account, amount and status ("On its way", "Completed", "Not accepted, refunded"). A payment on its way to another bank says when it is expected; a rejected one says why in one of five neutral sentences and where the money went back. On a phone each payment is a stacked row.
- The statement can be filtered on **Refund**. The confirmation after sending says when a payment to another bank is expected, and a repeat of a request whose payment was since refused says "Not accepted, refunded" with the reason, never "sent".

- **AED 2.00 fee on a payment to another UAE bank** (`NOVABANK["LOCAL_TRANSFER_FEE"]`); own-account and NovaBank payments stay free. The account needs the amount plus the fee ("You need AED 102.00 for this payment, including the AED 2.00 fee."). The fee is its own `FEE` statement line ("Transfer fee TRF…"), written after the amount so it shows on top; it is not in the pacs.008 amount (`ChrgBr` stays `SLEV`) and counts towards neither limit. A repeated request never charges it again.
- **The fee comes back only when a system failure stopped the payment** (the stored cause `SYSTEM`), as a second refund line (`…FR`) after the amount, in the same transaction. Any other reason, an unknown code included, keeps it. Payments made before this release have fee 0.00 and get none back. The database refuses a fee without its line, a fee refund without a system failure, a system failure without its fee refund, and a fee line that is another line of the payment.
- The payment API shows `fee` and `fee_refunded` (true, false, or null when not rejected or free); beneficiaries show `transfer_fee`.
- **The fee on screen.** The review step shows Amount, Fee and Total for a payment to another bank ("The fee is returned only if a system failure stops the payment."), and "Free" between your own accounts or to a NovaBank customer. Too little money for amount plus fee says what is needed before anything is sent. After a rejection the screens say whether the fee came back: "AED 100.00 and the AED 2.00 fee are back in Everyday." or "AED 100.00 is back in Everyday. The AED 2.00 fee isn't returned."
- **One email when the other bank's answer changes a payment** ("NovaBank: your payment is complete" or "NovaBank: your payment wasn't accepted"), with the screen's words, sent after the database commit. A repeated, flagged or interim answer sends none; a rolled-back one sends none; a mail server that is down is logged and never undoes the result. RR04, MS03 and an unknown code give identical emails.
- **Late payments:** a payment still on its way at 00:00 Dubai after its settlement date shows "This is taking longer than usual and we don't have the result yet. Please don't send it again." (`is_late` in the API). A label only: nothing is refunded or resent by time.
- **Staff review in the admin, read-only:** payments (filters: late, status, cause, so `UNCLASSIFIED` reasons are one click away), network messages (filter: flagged or refused) and statement lines. An account's balance, IBAN, owner and currency can no longer be edited in the admin, and accounts can't be added there. Sending email gives up after 10 seconds (`EMAIL_TIMEOUT`), so a hung mail server can't hold a request.
- **`python manage.py reconcile [--date YYYY-MM-DD]`** (yesterday in Dubai by default), read-only, exit code 1 on any difference: for every payment to another bank made or finalised that day, debit = amount, fee line = the stored fee, one refund of the same amount, a fee refund only and always after a system failure, a final status with its applied pacs.002, a stored pacs.008; and every refund and fee line of the day belongs to a payment.

### Security
- **Nobody can register with an `@novabank.example` address**, so no customer can take the operator's.
- **A new password ends every session made with the old one** (`CHECK_REVOKE_TOKEN`): access tokens stop working at once.
- **The login limit can no longer be reset with a made-up `X-Forwarded-For` header.** The API trusts the header only behind the number of proxies in `NOVABANK_TRUSTED_PROXIES` (0 by default; 1 in Docker Compose), and nginx now replaces the header with the real client address instead of adding to it.
- The answer endpoint accepts `application/xml` with a charset or in capitals, and refuses a Content-Length that isn't a plain number with 400 instead of failing with 500.

### Tests
- Another customer's payment, and its pacs.008, answer 404 exactly like a payment that doesn't exist.
- Parallel deliveries on Postgres (the same system failure five times refunds amount and fee once and sends one email; accepted and rejected at once, exactly one wins; a rejection during a payment from the same account and during an incoming one never deadlocks), green 10 times in a row.

- The smoke test also plays the other bank when `NOVABANK_OPERATOR_PASSWORD` is set (CI makes a random one per run): a customer can't deliver an answer, AB08 gives AED 1.00 and the AED 2.00 fee back with an email, AC01 gives AED 1.00 back and keeps the fee (34 checks).

Slices 3 to 9 of the 4-16 Dec plan (F2, F4, F3). Migrations `banking/0003`, `payments/0004` and `0005` were run on a Postgres volume filled by 1.2.3, and 1.2.3 still runs on the new schema (every new column is nullable or has a database default), so a rollback of the code alone is safe. After such a rollback, 1.2.3's `seed --reset` fails on payments with stored messages: delete those messages first. Migration `payments/0007` (the fee) keeps old code able to pay, but **don't process rejections while rolled back**: old code doesn't give the fee back, so the database refuses a system-failure rejection of a payment that carried a fee. Nothing moves, and the message can be delivered again after rolling forward.

## [1.2.3] - 2026-12-07

### Fixed
- **A long remark no longer breaks a payment on Postgres (D-1).** The statement line is `Transfer to <payee>: <remark>`, and both may be 140 characters, but the line was stored in 140. On Postgres a remark of 116 characters to an 11-character payee gave a 500 (seen before the fix); SQLite doesn't enforce the length, so tests there never noticed. Statement text is now up to 320 characters and the counterparty up to 150, the longest customer name (migration `banking/0002`). The same 140 limit on a transfer's creditor name broke own-account transfers for customers with names of 141 to 150 characters; it is now 150 too (`payments/0002`, found in review). Both migrations only widen columns; rolling them back would need longer texts cut first. New tests check the remark at 115, 116 and 140, the longest name with the longest remark, a 150-character customer name both ways, and that every saved value fits its column on both databases.
- **An IBAN typed in Arabic-Indic digits is refused (D-3).** `\d` accepts any Unicode digit, so the same IBAN could be saved twice, once in each script. The rule is now `AE` + 21 digits 0-9.
- **Text a payment message can't carry is refused (D-2).** Remarks, payee names and nicknames, and new customers' names refuse control characters (tab and line breaks too), invisible format characters such as right-to-left overrides and zero-width spaces, private-use and unassigned code points, and line separators: "Use letters, numbers and punctuation only, on one line." A U+0001 in a remark was accepted, and the payment's message could then not be built: `GET …/pacs008/` gave a 500. The zero-width joiner and non-joiner stay allowed, because Arabic and Persian need them. A line break at the end is trimmed, not refused. One rule for all of them, `core/text.py`; the migrations only record the validators.
- **New customers' names are at most 140 characters**, the length of a name in a payment message. Older names up to 150 still pay: the message cuts them to 140.
- **The AED 10,000 limit for a new payee follows the IBAN, not the payee record (D-4).** Deleting a payee and adding it again gave a fresh AED 10,000. The limit now counts everything sent to that IBAN in the last 24 hours, through any payee record.
- **A NovaBank IBAN with no account behind it is refused (D-5)**, with the same code and text as a frozen account (`destination_unavailable`), so the answer doesn't tell which one it is. Before, it was sent to "another bank" as a LOCAL payment that could never arrive.
- **No money moves for a payment to another bank whose message would fail the schema.** The message is built and validated before the transfer is saved; if it fails, the debit is rolled back and the customer reads `payment_message_invalid`. The only known cause is a payee saved before this release with Arabic-Indic digits. The log names the payment and the schema errors, without the failing value (an IBAN or a name).
- Names and remarks saved before this release lose characters XML can't carry when the message is built, and an empty remark is left out instead of giving an invalid `<Ustrd>`.
- The transfer page shows the bank's message for the remarks field.

Known and accepted: a customer can still tell an active NovaBank account from a missing or frozen one (an amount too large gets `insufficient_funds` from an active one), but only for an IBAN they already know; account numbers are random.

Found by the BA's requirements review on 2026-12-02; slices 1 and 2 of the 4-16 Dec plan. Code review and a security review added the format-character rule, the log redaction and the empty-remark case.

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

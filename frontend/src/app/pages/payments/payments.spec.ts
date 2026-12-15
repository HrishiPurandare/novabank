import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  TestRequest,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter, withComponentInputBinding } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';

import { Account, Page, Rejection, Transfer } from '../../core/models';
import { Payments } from './payments';

const EVERYDAY: Account = {
  id: 1,
  iban: 'AE769991043321819600133',
  iban_display: 'AE76 9991 0433 2181 9600 133',
  type: 'CURRENT',
  type_label: 'Everyday Current Account',
  nickname: 'Everyday',
  currency: 'AED',
  balance: '18240.15',
  status: 'ACTIVE',
  opened_at: '2026-08-24T08:00:00+04:00',
};

const ACCOUNTS = { count: 1, next: null, previous: null, results: [EVERYDAY] };

const payment = (overrides: Partial<Transfer> = {}): Transfer => ({
  id: 7,
  reference: 'TRF261208AB12CD34',
  uetr: '3f2504e0-4f89-41d3-9a0c-0305e82c3301',
  kind: 'LOCAL',
  status: 'PENDING',
  from_account: 1,
  to_account: null,
  beneficiary: 10,
  creditor_name: 'Rohit Patil',
  creditor_iban: 'AE070331234567890123456',
  amount: '250.00',
  currency: 'AED',
  remarks: '',
  created_at: '2026-12-08T21:30:00Z', // 01:30 on 9 Dec in Dubai
  settlement_date: '2026-12-09',
  status_changed_at: '2026-12-08T21:30:00Z',
  rejection: null,
  fee: '0.00',
  fee_refunded: null,
  is_late: false,
  ...overrides,
});

const page = (results: Transfer[], extra: Partial<Page<Transfer>> = {}): Page<Transfer> => ({
  count: results.length,
  next: null,
  previous: null,
  results,
  ...extra,
});

describe('Payments page', () => {
  let harness: RouterTestingHarness;
  let http: HttpTestingController;
  let router: Router;

  const root = () => harness.routeNativeElement!;
  const el = (testId: string): HTMLElement | null =>
    root().querySelector(`[data-testid="${testId}"]`);
  const text = (testId: string) => el(testId)?.textContent?.trim().replace(/\s+/g, ' ');
  const rows = () => root().querySelectorAll<HTMLElement>('[data-test-role="payment"]');
  const cell = (row: HTMLElement, testId: string) =>
    row.querySelector(`[data-testid="${testId}"]`)?.textContent?.trim().replace(/\s+/g, ' ');
  const paymentsRequest = (): TestRequest => http.expectOne((req) => req.url === '/api/transfers/');

  async function open(url = '/payments') {
    await harness.navigateByUrl(url);
    await harness.fixture.whenStable();
  }

  async function flush(req: TestRequest, body: object) {
    req.flush(body);
    await harness.fixture.whenStable();
  }

  /** Opens the page and answers both requests. */
  async function openWith(results: Page<Transfer>, url = '/payments') {
    await open(url);
    await flush(http.expectOne('/api/accounts/'), ACCOUNTS);
    await flush(paymentsRequest(), results);
  }

  beforeEach(async () => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([{ path: 'payments', component: Payments }], withComponentInputBinding()),
      ],
    });
    http = TestBed.inject(HttpTestingController);
    router = TestBed.inject(Router);
    harness = await RouterTestingHarness.create();
  });

  afterEach(() => http.verify());

  it('lists my payments as the API orders them (newest first), in Dubai time', async () => {
    await openWith(
      page([
        payment(),
        payment({
          id: 6,
          reference: 'TRF261201OWN00001',
          kind: 'OWN',
          status: 'COMPLETED',
          to_account: 2,
          beneficiary: null,
          creditor_name: 'Priya Deshpande',
          amount: '1000',
          created_at: '2026-12-01T08:00:00Z',
          settlement_date: null,
        }),
      ]),
    );
    expect(rows()).toHaveLength(2);
    const [first, second] = rows();
    expect(cell(first, 'payment-date')).toBe('9 Dec 2026, 01:30');
    expect(cell(first, 'payment-payee')).toBe('Rohit Patil');
    expect(cell(first, 'payment-reference')).toBe('TRF261208AB12CD34');
    expect(cell(first, 'payment-from')).toBe('Everyday');
    expect(cell(first, 'payment-amount')).toBe('AED 250.00');
    expect(cell(second, 'payment-reference')).toBe('TRF261201OWN00001');
    expect(cell(second, 'payment-amount')).toBe('AED 1,000.00');
    expect(text('payments-count')).toContain('2 payments');
  });

  it.each([
    ['PENDING', 'On its way', 'status-pending'],
    ['COMPLETED', 'Completed', 'status-active'],
    ['REJECTED', 'Not accepted, refunded', 'status-locked'],
  ] as const)('shows %s as "%s"', async (status, words, css) => {
    await openWith(
      page([payment({ status, rejection: status === 'REJECTED' ? 'not_accepted' : null })]),
    );
    const badge = rows()[0].querySelector('[data-testid="payment-status"]')!;
    expect(badge.textContent!.trim()).toBe(words);
    expect(badge.classList).toContain(css);
  });

  it('a payment on its way says when the other bank should have it', async () => {
    await openWith(page([payment()]));
    expect(cell(rows()[0], 'payment-expected')).toBe('Expected by Wed 9 Dec');
  });

  it('a finished payment has no expected date', async () => {
    await openWith(page([payment({ status: 'COMPLETED' })]));
    expect(rows()[0].querySelector('[data-testid="payment-expected"]')).toBeNull();
  });

  it.each([
    [
      'account_not_found',
      "The other bank couldn't find this account. Check the IBAN with the person you're paying.",
    ],
    ['account_closed', 'The account you paid is closed.'],
    ['account_blocked', "The other bank can't accept money for this account."],
    [
      'technical_problem',
      'A technical problem stopped this payment. Nothing is wrong with your details.',
    ],
    ['not_accepted', "The other bank didn't accept this payment."],
  ] as const)('a rejection for %s says why and where the money went', async (rejection, why) => {
    await openWith(page([payment({ status: 'REJECTED', rejection: rejection as Rejection })]));
    expect(cell(rows()[0], 'payment-reason')).toBe(`${why} AED 250.00 is back in Everyday.`);
  });

  it.each([
    [true, 'AED 250.00 and the AED 2.00 fee are back in Everyday.'],
    [false, "AED 250.00 is back in Everyday. The AED 2.00 fee isn't returned."],
    [null, 'AED 250.00 is back in Everyday.'],
  ] as const)('fee_refunded=%s: says what happened to the fee', async (back, says) => {
    await openWith(
      page([
        payment({ status: 'REJECTED', rejection: 'not_accepted', fee: '2.00', fee_refunded: back }),
      ]),
    );
    expect(cell(rows()[0], 'payment-reason')).toBe(
      `The other bank didn't accept this payment. ${says}`,
    );
  });

  it('a late payment shows the late text instead of the expected date', async () => {
    await openWith(page([payment({ is_late: true })]));
    expect(cell(rows()[0], 'payment-status')).toBe('On its way');
    expect(cell(rows()[0], 'payment-late')).toBe(
      "This is taking longer than usual and we don't have the result yet. Please don't send it again.",
    );
    expect(rows()[0].querySelector('[data-testid="payment-expected"]')).toBeNull();
  });

  it('without the account names it still says the money is back', async () => {
    await open();
    http.expectOne('/api/accounts/').flush(null, { status: 500, statusText: 'x' });
    await flush(
      paymentsRequest(),
      page([payment({ status: 'REJECTED', rejection: 'account_closed' })]),
    );
    expect(cell(rows()[0], 'payment-reason')).toBe(
      'The account you paid is closed. AED 250.00 is back in your account.',
    );
    expect(cell(rows()[0], 'payment-from')).toBe('');
  });

  it('says so when there are no payments yet', async () => {
    await openWith(page([]));
    expect(text('payments-empty')).toBe("You haven't sent any payments yet.");
    expect(el('payments-table')).toBeNull();
  });

  it('a load error offers to try again', async () => {
    await open();
    await flush(http.expectOne('/api/accounts/'), page([]));
    paymentsRequest().flush(null, { status: 500, statusText: 'x' });
    await harness.fixture.whenStable();
    expect(text('payments-error')).toBe("We couldn't load your payments.");
    el('payments-retry')!.click();
    await harness.fixture.whenStable();
    await flush(paymentsRequest(), page([payment()]));
    expect(rows()).toHaveLength(1);
    expect(el('payments-error')).toBeNull();
  });

  it('pages through the list with the page in the URL', async () => {
    await openWith(page([payment()], { count: 45, next: '/api/transfers/?page=2' }));
    expect(text('page-info')).toBe('Page 1 of 3');
    el('page-next')!.click();
    await harness.fixture.whenStable();
    expect(router.url).toBe('/payments?page=2');
    const req = paymentsRequest();
    expect(req.request.params.get('page')).toBe('2');
    await flush(
      req,
      page([payment({ id: 1 })], {
        count: 45,
        next: '/api/transfers/?page=3',
        previous: '/api/transfers/',
      }),
    );
    expect(text('page-info')).toBe('Page 2 of 3');
    el('page-prev')!.click();
    await harness.fixture.whenStable();
    expect(router.url).toBe('/payments');
    await flush(paymentsRequest(), page([payment()], { count: 45 }));
  });

  it('filters by status, with the filter in the URL, starting again from page 1', async () => {
    await openWith(page([payment()], { count: 45 }), '/payments?page=2');
    expect(el('filter-all')!.getAttribute('aria-current')).toBe('true');
    el('filter-PENDING')!.click();
    await harness.fixture.whenStable();
    expect(router.url).toBe('/payments?status=PENDING');
    const req = paymentsRequest();
    expect(req.request.params.get('status')).toBe('PENDING');
    expect(req.request.params.get('page')).toBeNull();
    await flush(req, page([payment()]));
    expect(el('filter-PENDING')!.getAttribute('aria-current')).toBe('true');
    expect(el('filter-all')!.getAttribute('aria-current')).toBeNull();
  });

  it('keeps the filter while paging', async () => {
    await openWith(
      page([payment()], { count: 45, next: '/api/transfers/?page=2&status=COMPLETED' }),
      '/payments?status=COMPLETED',
    );
    el('page-next')!.click();
    await harness.fixture.whenStable();
    expect(router.url).toBe('/payments?status=COMPLETED&page=2');
    const req = paymentsRequest();
    expect(req.request.params.get('status')).toBe('COMPLETED');
    await flush(req, page([payment()], { count: 45 }));
  });

  it('treats an unknown status in the URL as "All"', async () => {
    await open('/payments?status=toString');
    await flush(http.expectOne('/api/accounts/'), ACCOUNTS);
    const req = paymentsRequest();
    expect(req.request.params.has('status')).toBe(false);
    await flush(req, page([payment()]));
    expect(el('filter-all')!.getAttribute('aria-current')).toBe('true');
  });

  it('says when no payment has the chosen status', async () => {
    await openWith(page([]), '/payments?status=REJECTED');
    expect(text('payments-empty')).toBe('No payments with this status.');
  });

  it('a slow answer for the page I left can never replace the page I am on', async () => {
    await open();
    await flush(http.expectOne('/api/accounts/'), ACCOUNTS);
    const slow = paymentsRequest(); // page 1, not answered yet
    await router.navigateByUrl('/payments?page=2');
    await harness.fixture.whenStable();
    expect(slow.cancelled).toBe(true);
    await flush(
      paymentsRequest(),
      page([payment({ reference: 'TRF261101PAGE0002' })], { count: 21 }),
    );
    expect(cell(rows()[0], 'payment-reference')).toBe('TRF261101PAGE0002');
  });

  it.each(['0', '-1', '1.5', 'abc'])('ignores page=%s in the URL', async (value) => {
    await open(`/payments?page=${value}`);
    await flush(http.expectOne('/api/accounts/'), page([]));
    const req = paymentsRequest();
    expect(req.request.params.has('page')).toBe(false);
    await flush(req, page([]));
  });

  it('a page past the end offers the first page', async () => {
    await open('/payments?page=9');
    await flush(http.expectOne('/api/accounts/'), page([]));
    paymentsRequest().flush({ detail: 'Invalid page.' }, { status: 404, statusText: 'x' });
    await harness.fixture.whenStable();
    expect(text('payments-no-such-page')).toContain("That page doesn't exist.");
    el('first-page')!.click();
    await harness.fixture.whenStable();
    expect(router.url).toBe('/payments');
    await flush(paymentsRequest(), page([]));
  });
});

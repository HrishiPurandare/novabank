import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { Account, Transfer } from '../../core/models';
import { Accounts, totalsByCurrency } from './accounts';

const account = (overrides: Partial<Account>): Account => ({
  id: 1,
  iban: 'AE769991043321819600133',
  iban_display: 'AE76 9991 0433 2181 9600 133',
  type: 'CURRENT',
  type_label: 'Everyday Current Account',
  nickname: 'Everyday',
  currency: 'AED',
  balance: '32079.82',
  status: 'ACTIVE',
  opened_at: '2026-08-24T08:00:00+04:00',
  ...overrides,
});

describe('Accounts page', () => {
  let fixture: ComponentFixture<Accounts>;
  let http: HttpTestingController;
  const text = (testId: string) =>
    fixture.nativeElement.querySelector(`[data-testid="${testId}"]`)?.textContent?.trim();

  beforeEach(async () => {
    TestBed.configureTestingModule({
      imports: [Accounts],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    });
    http = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(Accounts);
    await fixture.whenStable();
  });

  afterEach(() => {
    http.match('/api/transfers/'); // the recent-payments panel's own call; its tests answer it
    http.verify();
  });

  async function respond(results: Account[]) {
    http
      .expectOne('/api/accounts/')
      .flush({ count: results.length, next: null, previous: null, results });
    await fixture.whenStable();
  }

  it('shows a loading state first', () => {
    expect(text('accounts-loading')).toContain('Loading');
    http.expectOne('/api/accounts/');
  });

  it('lists each account with its balance formatted exactly', async () => {
    await respond([
      account({}),
      account({
        id: 2,
        type: 'SAVINGS',
        type_label: 'Smart Savings Account',
        nickname: '',
        balance: '5643.8',
      }),
    ]);
    const rows = fixture.nativeElement.querySelectorAll('[data-test-role="account"]');
    expect(rows.length).toBe(2);
    expect(rows[0].querySelector('[data-testid="account-balance"]').textContent.trim()).toBe(
      'AED 32,079.82',
    );
    expect(rows[1].querySelector('[data-testid="account-name"]').textContent.trim()).toBe(
      'Smart Savings Account',
    );
    expect(rows[1].querySelector('[data-testid="account-balance"]').textContent.trim()).toBe(
      'AED 5,643.80',
    );
  });

  it('marks a frozen account', async () => {
    await respond([account({ status: 'FROZEN' })]);
    expect(text('account-frozen')).toBe('Frozen');
  });

  it('says "1 account", not "1 accounts"', async () => {
    // Found by the Playwright suite (playwright-ts-sdet-framework, accounts.spec.ts).
    await respond([account({})]);
    expect(text('total-AED')).toContain('(1 account)');
  });

  it('has an empty state', async () => {
    await respond([]);
    expect(text('accounts-empty')).toContain("don't have any accounts");
  });

  it('shows an error with a retry that works', async () => {
    http.expectOne('/api/accounts/').flush(null, { status: 500, statusText: 'Server Error' });
    await fixture.whenStable();
    expect(text('accounts-error')).toContain("couldn't load");
    fixture.nativeElement.querySelector('[data-testid="accounts-retry"]').click();
    await respond([account({})]);
    expect(text('account-balance')).toBe('AED 32,079.82');
  });

  it('shows the exact total and links each account to its statement', async () => {
    await respond([
      account({ balance: '0.10' }),
      account({ id: 2, balance: '0.20' }), // as floats: 0.30000000000000004
      account({ id: 3, balance: '18240.15', status: 'FROZEN' }), // frozen money is still yours
    ]);
    expect(text('total-amount')).toBe('AED 18,240.45');
    expect(text('total-AED')).toContain('3 accounts');
    const link = fixture.nativeElement.querySelector(
      '[data-testid="account-2"] [data-testid="account-name"]',
    );
    expect(link.getAttribute('href')).toBe('/accounts/2');
  });
});

describe('Accounts page: recent payments and quick actions', () => {
  let fixture: ComponentFixture<Accounts>;
  let http: HttpTestingController;
  const root = () => fixture.nativeElement as HTMLElement;
  const all = (testId: string) => [...root().querySelectorAll(`[data-testid="${testId}"]`)];
  const text = (testId: string) =>
    root().querySelector(`[data-testid="${testId}"]`)?.textContent?.trim().replace(/\s+/g, ' ');

  const payment = (id: number, overrides: Partial<Transfer> = {}): Transfer =>
    ({
      id,
      reference: `TRF2612120000${id}`,
      kind: 'LOCAL',
      status: 'COMPLETED',
      from_account: 1,
      beneficiary: 4,
      creditor_name: `Payee ${id}`,
      amount: '100.00',
      currency: 'AED',
      created_at: '2026-12-12T08:00:00Z',
      ...overrides,
    }) as Transfer;

  beforeEach(async () => {
    TestBed.configureTestingModule({
      imports: [Accounts],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    });
    http = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(Accounts);
    await fixture.whenStable();
    http.expectOne('/api/accounts/').flush({
      count: 2,
      next: null,
      previous: null,
      results: [account({}), account({ id: 2, status: 'FROZEN', nickname: 'Old' })],
    });
    await fixture.whenStable();
  });

  afterEach(() => http.verify());

  async function payments(results: Transfer[] | null) {
    const req = http.expectOne('/api/transfers/');
    if (results === null) req.flush(null, { status: 500, statusText: 'x' });
    else req.flush({ count: results.length, next: null, previous: null, results });
    await fixture.whenStable();
  }

  it('shows the 5 newest payments with their status, and a link to all of them', async () => {
    await payments([1, 2, 3, 4, 5, 6].map((id) => payment(id)).concat());
    expect(all('recent-payment')).toHaveLength(5);
    expect(text('recent-payment')).toContain('Payee 1');
    expect(text('recent-payment')).toContain('AED 100.00');
    expect(text('recent-payment')).toContain('Completed');
    expect(root().querySelector('[data-testid="recent-all"]')!.getAttribute('href')).toBe(
      '/payments',
    );
  });

  it('labels a refused payment in the words of the Payments page', async () => {
    await payments([payment(1, { status: 'REJECTED' }), payment(2, { status: 'PENDING' })]);
    const [refused, waiting] = all('recent-payment');
    expect(refused.textContent).toContain('Not accepted, refunded');
    expect(waiting.textContent).toContain('On its way');
  });

  it('offers to send money when there are no payments yet', async () => {
    await payments([]);
    expect(text('recent-empty')).toContain('No payments yet.');
    expect(root().querySelector('[data-testid="recent-send"]')!.getAttribute('href')).toBe(
      '/transfer',
    );
  });

  it('keeps the accounts when recent payments cannot be loaded', async () => {
    await payments(null);
    expect(text('recent-error')).toBe("We couldn't load your recent payments.");
    expect(all('account-balance')).toHaveLength(2);
  });

  it('shows the year with each recent payment', async () => {
    await payments([payment(1, { created_at: '2025-12-31T08:00:00Z' })]);
    expect(text('recent-payment')).toContain('31 Dec 2025, 12:00');
  });
  it('offers "Send from this account" on active accounts only', async () => {
    await payments([]);
    const send = root().querySelector('[data-testid="account-1"] [data-testid="account-send"]')!;
    expect(send.textContent!.trim()).toBe('Send from this account');
    expect(send.getAttribute('href')).toBe('/transfer?from=1');
    expect(
      root().querySelector('[data-testid="account-2"] [data-testid="account-send"]'),
    ).toBeNull();
  });
});

describe('totalsByCurrency', () => {
  it('never adds different currencies together', () => {
    const aed = account({ balance: '100.00' });
    const usd = account({ id: 2, currency: 'USD', balance: '50.00' });
    expect(totalsByCurrency([aed, usd, aed])).toEqual([
      { currency: 'AED', amount: '200.00', accounts: 2 },
      { currency: 'USD', amount: '50.00', accounts: 1 },
    ]);
    expect(totalsByCurrency([])).toEqual([]);
  });
});

describe('Accounts page: Try again after both requests fail', () => {
  it('loads the recent payments again too', async () => {
    TestBed.configureTestingModule({
      imports: [Accounts],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    });
    const http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(Accounts);
    const root = fixture.nativeElement as HTMLElement;
    await fixture.whenStable();
    http.expectOne('/api/accounts/').flush(null, { status: 500, statusText: 'x' });
    http.expectOne('/api/transfers/').flush(null, { status: 500, statusText: 'x' });
    await fixture.whenStable();

    (root.querySelector('[data-testid="accounts-retry"]') as HTMLElement).click();
    http
      .expectOne('/api/accounts/')
      .flush({ count: 1, next: null, previous: null, results: [account({})] });
    http.expectOne('/api/transfers/').flush({
      count: 1,
      next: null,
      previous: null,
      results: [
        {
          id: 1,
          reference: 'TRF261212000001',
          kind: 'LOCAL',
          status: 'COMPLETED',
          from_account: 1,
          beneficiary: 4,
          creditor_name: 'Payee 1',
          amount: '100.00',
          currency: 'AED',
          created_at: '2026-12-12T08:00:00Z',
        },
      ],
    });
    await fixture.whenStable();

    expect(root.querySelector('[data-testid="recent-error"]')).toBeNull();
    expect(root.querySelectorAll('[data-testid="recent-payment"]')).toHaveLength(1);
    http.verify();
  });
});

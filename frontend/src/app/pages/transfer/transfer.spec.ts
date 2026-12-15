import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  TestRequest,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { Account, Beneficiary, Transfer as TransferResult } from '../../core/models';
import { IDEMPOTENCY_KEY, Transfer } from './transfer';

const account = (overrides: Partial<Account>): Account => ({
  id: 1,
  iban: 'AE769991043321819600133',
  iban_display: 'AE76 9991 0433 2181 9600 133',
  type: 'CURRENT',
  type_label: 'Everyday Current Account',
  nickname: 'Everyday',
  currency: 'AED',
  balance: '1000.00',
  status: 'ACTIVE',
  opened_at: '2026-08-24T08:00:00+04:00',
  ...overrides,
});

const ACCOUNTS = [
  account({}),
  account({ id: 2, nickname: 'Rainy day', type: 'SAVINGS', balance: '500.00' }),
  account({ id: 3, nickname: 'Old account', status: 'FROZEN', balance: '9999.00' }),
];

const beneficiary = (overrides: Partial<Beneficiary>): Beneficiary => ({
  id: 10,
  name: 'Aniket Kulkarni',
  iban: 'AE070331234567890123456',
  iban_display: 'AE07 0331 2345 6789 0123 456',
  nickname: '',
  status: 'ACTIVE',
  created_at: '2026-11-20T08:00:00+04:00',
  activated_at: '2026-11-20T08:05:00+04:00',
  transfer_fee: '2.00',
  ...overrides,
});

const BENEFICIARIES = [
  beneficiary({}),
  beneficiary({ id: 11, name: 'Pending Person', status: 'PENDING' }),
];

const result = (overrides: Partial<TransferResult> = {}): TransferResult => ({
  id: 99,
  reference: 'TRF261123AB12CD34',
  uetr: '5b8a6e1c-0000-4000-8000-000000000000',
  kind: 'OWN',
  status: 'COMPLETED',
  from_account: 1,
  to_account: 2,
  beneficiary: null,
  creditor_name: 'Priya Deshpande',
  creditor_iban: 'AE769991043321819600134',
  amount: '250.00',
  currency: 'AED',
  remarks: '',
  created_at: '2026-11-23T09:00:00+04:00',
  settlement_date: null,
  status_changed_at: '2026-11-23T09:00:00+04:00',
  rejection: null,
  fee: '0.00',
  fee_refunded: null,
  is_late: false,
  ...overrides,
});

describe('Transfer page', () => {
  let fixture: ComponentFixture<Transfer>;
  let http: HttpTestingController;
  let keys: number;

  const el = <T extends HTMLElement = HTMLElement>(testId: string) =>
    fixture.nativeElement.querySelector(`[data-testid="${testId}"]`) as T | null;
  const text = (testId: string) => el(testId)?.textContent?.trim().replace(/\s+/g, ' ');

  async function stable() {
    await fixture.whenStable();
  }

  async function type(testId: string, value: string) {
    const input = el<HTMLInputElement>(testId)!;
    input.value = value;
    input.dispatchEvent(new Event('input'));
    input.dispatchEvent(new Event('blur'));
    await stable();
  }

  async function choose(testId: string, index: number) {
    const select = el<HTMLSelectElement>(testId)!;
    select.selectedIndex = index;
    select.dispatchEvent(new Event('change'));
    await stable();
  }

  async function click(testId: string) {
    el(testId)!.click();
    await stable();
  }

  async function open(beneficiaryParam?: string, fromParam?: string) {
    fixture = TestBed.createComponent(Transfer);
    if (beneficiaryParam) fixture.componentRef.setInput('beneficiary', beneficiaryParam);
    if (fromParam) fixture.componentRef.setInput('from', fromParam);
    await stable();
    http
      .expectOne('/api/accounts/')
      .flush({ count: 3, next: null, previous: null, results: ACCOUNTS });
    http
      .expectOne('/api/beneficiaries/')
      .flush({ count: 2, next: null, previous: null, results: BENEFICIARIES });
    await stable();
  }

  function transferRequest(): TestRequest {
    return http.expectOne((req) => req.method === 'POST' && req.url === '/api/transfers/');
  }

  /** After a successful transfer the page reloads balances. */
  function answerBalances() {
    http
      .expectOne('/api/accounts/')
      .flush({ count: 3, next: null, previous: null, results: ACCOUNTS });
  }

  beforeEach(() => {
    keys = 0;
    TestBed.configureTestingModule({
      imports: [Transfer],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: IDEMPOTENCY_KEY, useValue: () => `key-${++keys}` },
      ],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.match('/api/limits/'); // the hint's own call; tests about it answer it themselves
    http.verify();
  });

  it("shows the customer's own daily limit and what is left today", async () => {
    await open();
    http.expectOne('/api/limits/').flush({
      daily_limit: '10000.00',
      used_today: '7500.00',
      left_today: '2500.00',
      maximum: '250000.00',
      scheduled: null,
    });
    await stable();
    expect(text('transfer-limit-hint')).toBe(
      "Daily limit AED 10,000.00: you can send AED 2,500.00 more today (transfers between your accounts don't count).",
    );
    expect((fixture.nativeElement as HTMLElement).textContent).not.toContain('AED 50,000');
  });

  it('leaves the limit out of the hint, never the form, when it cannot be loaded', async () => {
    await open();
    http.expectOne('/api/limits/').flush(null, { status: 500, statusText: 'x' });
    await stable();
    expect(el('transfer-limit-hint')).toBeNull();
    expect(el('transfer-review')).not.toBeNull();
  });

  it('refreshes what is left today after a send, and after a refusal', async () => {
    const limits = (left: string) => ({
      daily_limit: '10000.00',
      used_today: '0.00',
      left_today: left,
      maximum: '250000.00',
      scheduled: null,
    });
    await open();
    http.expectOne('/api/limits/').flush(limits('10000.00'));
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(result());
    answerBalances();
    http.expectOne('/api/limits/').flush(limits('9750.00'));
    await stable();
    await click('transfer-another');
    expect(text('transfer-limit-hint')).toContain('you can send AED 9,750.00 more today');

    await type('transfer-amount', '300'); // the bank refuses it (in this test) for the daily limit
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      { code: 'daily_limit_exceeded', detail: 'This would exceed your daily limit.' },
      { status: 400, statusText: 'x' },
    );
    http.expectOne('/api/limits/').flush(limits('500.00'));
    await stable();
    expect(text('transfer-limit-hint')).toContain('you can send AED 500.00 more today');
  });

  it('offers only active accounts and confirmed beneficiaries', async () => {
    await open();
    const from = [...el<HTMLSelectElement>('transfer-from')!.options].map((o) => o.text.trim());
    expect(from).toEqual(['Everyday · AED 1,000.00', 'Rainy day · AED 500.00']); // not the frozen one
    // "To" never offers the account money is coming from.
    expect(
      [...el<HTMLSelectElement>('transfer-to-account')!.options].map((o) => o.text.trim()),
    ).toEqual(['Rainy day']);
    await click('dest-beneficiary');
    const payees = [...el<HTMLSelectElement>('transfer-beneficiary')!.options].map((o) => o.text);
    expect(payees).toHaveLength(1);
    expect(payees[0]).toContain('Aniket Kulkarni'); // not the one still waiting for its code
  });

  it('preselects the beneficiary from the "Send money" link', async () => {
    await open('10');
    expect(el<HTMLInputElement>('dest-beneficiary')!.checked).toBe(true);
  });

  it('preselects the account from the "Send from this account" link', async () => {
    await open(undefined, '2');
    const from = el<HTMLSelectElement>('transfer-from')!;
    expect(from.options[from.selectedIndex].text).toContain('Rainy day');
  });

  it('ignores a frozen or unknown account in the link', async () => {
    await open(undefined, '3');
    const from = el<HTMLSelectElement>('transfer-from')!;
    expect(from.selectedIndex).toBe(0); // the first active account, not the frozen one
  });

  it('shows "enter an amount" when Review is clicked with no amount', async () => {
    await open();
    await click('transfer-review');
    expect(text('transfer-amount-error')).toBe('Enter an amount.');
    expect(el('transfer-summary')).toBeNull();
  });

  it.each([
    ['abc', 'Enter an amount like 250 or 250.50.'],
    ['10.555', 'Enter an amount like 250 or 250.50.'],
    ['-5', 'Enter an amount like 250 or 250.50.'],
    ['0.00', 'The amount must be more than zero.'],
    ['1000.01', 'That is more than the available balance.'],
  ])('refuses %s before calling the API', async (amount, message) => {
    await open();
    await type('transfer-amount', amount);
    await click('transfer-review');
    expect(text('transfer-amount-error')).toBe(message);
    expect(el('transfer-summary')).toBeNull();
  });

  it('to another bank: shows amount, fee and total, and when the fee comes back', async () => {
    await open('10');
    await type('transfer-amount', '100');
    await click('transfer-review');
    expect(text('summary-amount')).toBe('AED 100.00');
    expect(text('summary-fee')).toBe('AED 2.00');
    expect(text('summary-total')).toBe('AED 102.00');
    expect(text('summary-fee-note')).toBe(
      'The fee is returned only if a system failure stops the payment.',
    );
  });

  it('between my own accounts: the fee is free and there is no total', async () => {
    await open();
    await type('transfer-amount', '100');
    await click('transfer-review');
    expect(text('summary-fee')).toBe('Free');
    expect(el('summary-total')).toBeNull();
    expect(el('summary-fee-note')).toBeNull();
  });

  it('to a NovaBank payee: free', async () => {
    TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(Transfer);
    fixture.componentRef.setInput('beneficiary', '10');
    await stable();
    http
      .expectOne('/api/accounts/')
      .flush({ count: 3, next: null, previous: null, results: ACCOUNTS });
    http.expectOne('/api/beneficiaries/').flush({
      count: 1,
      next: null,
      previous: null,
      results: [beneficiary({ transfer_fee: '0.00' })],
    });
    await stable();
    await type('transfer-amount', '1000');
    await click('transfer-review');
    expect(text('summary-fee')).toBe('Free');
  });

  it('one fils short once the fee is added: says what is needed', async () => {
    await open('10');
    await type('transfer-amount', '998.01');
    await click('transfer-review');
    expect(text('transfer-amount-error')).toBe(
      'You need AED 1,000.01 for this payment, including the AED 2.00 fee.',
    );
    expect(el('transfer-summary')).toBeNull();
    await type('transfer-amount', '998');
    await click('transfer-review');
    expect(text('summary-total')).toBe('AED 1,000.00');
  });

  it('shows a live summary beside the form as you type, with Review under it', async () => {
    await open('10');
    await type('transfer-amount', '100');
    expect(text('live-from')).toBe('Everyday');
    expect(text('live-to')).toContain('Aniket Kulkarni');
    expect(text('live-amount')).toBe('AED 100.00');
    expect(text('live-fee')).toBe('AED 2.00');
    expect(text('live-total')).toBe('AED 102.00');
    expect(el('live-fee-note')).not.toBeNull();
    expect(el('live-panel')!.contains(el('transfer-review'))).toBe(true);
    expect(el('transfer-summary')).toBeNull(); // the review step's summary only appears after Review
  });

  it('the live amount shows a dash until it is a valid amount', async () => {
    await open();
    expect(text('live-amount')).toBe('—');
    await type('transfer-amount', 'abc');
    expect(text('live-amount')).toBe('—');
    expect(el('live-total')).toBeNull();
  });

  it('moves To to another account when From is changed to the To account', async () => {
    await open();
    expect(text('live-to')).toContain('Rainy day');
    await choose('transfer-from', 1); // Rainy day, which was the To account
    expect(text('live-from')).toBe('Rainy day');
    expect(text('live-to')).toContain('Everyday');
    expect(el<HTMLSelectElement>('transfer-to-account')!.selectedIndex).toBe(0);
  });

  it('shows a dash for To when there is nobody to send to', async () => {
    TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(Transfer);
    fixture.componentRef.setInput('beneficiary', '10');
    await stable();
    http
      .expectOne('/api/accounts/')
      .flush({ count: 1, next: null, previous: null, results: [account({})] });
    http
      .expectOne('/api/beneficiaries/')
      .flush({ count: 0, next: null, previous: null, results: [] });
    await stable();
    expect(text('live-to')).toBe('—');
  });

  it('the live summary shows remarks as they are typed', async () => {
    await open();
    await type('transfer-remarks', 'Rent share');
    expect(text('live-remarks')).toBe('Rent share');
  });

  it('the live summary follows the To choice', async () => {
    await open();
    expect(text('live-to')).toContain('Rainy day');
    expect(text('live-fee')).toBe('Free');
    await click('dest-beneficiary');
    expect(text('live-to')).toContain('Aniket Kulkarni');
    expect(text('live-fee')).toBe('AED 2.00');
  });

  it('keeps To as two real radios and shows AED before the amount', async () => {
    await open();
    const radios = [
      ...el('transfer-destination')!.querySelectorAll<HTMLInputElement>('input[type="radio"]'),
    ];
    expect(radios.map((r) => r.closest('label')!.textContent!.trim())).toEqual([
      'One of my accounts',
      'A beneficiary',
    ]);
    // One group: one Tab stop, arrow keys move between them.
    expect(radios.map((r) => r.name)).toEqual(['destination', 'destination']);
    const prefix = el('amount-prefix')!;
    expect(prefix.textContent!.trim()).toBe('AED');
    expect(prefix.getAttribute('aria-hidden')).toBe('true'); // the label already says "Amount (AED)"
    expect(fixture.nativeElement.querySelector('label[for="t-amount"]').textContent.trim()).toBe(
      'Amount (AED)',
    );
  });

  it('accepts exactly the whole balance', async () => {
    await open();
    await type('transfer-amount', '1000');
    await click('transfer-review');
    expect(text('summary-amount')).toBe('AED 1,000.00');
  });

  it('reviews, then sends once with an Idempotency-Key, and shows the reference', async () => {
    await open();
    await type('transfer-amount', '250');
    await type('transfer-remarks', 'Rent share');
    await click('transfer-review');
    expect(text('summary-to')).toContain('Rainy day');
    expect(text('summary-remarks')).toBe('Rent share');

    await click('transfer-confirm');
    await click('transfer-confirm'); // a double click: the button is already "Sending…" and disabled
    const req = transferRequest(); // expectOne: exactly one request
    expect(req.request.headers.get('Idempotency-Key')).toBe('key-1');
    expect(req.request.body).toEqual({
      from_account: 1,
      to_account: 2,
      amount: '250',
      remarks: 'Rent share',
    });
    req.flush(result());
    answerBalances();
    await stable();
    expect(text('transfer-success')).toContain('Money sent');
    expect(text('transfer-reference')).toBe('TRF261123AB12CD34');
    expect(el('transfer-replayed')).toBeNull();
  });

  it('sends to a beneficiary with the beneficiary id, not an account', async () => {
    await open('10');
    await type('transfer-amount', '75.5');
    await click('transfer-review');
    await click('transfer-confirm');
    const req = transferRequest();
    expect(req.request.body).toEqual({
      from_account: 1,
      beneficiary: 10,
      amount: '75.5',
      remarks: '',
    });
    req.flush(
      result({
        kind: 'LOCAL',
        status: 'PENDING',
        beneficiary: 10,
        to_account: null,
        settlement_date: '2026-11-24',
      }),
    );
    answerBalances();
    await stable();
    expect(text('transfer-success')).toContain('Payment sent to the other bank');
    expect(text('transfer-expected')).toBe('Expected by Tue 24 Nov');
    expect(el('transfer-pending-note')).not.toBeNull();
  });

  it('a repeat of a payment the other bank refused says so, never "sent"', async () => {
    await open('10');
    await type('transfer-amount', '75.5');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      result({
        kind: 'LOCAL',
        status: 'REJECTED',
        beneficiary: 10,
        to_account: null,
        amount: '75.50',
        settlement_date: '2026-11-24',
        rejection: 'account_closed',
      }),
      { headers: { 'Idempotent-Replayed': 'true' } },
    );
    answerBalances();
    await stable();
    const success = text('transfer-success')!;
    expect(success).toContain('Not accepted, refunded');
    expect(success).not.toContain('Payment sent');
    expect(success).not.toContain('Money sent');
    expect(success).not.toContain('gone through');
    expect(text('transfer-rejection')).toBe(
      'The account you paid is closed. AED 75.50 is back in Everyday.',
    );
    expect(text('transfer-replayed')).toBe('You made this payment before. Nothing new was sent.');
    expect(el('transfer-expected')).toBeNull();
    expect(el('transfer-pending-note')).toBeNull();
  });

  it.each([
    [
      true,
      'A technical problem stopped this payment. Nothing is wrong with your details. AED 100.00 and the AED 2.00 fee are back in Everyday.',
      'technical_problem',
    ],
    [
      false,
      "The account you paid is closed. AED 100.00 is back in Everyday. The AED 2.00 fee isn't returned.",
      'account_closed',
    ],
  ] as const)(
    'a replayed refusal with fee_refunded=%s says what happened to the fee',
    async (back, says, why) => {
      await open('10');
      await type('transfer-amount', '100');
      await click('transfer-review');
      await click('transfer-confirm');
      transferRequest().flush(
        result({
          kind: 'LOCAL',
          status: 'REJECTED',
          amount: '100.00',
          fee: '2.00',
          fee_refunded: back,
          rejection: why,
        }),
      );
      answerBalances();
      await stable();
      expect(text('transfer-rejection')).toBe(says);
    },
  );

  it('a late payment says so instead of an expected date', async () => {
    await open('10');
    await type('transfer-amount', '100');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      result({ kind: 'LOCAL', status: 'PENDING', settlement_date: '2026-12-07', is_late: true }),
      { headers: { 'Idempotent-Replayed': 'true' } },
    );
    answerBalances();
    await stable();
    expect(text('transfer-late')).toBe(
      "This is taking longer than usual and we don't have the result yet. Please don't send it again.",
    );
    expect(el('transfer-expected')).toBeNull();
  });

  it('a refused payment from an account no longer listed says "your account"', async () => {
    await open('10');
    await type('transfer-amount', '75.5');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      result({ kind: 'LOCAL', status: 'REJECTED', from_account: 42, rejection: 'not_accepted' }),
    );
    answerBalances();
    await stable();
    expect(text('transfer-rejection')).toBe(
      "The other bank didn't accept this payment. AED 250.00 is back in your account.",
    );
    expect(el('transfer-success')!.classList).toContain('refused');
  });

  it('after a network failure, "Try again" reuses the SAME key, so it can never pay twice', async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().error(new ProgressEvent('error')); // no response at all
    await stable();
    expect(text('transfer-uncertain')).toContain(
      "We can't tell whether this transfer went through",
    );

    await click('transfer-retry');
    const retry = transferRequest();
    expect(retry.request.headers.get('Idempotency-Key')).toBe('key-1');
    // The first attempt had in fact gone through: the server replays it instead of paying again.
    retry.flush(result(), { headers: { 'Idempotent-Replayed': 'true' } });
    answerBalances();
    await stable();
    expect(text('transfer-replayed')).toContain('You were not charged twice');
  });

  it('a 500 is uncertain too: keep the key', async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(null, { status: 502, statusText: 'Bad Gateway' });
    await stable();
    expect(el('transfer-uncertain')).not.toBeNull();
    await click('transfer-retry');
    expect(transferRequest().request.headers.get('Idempotency-Key')).toBe('key-1');
  });

  it('a business-rule "no" goes back to the form with the message; the next try gets a new key', async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      {
        code: 'daily_limit_exceeded',
        detail: 'This would exceed your daily limit. You can send AED 100.00 more today.',
      },
      { status: 400, statusText: 'Bad Request' },
    );
    await stable();
    expect(el('transfer-error')!.getAttribute('data-error-code')).toBe('daily_limit_exceeded');
    expect(text('transfer-error')).toContain('AED 100.00 more today');
    expect(el<HTMLInputElement>('transfer-amount')!.value).toBe('250'); // their input is kept

    await type('transfer-amount', '100');
    await click('transfer-review');
    await click('transfer-confirm');
    // A different transfer: a different key (reusing key-1 for different details would be a 409).
    expect(transferRequest().request.headers.get('Idempotency-Key')).toBe('key-2');
  });

  it("shows the bank's message for the remarks field", async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(
      { remarks: ['Use letters, numbers and punctuation only, on one line.'] },
      { status: 400, statusText: 'Bad Request' },
    );
    await stable();
    expect(text('transfer-error')).toBe('Use letters, numbers and punctuation only, on one line.');
  });

  it('editing after review makes the next send a new transfer with a new key', async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-edit');
    await type('transfer-amount', '300');
    await click('transfer-review');
    await click('transfer-confirm');
    const req = transferRequest();
    expect(req.request.headers.get('Idempotency-Key')).toBe('key-2');
    expect(req.request.body.amount).toBe('300');
  });

  it('"Send another" starts a fresh transfer', async () => {
    await open();
    await type('transfer-amount', '250');
    await click('transfer-review');
    await click('transfer-confirm');
    transferRequest().flush(result());
    answerBalances();
    await stable();
    await click('transfer-another');
    expect(el<HTMLInputElement>('transfer-amount')!.value).toBe('');
    await type('transfer-amount', '250'); // the same amount again is a NEW transfer
    await click('transfer-review');
    await click('transfer-confirm');
    expect(transferRequest().request.headers.get('Idempotency-Key')).toBe('key-2');
  });

  it('shows a load error with a retry', async () => {
    fixture = TestBed.createComponent(Transfer);
    await stable();
    http.expectOne('/api/accounts/').flush(null, { status: 500, statusText: 'x' });
    http.expectOne('/api/beneficiaries/'); // cancelled by forkJoin when the other fails
    await stable();
    expect(el('transfer-load-error')).not.toBeNull();
    await click('transfer-load-retry');
    http
      .expectOne('/api/accounts/')
      .flush({ count: 3, next: null, previous: null, results: ACCOUNTS });
    http
      .expectOne('/api/beneficiaries/')
      .flush({ count: 0, next: null, previous: null, results: [] });
    await stable();
    await click('dest-beneficiary');
    expect(text('no-beneficiaries')).toContain('No confirmed beneficiaries yet');
  });
});

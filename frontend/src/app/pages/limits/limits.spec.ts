import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  TestRequest,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { LimitChange, Limits as LimitsData } from '../../core/models';
import { Limits } from './limits';

const limits = (overrides: Partial<LimitsData> = {}): LimitsData => ({
  daily_limit: '50000.00',
  used_today: '12000.00',
  left_today: '38000.00',
  maximum: '250000.00',
  scheduled: null,
  ...overrides,
});

const change = (overrides: Partial<LimitChange> = {}): LimitChange => ({
  id: 7,
  kind: 'RAISE',
  amount: '250000.00',
  status: 'WAITING_FOR_CODE',
  created_at: '2026-12-13T05:00:00Z',
  expires_at: '2026-12-13T05:05:00Z',
  effective_at: null,
  ...overrides,
});

describe('Limits page', () => {
  let fixture: ComponentFixture<Limits>;
  let http: HttpTestingController;

  const root = () => fixture.nativeElement as HTMLElement;
  const el = <T extends HTMLElement = HTMLElement>(testId: string) =>
    root().querySelector(`[data-testid="${testId}"]`) as T | null;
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
  async function click(testId: string) {
    el(testId)!.click();
    await stable();
  }
  async function flush(req: TestRequest, body: object | null, status = 200) {
    req.flush(body, { status, statusText: 'x' });
    await stable();
  }
  const post = (url: string) => http.expectOne((r) => r.method === 'POST' && r.url === url);

  async function open(data: LimitsData = limits()) {
    fixture = TestBed.createComponent(Limits);
    await stable();
    await flush(http.expectOne('/api/limits/'), data);
  }

  async function askFor(amount: string, answer: LimitChange = change()) {
    await type('limits-amount', amount);
    await click('limits-submit');
    const req = post('/api/limits/changes/');
    expect(req.request.body).toEqual({ amount });
    await flush(req, answer, 201);
  }

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('shows the limit, what was used today and what is left', async () => {
    await open();
    expect(text('limits-daily')).toBe('AED 50,000.00');
    expect(text('limits-used')).toBe('AED 12,000.00');
    expect(text('limits-left')).toBe('AED 38,000.00');
    expect(el('limits-scheduled')).toBeNull();
  });

  it('shows a scheduled raise in Dubai time, with a way to cancel it', async () => {
    await open(
      limits({ scheduled: { id: 3, amount: '250000.00', starts_at: '2026-12-13T17:00:00Z' } }),
    );
    expect(text('limits-scheduled')).toContain(
      'Your limit changes to AED 250,000.00 on 13 Dec 2026 at 21:00 (Dubai time).',
    );
    expect(el('limits-cancel')).not.toBeNull();
  });

  it('cancels a scheduled raise without a code, then shows the limit again', async () => {
    await open(
      limits({ scheduled: { id: 3, amount: '250000.00', starts_at: '2026-12-13T17:00:00Z' } }),
    );
    await click('limits-cancel');
    const req = post('/api/limits/changes/3/cancel/');
    expect(req.request.body).toBeNull();
    await flush(req, change({ id: 3, status: 'CANCELLED' }));
    expect(text('limits-notice')).toBe('The raise to AED 250,000.00 is cancelled.');
    await flush(http.expectOne('/api/limits/'), limits());
    expect(el('limits-scheduled')).toBeNull();
  });

  it('says so when the limits cannot be loaded, and can try again', async () => {
    fixture = TestBed.createComponent(Limits);
    await stable();
    await flush(http.expectOne('/api/limits/'), null, 500);
    expect(text('limits-error')).toBe("We couldn't load your limits.");
    expect(el('limits-form')).toBeNull();
    await click('limits-retry');
    await flush(http.expectOne('/api/limits/'), limits());
    expect(text('limits-daily')).toBe('AED 50,000.00');
  });

  it.each([
    ['250000.50', 'Enter a whole number of dirhams.'],
    ['-1', 'Enter a whole number of dirhams.'],
    ['', 'Enter your new daily limit.'],
    ['250001', 'The highest daily limit is AED 250,000.00.'],
    ['50000', 'That is already your daily limit.'],
  ])('refuses %s before asking for a code', async (amount, message) => {
    await open();
    await type('limits-amount', amount);
    await click('limits-submit');
    expect(text('limits-amount-error')).toBe(message);
    // afterEach: no request was sent
  });

  it('asks for a raise, then says the old limit stays until the code is entered', async () => {
    await open();
    await askFor('250000');
    expect(text('limits-otp-intro')).toBe(
      'We emailed you a 6-digit code. Your limit is still AED 50,000.00 until you enter the code.',
    );
    expect(text('limits-otp-when')).toBe('The new limit starts 12 hours after you confirm.');
    expect(el('limits-form')).toBeNull();
  });

  it('confirms a raise and says when it starts, in Dubai time', async () => {
    await open();
    await askFor('250000');
    await type('otp-input', '123456');
    await click('otp-submit');
    const req = post('/api/limits/changes/7/confirm/');
    expect(req.request.body).toEqual({ otp: '123456' });
    await flush(req, change({ status: 'SCHEDULED', effective_at: '2026-12-13T17:00:00Z' }));
    expect(text('limits-notice')).toBe(
      'Your new limit of AED 250,000.00 starts on 13 Dec 2026 at 21:00 (Dubai time).',
    );
    expect(el('limits-otp-panel')).toBeNull();
    await flush(
      http.expectOne('/api/limits/'),
      limits({ scheduled: { id: 7, amount: '250000.00', starts_at: '2026-12-13T17:00:00Z' } }),
    );
    expect(el('limits-scheduled')).not.toBeNull();
  });

  it('confirms a lowering, which applies at once', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    expect(text('limits-otp-when')).toBe('The new limit applies as soon as you confirm.');
    await type('otp-input', '123456');
    await click('otp-submit');
    await flush(
      post('/api/limits/changes/7/confirm/'),
      change({
        kind: 'LOWER',
        amount: '10000.00',
        status: 'ACTIVE',
        effective_at: '2026-12-13T05:01:00Z',
      }),
    );
    expect(text('limits-notice')).toBe('Your daily limit is now AED 10,000.00.');
    await flush(
      http.expectOne('/api/limits/'),
      limits({ daily_limit: '10000.00', left_today: '0.00' }),
    );
    expect(text('limits-left')).toBe('AED 0.00');
  });

  it('keeps the code box open after a wrong code', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    await type('otp-input', '000000');
    await click('otp-submit');
    await flush(
      post('/api/limits/changes/7/confirm/'),
      { code: 'otp_invalid', detail: 'That code is wrong. 2 attempt(s) left.' },
      400,
    );
    expect(text('otp-error')).toBe('That code is wrong. 2 attempt(s) left.');
    expect(el('limits-otp-panel')).not.toBeNull();
  });

  it.each([
    ['otp_locked', 'Too many wrong codes. Please ask again.'],
    ['otp_expired', 'This code has expired. Please ask again.'],
    ['limit_request_outdated', 'Your limit changed in the meantime. Please ask again.'],
    ['limit_request_closed', 'This request is no longer open. Please ask again.'],
  ])('closes the code box on %s and shows the limit again', async (code, detail) => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    await type('otp-input', '123456');
    await click('otp-submit');
    await flush(post('/api/limits/changes/7/confirm/'), { code, detail }, 400);
    expect(el('limits-otp-panel')).toBeNull();
    expect(text('limits-notice')).toBe(detail);
    await flush(http.expectOne('/api/limits/'), limits());
    expect(el('limits-form')).not.toBeNull();
  });

  it('when the answer to a code is lost, says the change may have happened and shows the limit again', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    await type('otp-input', '123456');
    await click('otp-submit');
    post('/api/limits/changes/7/confirm/').error(new ProgressEvent('error'));
    await stable();
    expect(el('limits-otp-panel')).toBeNull();
    expect(text('limits-notice')).toContain("We don't know if your limit changed. Check it below.");
    await flush(http.expectOne('/api/limits/'), limits({ daily_limit: '10000.00' }));
    expect(text('limits-daily')).toBe('AED 10,000.00');
  });

  it('says why a raise could not be cancelled, and shows the limit again', async () => {
    await open(
      limits({ scheduled: { id: 3, amount: '250000.00', starts_at: '2026-12-13T17:00:00Z' } }),
    );
    await click('limits-cancel');
    await flush(
      post('/api/limits/changes/3/cancel/'),
      { code: 'not_cancellable', detail: 'This raise has already started.' },
      409,
    );
    expect(text('limits-notice')).toBe('This raise has already started.');
    await flush(http.expectOne('/api/limits/'), limits({ daily_limit: '250000.00' }));
    expect(text('limits-daily')).toBe('AED 250,000.00');
  });

  it('moves focus to the code box when it opens', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    expect(document.activeElement).toBe(el('otp-input'));
  });

  it('warns that lowering also cancels a raise that has not started', async () => {
    await open(
      limits({ scheduled: { id: 3, amount: '250000.00', starts_at: '2026-12-13T17:00:00Z' } }),
    );
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    expect(text('limits-otp-when')).toBe(
      'The new limit applies as soon as you confirm. This also cancels your raise to AED 250,000.00.',
    );
  });

  it('links the error messages to their fields', async () => {
    await open();
    await type('limits-amount', '1.5');
    await click('limits-submit');
    const amount = el('limits-amount')!;
    expect(amount.getAttribute('aria-invalid')).toBe('true');
    expect(amount.getAttribute('aria-describedby')).toContain('limit-amount-error');
    expect(el('limits-amount-error')!.id).toBe('limit-amount-error');
  });

  it('checks the code is 6 digits before sending it', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    await type('otp-input', '12345');
    await click('otp-submit');
    expect(text('otp-format-error')).toBe('The code is 6 digits.');
  });

  it('can put the code off and go back to the form', async () => {
    await open();
    await askFor('10000', change({ kind: 'LOWER', amount: '10000.00' }));
    await click('otp-cancel');
    expect(el('limits-otp-panel')).toBeNull();
    expect(el('limits-form')).not.toBeNull();
  });

  it.each([
    [
      'too_many_requests',
      "You've asked for this 5 times today. Try again tomorrow. Worried about your account? Call 800-NOVA.",
      429,
    ],
    [
      'otp_not_sent',
      "We couldn't send your code, so nothing changed. Your limit is still AED 50,000.00. Worried about your account? Call 800-NOVA.",
      503,
    ],
  ])('shows why no code was sent (%s)', async (code, detail, status) => {
    await open();
    await type('limits-amount', '10000');
    await click('limits-submit');
    await flush(post('/api/limits/changes/'), { code, detail }, status);
    expect(text('limits-request-error')).toBe(detail);
    expect(el('limits-otp-panel')).toBeNull();
  });

  it("shows the server's field error", async () => {
    await open();
    await type('limits-amount', '10000');
    await click('limits-submit');
    await flush(
      post('/api/limits/changes/'),
      { amount: ['That is already your daily limit.'] },
      400,
    );
    expect(text('limits-request-error')).toBe('That is already your daily limit.');
  });
});

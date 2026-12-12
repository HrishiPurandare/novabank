import { DatePipe } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { Component, ElementRef, OnInit, effect, inject, signal, viewChild } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';

import { ApiProblem, toProblem } from '../../core/api-error';
import { LimitChange, Limits as LimitsData } from '../../core/models';
import { toCents } from '../../shared/money';
import { MoneyPipe } from '../../shared/money.pipe';

type LoadState = 'loading' | 'ready' | 'error';

const money = new MoneyPipe();
const dubai = new DatePipe('en-US');

/** "2026-12-13T17:00:00Z" -> "13 Dec 2026 at 21:00": the customer's day is Dubai's. */
export function dubaiTime(iso: string): string {
  return `${dubai.transform(iso, 'd MMM y', '+0400')} at ${dubai.transform(iso, 'HH:mm', '+0400')}`;
}

/** Why an amount can't be asked for, checked before a code is emailed (the server checks again). */
export function amountProblem(value: string, current: string, maximum: string): string | null {
  const amount = value.trim();
  if (amount === '') return 'Enter your new daily limit.';
  if (!/^\d+$/.test(amount)) return 'Enter a whole number of dirhams.';
  if (BigInt(amount) * 100n > toCents(maximum)) {
    return `The highest daily limit is ${money.transform(maximum)}.`;
  }
  if (BigInt(amount) * 100n === toCents(current)) return 'That is already your daily limit.';
  return null;
}

/** Codes after which the request is over: close the code box, say why, show the limit as it is now. */
const FINAL = new Set([
  'otp_locked',
  'otp_expired',
  'limit_request_outdated',
  'limit_request_closed',
]);

@Component({
  selector: 'lb-limits',
  imports: [MoneyPipe, ReactiveFormsModule],
  templateUrl: './limits.html',
})
export class Limits implements OnInit {
  private readonly http = inject(HttpClient);
  private readonly fb = inject(FormBuilder).nonNullable;

  readonly state = signal<LoadState>('loading');
  readonly limits = signal<LimitsData | null>(null);
  readonly notice = signal<string | null>(null);
  readonly dubaiTime = dubaiTime;

  readonly form = this.fb.group({ amount: [''] });
  readonly amountError = signal<string | null>(null);
  readonly requestError = signal<string | null>(null);
  readonly asking = signal(false);

  /** The request waiting for its code, if any. */
  readonly waiting = signal<LimitChange | null>(null);
  readonly otpForm = this.fb.group({
    otp: ['', [Validators.required, Validators.pattern(/^\d{6}$/)]],
  });
  readonly otp = this.otpForm.controls.otp;
  readonly otpError = signal<string | null>(null);
  readonly otpBusy = signal(false);

  readonly cancelling = signal(false);

  private readonly otpInput = viewChild<ElementRef<HTMLInputElement>>('otpInput');

  constructor() {
    // The form (with the focused button) is replaced by the code box: move focus to the code field.
    effect(() => this.otpInput()?.nativeElement.focus());
  }

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.state.set('loading');
    this.http.get<LimitsData>('/api/limits/').subscribe({
      next: (data) => {
        this.limits.set(data);
        this.state.set('ready');
      },
      error: () => this.state.set('error'),
    });
  }

  ask(): void {
    const current = this.limits();
    if (!current || this.asking()) return;
    const amount = this.form.controls.amount.value.trim();
    const problem = amountProblem(amount, current.daily_limit, current.maximum);
    this.amountError.set(problem);
    this.requestError.set(null);
    this.notice.set(null);
    if (problem) return;
    this.asking.set(true);
    this.http.post<LimitChange>('/api/limits/changes/', { amount }).subscribe({
      next: (change) => {
        this.asking.set(false);
        this.form.reset();
        this.otp.reset();
        this.otpError.set(null);
        this.waiting.set(change);
      },
      error: (err: unknown) => {
        this.asking.set(false);
        const p: ApiProblem = toProblem(err);
        this.requestError.set(p.fields['amount'] ?? p.message);
      },
    });
  }

  confirm(): void {
    this.otp.markAsTouched();
    const change = this.waiting();
    if (!change || this.otp.invalid || this.otpBusy()) return;
    this.otpBusy.set(true);
    this.otpError.set(null);
    this.http
      .post<LimitChange>(`/api/limits/changes/${change.id}/confirm/`, { otp: this.otp.value })
      .subscribe({
        next: (done) => {
          this.otpBusy.set(false);
          this.waiting.set(null);
          this.notice.set(
            done.status === 'SCHEDULED' && done.effective_at
              ? `Your new limit of ${money.transform(done.amount)} starts on ${dubaiTime(done.effective_at)} (Dubai time).`
              : `Your daily limit is now ${money.transform(done.amount)}.`,
          );
          this.load();
        },
        error: (err: unknown) => {
          const p = toProblem(err);
          this.otpBusy.set(false);
          this.otp.reset();
          if (FINAL.has(p.code) || p.uncertain) {
            // Uncertain: no answer, so the change may have been made. Show the limit as it is now.
            this.waiting.set(null);
            this.notice.set(
              p.uncertain
                ? `${p.message} We don't know if your limit changed. Check it below.`
                : p.message,
            );
            this.load();
            return;
          }
          this.otpError.set(p.fields['otp'] ?? p.message);
        },
      });
  }

  later(): void {
    this.waiting.set(null);
  }

  cancelRaise(): void {
    const data = this.limits();
    const raise = data?.scheduled;
    if (!data || !raise || this.cancelling()) return;
    this.cancelling.set(true);
    this.notice.set(null);
    this.http.post<LimitChange>(`/api/limits/changes/${raise.id}/cancel/`, null).subscribe({
      next: () => {
        this.cancelling.set(false);
        // The summary that load() brings back shows the limit; a figure here could be out of date.
        this.notice.set(`The raise to ${money.transform(raise.amount)} is cancelled.`);
        this.load();
      },
      error: (err: unknown) => {
        this.cancelling.set(false);
        this.notice.set(toProblem(err).message);
        this.load();
      },
    });
  }
}

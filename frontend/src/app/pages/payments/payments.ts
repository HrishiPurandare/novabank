import { DatePipe } from '@angular/common';
import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { Component, computed, inject, input, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable } from '@angular/core/rxjs-interop';
import { Router, RouterLink } from '@angular/router';
import { catchError, map, of, switchMap } from 'rxjs';

import { Account, PAGE_SIZE, Page, Transfer, TransferStatus } from '../../core/models';
import {
  LATE_TEXT,
  STATUS_CLASS,
  STATUS_LABELS,
  refundText,
  rejectionText,
} from '../../core/payment-status';
import { MoneyPipe } from '../../shared/money.pipe';

/** The filter buttons, in this order. Their words are the status labels the list itself uses. */
export const FILTERS: readonly TransferStatus[] = ['PENDING', 'COMPLETED', 'REJECTED'];

/** The status from the URL, which is user input: anything but a known status means "All". */
export function parseStatus(raw: string | undefined): TransferStatus | null {
  return FILTERS.find((status) => status === raw) ?? null;
}

/** The page number from the URL, which is user input: anything but a whole number above 0 is page 1. */
export function parsePage(raw: string | undefined): number {
  const page = Number(raw);
  return Number.isInteger(page) && page > 0 ? page : 1;
}

type State =
  | { kind: 'loading' }
  | { kind: 'ready'; page: Page<Transfer> }
  | { kind: 'no-such-page' }
  | { kind: 'error' };

/** Every payment the customer made, newest first, with where it stands (US-2.4). */
@Component({
  selector: 'lb-payments',
  imports: [DatePipe, MoneyPipe, RouterLink],
  templateUrl: './payments.html',
})
export class Payments {
  private readonly http = inject(HttpClient);
  private readonly router = inject(Router);

  /** Query parameter, bound by the router (withComponentInputBinding). */
  readonly page = input<string>();
  readonly status = input<string>();

  readonly current = computed(() => parsePage(this.page()));
  readonly currentStatus = computed(() => parseStatus(this.status()));
  readonly filters = FILTERS;
  readonly statusLabel = STATUS_LABELS;
  readonly statusClass = STATUS_CLASS;

  private readonly attempt = signal(0); // bumped by "Try again"
  readonly state = signal<State>({ kind: 'loading' });
  /** Account names for "From" and the refund sentence. Without them the list still works. */
  readonly accountNames = signal<ReadonlyMap<number, string>>(new Map());

  readonly results = computed(() => {
    const state = this.state();
    return state.kind === 'ready' ? state.page : null;
  });
  readonly totalPages = computed(() =>
    Math.max(1, Math.ceil((this.results()?.count ?? 0) / PAGE_SIZE)),
  );

  constructor() {
    this.http
      .get<Page<Account>>('/api/accounts/')
      .pipe(
        catchError(() => of(null)),
        takeUntilDestroyed(),
      )
      .subscribe((accounts) => {
        if (accounts) {
          this.accountNames.set(
            new Map(accounts.results.map((a) => [a.id, a.nickname || a.type_label])),
          );
        }
      });

    // switchMap: a slow answer for an old page can never replace the page the customer is on.
    const request = computed(() => ({
      page: this.current(),
      status: this.currentStatus(),
      attempt: this.attempt(),
    }));
    toObservable(request)
      .pipe(
        switchMap(({ page, status }) => {
          this.state.set({ kind: 'loading' });
          let params = new HttpParams();
          if (status) params = params.set('status', status);
          if (page > 1) params = params.set('page', page);
          return this.http.get<Page<Transfer>>('/api/transfers/', { params }).pipe(
            map((result): State => ({ kind: 'ready', page: result })),
            catchError((err: unknown) =>
              of<State>({
                // DRF answers 404 ("Invalid page.") for a page past the end.
                kind:
                  err instanceof HttpErrorResponse && err.status === 404 && page > 1
                    ? 'no-such-page'
                    : 'error',
              }),
            ),
          );
        }),
        takeUntilDestroyed(),
      )
      .subscribe((state) => this.state.set(state));
  }

  accountName(id: number): string {
    return this.accountNames().get(id) ?? '';
  }

  readonly lateText = LATE_TEXT;

  /** Why it was refused and where the money (and the fee, if it came back) went. */
  reason(payment: Transfer): string {
    const account = this.accountName(payment.from_account) || 'your account';
    return `${rejectionText(payment.rejection)} ${refundText(payment, account)}`;
  }

  goToPage(page: number): void {
    void this.router.navigate([], { queryParams: this.query(this.currentStatus(), page) });
  }

  /** Query parameters for a filter and page; a new filter starts again from page 1. */
  query(status: TransferStatus | null, page = 1): Record<string, string | number> {
    return { ...(status ? { status } : {}), ...(page > 1 ? { page } : {}) };
  }

  retry(): void {
    this.attempt.update((n) => n + 1);
  }
}

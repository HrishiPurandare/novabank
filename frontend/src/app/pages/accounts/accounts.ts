import { HttpClient } from '@angular/common/http';
import { DatePipe } from '@angular/common';
import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { Account, Page, Transfer } from '../../core/models';
import { STATUS_CLASS, STATUS_LABELS } from '../../core/payment-status';
import { sumMoney } from '../../shared/money';
import { MoneyPipe } from '../../shared/money.pipe';

type State = 'loading' | 'ready' | 'error';

export interface Total {
  currency: string;
  amount: string;
  accounts: number;
}

/** One total per currency: adding AED to USD would be a meaningless number. */
export function totalsByCurrency(accounts: readonly Account[]): Total[] {
  const groups = new Map<string, string[]>();
  for (const account of accounts) {
    groups.set(account.currency, [...(groups.get(account.currency) ?? []), account.balance]);
  }
  return [...groups].map(([currency, balances]) => ({
    currency,
    amount: sumMoney(balances),
    accounts: balances.length,
  }));
}

/** The dashboard: every account, its balance, and the total. */
@Component({
  selector: 'lb-accounts',
  imports: [DatePipe, MoneyPipe, RouterLink],
  templateUrl: './accounts.html',
})
export class Accounts implements OnInit {
  private readonly http = inject(HttpClient);
  readonly state = signal<State>('loading');
  readonly accounts = signal<Account[]>([]);
  readonly totals = computed(() => totalsByCurrency(this.accounts()));

  /** The 5 newest payments: their own request, so a failure there never hides the accounts. */
  readonly recent = signal<Transfer[] | null>(null);
  readonly recentFailed = signal(false);
  readonly statusLabel = STATUS_LABELS;
  readonly statusClass = STATUS_CLASS;

  ngOnInit(): void {
    this.load();
  }

  /** Also behind "Try again", so a retry reloads the recent payments too. */
  load(): void {
    this.state.set('loading');
    this.recent.set(null);
    this.recentFailed.set(false);
    this.http.get<Page<Transfer>>('/api/transfers/').subscribe({
      next: (page) => this.recent.set(page.results.slice(0, 5)),
      error: () => this.recentFailed.set(true),
    });
    this.http.get<Page<Account>>('/api/accounts/').subscribe({
      next: (page) => {
        this.accounts.set(page.results);
        this.state.set('ready');
      },
      error: () => this.state.set('error'),
    });
  }
}

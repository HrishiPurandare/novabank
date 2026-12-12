/** Shapes returned by the NovaBank API (see backend/openapi.yaml). Money is always a string, never a number. */

export interface Tokens {
  access: string;
  refresh: string;
}

export interface User {
  id: number;
  email: string;
  full_name: string;
  date_joined: string;
}

export interface Account {
  id: number;
  iban: string;
  iban_display: string;
  type: 'CURRENT' | 'SAVINGS' | 'PREMIER';
  type_label: string;
  nickname: string;
  currency: string;
  balance: string;
  status: 'ACTIVE' | 'FROZEN';
  opened_at: string;
}

/** Must match REST_FRAMEWORK["PAGE_SIZE"] in backend/config/settings.py. */
export const PAGE_SIZE = 20;

export interface Page<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type Direction = 'CREDIT' | 'DEBIT';

export const CATEGORIES = {
  SALARY: 'Salary',
  TRANSFER_IN: 'Transfer in',
  TRANSFER_OUT: 'Transfer out',
  CARD: 'Card purchase',
  BILL: 'Bill payment',
  ATM: 'ATM withdrawal',
  FEE: 'Fee',
  INTEREST: 'Interest',
  REFUND: 'Refund',
} as const;

export type Category = keyof typeof CATEGORIES;

export interface Transaction {
  id: number;
  reference: string;
  direction: Direction;
  category: Category;
  amount: string;
  balance_after: string;
  description: string;
  counterparty: string;
  created_at: string;
}

export interface Beneficiary {
  id: number;
  name: string;
  iban: string;
  iban_display: string;
  nickname: string;
  status: 'PENDING' | 'ACTIVE' | 'LOCKED';
  created_at: string;
  activated_at: string | null;
  /** What a payment to this payee costs: "2.00" to another bank, "0.00" inside NovaBank. */
  transfer_fee: string;
}

export interface Transfer {
  id: number;
  reference: string;
  uetr: string;
  kind: 'OWN' | 'INTERNAL' | 'LOCAL';
  status: TransferStatus;
  from_account: number;
  to_account: number | null;
  beneficiary: number | null;
  creditor_name: string;
  creditor_iban: string;
  amount: string;
  currency: string;
  remarks: string;
  created_at: string;
  /** Payments to other banks only: the day the other bank is expected to have it (YYYY-MM-DD). */
  settlement_date: string | null;
  status_changed_at: string;
  /** Why the other bank said no, in neutral words. Never the raw ISO 20022 code. */
  rejection: Rejection | null;
  /** Charged on top of the amount ("0.00" when free or made before the fee). */
  fee: string;
  /** Null unless a payment with a fee was rejected: then whether the fee came back. */
  fee_refunded: boolean | null;
  /** Still on its way after its settlement date (Dubai). A label, not a status: nothing is refunded. */
  is_late: boolean;
}

export type TransferStatus = 'PENDING' | 'COMPLETED' | 'REJECTED';

export type Rejection =
  'account_not_found' | 'account_closed' | 'account_blocked' | 'technical_problem' | 'not_accepted';

/** GET /api/limits/: the customer's own daily limit (payments to other people only). */
export interface Limits {
  daily_limit: string;
  used_today: string;
  /** Never below "0.00". */
  left_today: string;
  maximum: string;
  /** A raise that hasn't started yet; it can be cancelled without a code. */
  scheduled: { id: number; amount: string; starts_at: string } | null;
}

/** A request to change the daily limit. A raise starts 12 h after its code; a lowering at once. */
export interface LimitChange {
  id: number;
  kind: 'RAISE' | 'LOWER';
  amount: string;
  status: 'WAITING_FOR_CODE' | 'EXPIRED' | 'SCHEDULED' | 'ACTIVE' | 'CANCELLED' | 'REPLACED';
  created_at: string;
  expires_at: string;
  effective_at: string | null;
}

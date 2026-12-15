import { MoneyPipe } from '../shared/money.pipe';
import { Rejection, Transfer, TransferStatus } from './models';

/** What a customer reads for each status (the BA's words, F2). */
export const STATUS_LABELS: Record<TransferStatus, string> = {
  PENDING: 'On its way',
  COMPLETED: 'Completed',
  REJECTED: 'Not accepted, refunded',
};

/** The status pill reuses the beneficiary colours: green done, amber waiting, red refused. */
export const STATUS_CLASS: Record<TransferStatus, string> = {
  COMPLETED: 'status status-active',
  PENDING: 'status status-pending',
  REJECTED: 'status status-locked',
};

/**
 * Why the other bank said no. A compliance rejection arrives as `not_accepted`, the same as an unstated or
 * unknown reason, so nothing here can hint at screening.
 */
export const REJECTION_TEXT: Record<Rejection, string> = {
  account_not_found:
    "The other bank couldn't find this account. Check the IBAN with the person you're paying.",
  account_closed: 'The account you paid is closed.',
  account_blocked: "The other bank can't accept money for this account.",
  technical_problem:
    'A technical problem stopped this payment. Nothing is wrong with your details.',
  not_accepted: "The other bank didn't accept this payment.",
};

/** A reason the API sends that this app doesn't know yet still gets a safe, neutral sentence. */
export function rejectionText(rejection: Rejection | null): string {
  return (
    (rejection && Object.hasOwn(REJECTION_TEXT, rejection) && REJECTION_TEXT[rejection]) ||
    REJECTION_TEXT.not_accepted
  );
}

const money = new MoneyPipe();

/**
 * Where the money went after a rejection, with the fee's fate (F4): back only after a system failure.
 * The email says the same (`backend/payments/emails.py`).
 */
export function refundText(
  payment: Pick<Transfer, 'amount' | 'currency' | 'fee' | 'fee_refunded'>,
  accountName: string,
): string {
  const amount = money.transform(payment.amount, payment.currency);
  const fee = money.transform(payment.fee, payment.currency);
  if (payment.fee_refunded === true) {
    return `${amount} and the ${fee} fee are back in ${accountName}.`;
  }
  if (payment.fee_refunded === false) {
    return `${amount} is back in ${accountName}. The ${fee} fee isn't returned.`;
  }
  return `${amount} is back in ${accountName}.`;
}

/** Shown while a payment is late (F3). The same before and after staff ask the other bank. */
export const LATE_TEXT =
  "This is taking longer than usual and we don't have the result yet. Please don't send it again.";

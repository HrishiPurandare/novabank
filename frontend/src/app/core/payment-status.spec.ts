import { REJECTION_TEXT, STATUS_LABELS, rejectionText } from './payment-status';

describe('payment status words', () => {
  it('uses the agreed words for each status', () => {
    expect(STATUS_LABELS).toEqual({
      PENDING: 'On its way',
      COMPLETED: 'Completed',
      REJECTED: 'Not accepted, refunded',
    });
  });

  it('has one sentence for each of the five reasons', () => {
    expect(Object.keys(REJECTION_TEXT).sort()).toEqual([
      'account_blocked',
      'account_closed',
      'account_not_found',
      'not_accepted',
      'technical_problem',
    ]);
  });

  it.each([null, 'something_new', 'toString'])(
    'falls back to the neutral sentence for %s',
    (value) => {
      expect(rejectionText(value as never)).toBe("The other bank didn't accept this payment.");
    },
  );
});

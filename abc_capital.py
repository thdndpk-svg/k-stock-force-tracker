"""Shared virtual principal. No broker credentials or balances are used."""
FIRST = '2026-12-23'
DEFAULT = 10_000_000
MAX = 10_000_000_000


def resolve(day, plans, days):
    if day not in days or day < FIRST:
        raise ValueError('outside unified sessions')
    amount = since = last = None
    for date, value in plans:
        if date not in days or date < FIRST or (last and date <= last):
            raise ValueError('invalid plan date')
        if type(value) is not int or not 1 <= value <= MAX:
            raise ValueError('invalid virtual principal')
        if date <= day and amount != value:
            amount, since = value, date
        last = date
    if not since:
        raise ValueError('no effective plan')
    return dict(amount=amount, since=since)


def get(day, days):
    from abc_stream import push_request
    for _ in range(2):
        try:
            return resolve(day, push_request({'op':'paperBudget'})['plans'], days)
        except Exception:
            pass
    # Keep the feed alive. Never join an unverified period to settled history.
    print('Paper capital unavailable. Isolated preview only.', flush=True)
    return dict(amount=DEFAULT, since=day, fallback=True)

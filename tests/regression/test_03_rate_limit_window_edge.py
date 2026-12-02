"""Regression: exact expiry boundary resets the in-memory quota."""
from app.core.rate_limit import InMemoryRateLimiter


def test_window_expires_at_exact_boundary():
    clock = [0.0]
    limiter = InMemoryRateLimiter(time_func=lambda: clock[0])
    assert limiter.check('client', 1, 10) == (True, 0.0)
    clock[0] = 9.5
    allowed, retry = limiter.check('client', 1, 10)
    assert not allowed and 0 < retry <= 0.5
    clock[0] = 10.0
    assert limiter.check('client', 1, 10) == (True, 0.0)


def test_reset_drops_prior_hits():
    limiter = InMemoryRateLimiter(time_func=lambda: 1.0)
    assert limiter.check('client', 1, 30)[0]
    limiter.reset()
    assert limiter.check('client', 1, 30)[0]

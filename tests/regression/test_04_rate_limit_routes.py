"""Regression: only costly endpoints, and only correct HTTP methods, are throttled."""
from app.core.rate_limit import is_protected


def test_job_advance_requires_post_and_one_identifier():
    assert is_protected('POST', '/corrections/full/jobs/job-123/advance')
    assert not is_protected('GET', '/corrections/full/jobs/job-123/advance')
    assert not is_protected('POST', '/corrections/full/jobs/job-123/advance/extra')


def test_unrelated_paths_are_not_rate_limited():
    assert not is_protected('GET', '/health')
    assert not is_protected('POST', '/health')

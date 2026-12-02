"""Regression: correction API errors carry accurate limits and counts."""
from app.services.correction_errors import (
    CorrectionSourceTooLargeError,
    CorrectionBatchTooManyFilesError,
)


def test_source_limit_error_exposes_machine_readable_metadata():
    error = CorrectionSourceTooLargeError(size=2049, limit=2048)
    assert (error.size, error.limit) == (2049, 2048)
    assert '2049 bytes' in str(error)


def test_batch_file_limit_error_exposes_machine_readable_metadata():
    error = CorrectionBatchTooManyFilesError(count=11, limit=10)
    assert (error.count, error.limit) == (11, 10)

"""Regression: database bind values never appear in the rendered log."""
import logging
from app.core.logging import SqlAlchemyParameterRedactionFilter, REDACTED_PARAMETERS


def test_sqlalchemy_log_interpolated_parameters_are_removed():
    record = logging.LogRecord(
        'sqlalchemy.engine.Engine', logging.INFO, __file__, 1,
        "SELECT ? parameters: ('PRIVATE_SOURCE',)", (), None,
    )
    assert SqlAlchemyParameterRedactionFilter().filter(record)
    assert 'PRIVATE_SOURCE' not in record.getMessage()
    assert REDACTED_PARAMETERS in record.getMessage()


def test_unrelated_app_messages_keep_their_parameters():
    record = logging.LogRecord('app.service', logging.INFO, __file__, 1, 'count=%s', (3,), None)
    assert SqlAlchemyParameterRedactionFilter().filter(record)
    assert record.getMessage() == 'count=3'

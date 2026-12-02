"""Regression: model explanations must not claim unperformed execution."""
import pytest
from app.services.correction_safety import assert_no_execution_claims
from app.services.correction_errors import CorrectionSafetyError


def test_unsupported_compile_claim_is_rejected():
    with pytest.raises(CorrectionSafetyError):
        assert_no_execution_claims('The corrected code compiles successfully.')


def test_explicit_failure_claim_is_allowed():
    assert_no_execution_claims('The code does not compile.')
    assert_no_execution_claims('O código não compila.')

"""Regression: corrected chunks retain source newline conventions."""
import pytest
from app.corrections.blocks import BlockApplicationError, prepare_block_text


def test_missing_terminal_newline_is_restored():
    assert prepare_block_text('old\n', 'new') == 'new\n'
    assert prepare_block_text('old', 'new') == 'new'


def test_whitespace_only_correction_is_rejected():
    with pytest.raises(BlockApplicationError):
        prepare_block_text('old\n', '  \n')

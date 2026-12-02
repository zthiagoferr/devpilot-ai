"""Regression: source locations must not alter diagnostic message identity."""
from app.diagnostics.text import normalize_message, normalize_anchor


def test_portuguese_line_reference_is_ignored():
    assert normalize_message('Falha na linha 14: valor ausente') == normalize_message('Falha na linha 92: valor ausente')


def test_anchor_collapses_newlines_and_spaces():
    assert normalize_anchor('  Erro\n   no bloco  ') == 'erro no bloco'

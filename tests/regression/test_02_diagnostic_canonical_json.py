"""Regression: fingerprints require stable, Unicode-safe serialization."""
from app.diagnostics.fingerprint import canonical_json, base_id_for


def test_canonical_json_is_insertion_order_independent():
    assert canonical_json({'b': 2, 'a': 1}) == canonical_json({'a': 1, 'b': 2})


def test_fingerprint_does_not_change_on_line_reference_only():
    common = dict(language='python', file='src/code.py', rule_id='PY-1', kind='error')
    assert base_id_for(**common, anchor='Erro na linha 8') == base_id_for(**common, anchor='Erro na linha 80')

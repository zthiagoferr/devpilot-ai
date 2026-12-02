"""Regression: source paths may come from Windows and cached URLs."""
from app.languages.detector import language_for_extension


def test_windows_paths_and_query_strings_are_supported():
    assert language_for_extension(r'C:\workspace\MAIN.PY?v=2') == 'python'
    assert language_for_extension('web/app.MJS#version') == 'javascript'


def test_unrecognized_and_missing_extensions_are_safe():
    assert language_for_extension('src/Makefile') is None
    assert language_for_extension('') is None

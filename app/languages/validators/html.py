"""Structural validator for HTML5 documents using :mod:`html.parser`.

The parser is tolerant by design, so the validator adds the checks the parser
does not enforce: document skeleton, tag balance, unique ids, image alt text,
input labels, document title, safe ``target="_blank"`` links, labeled buttons,
and repository reference resolution.
"""

from __future__ import annotations

import re
from dataclasses import replace
from html.parser import HTMLParser

from app.languages.base import (
    Detection,
    LanguageIssue,
    ValidationContext,
    ValidationResult,
    compute_score,
)
from app.languages.references import (
    classify_reference,
    iter_html_references,
    normalize_repo_path,
)

#: Deterministic checks implemented by this validator and what it does not cover.
COVERAGE: dict[str, list[str]] = {
    "checks": [
        "structure",
        "tags",
        "attributes",
        "accessibility",
        "references",
        "document_metadata",
        "link_targets",
        "form_controls",
        "form_security",
        "document_semantics",
    ],
    "limitations": [
        "No browser or runtime analysis",
        "Structural and basic accessibility checks only; not an HTML validator",
        "Reference resolution depends on the supplied repository context",
        (
            "Landmark/heading recommendations are emitted only for documents "
            "that contain a form; arbitrary fragments are not judged for "
            "document landmarks"
        ),
    ],
}

_UNSAFE_TARGET_TAGS = frozenset({"a", "area"})

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

#: Open tag -> tags that implicitly close it (HTML5 optional end tags). When a
#: start tag appears whose name is in the set of the open element on top of the
#: stack, the open element is closed without requiring an explicit end tag.
_OPTIONAL_CLOSE_MAP: dict[str, frozenset[str]] = {
    "li": frozenset({"li"}),
    # <p> is closed by the next flow-content block element. Closing it when
    # those elements start avoids a false "unclosed_tag" on valid HTML5.
    "p": frozenset(
        {
            "p",
            "div",
            "ul",
            "ol",
            "li",
            "section",
            "header",
            "footer",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "table",
            "form",
            "hr",
            "pre",
            "blockquote",
            "address",
            "main",
            "nav",
            "aside",
            "article",
            "figure",
            "fieldset",
            "dl",
            "details",
            "dialog",
            "menu",
        }
    ),
    "dt": frozenset({"dt", "dd"}),
    "dd": frozenset({"dt", "dd"}),
    "tr": frozenset({"tr"}),
    "td": frozenset({"td", "th"}),
    "th": frozenset({"td", "th"}),
    "option": frozenset({"option"}),
}

_UNLABELED_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})

#: Input types that do not submit a value of their own; a missing ``name`` is
#: valid for them, so the form-data check skips these controls.
_UNNAMED_CONTROL_TYPES = frozenset({"submit", "button", "reset", "image"})

#: A field is considered an age field when its name/id/placeholder carries an
#: ``age``/``idade`` token.
_AGE_FIELD_RE = re.compile(r"(?:^|[^a-z])(?:age|idade)(?:$|[^a-z])", re.IGNORECASE)

#: A field is considered an e-mail field when its name/id/placeholder carries an
#: ``email``/``e-mail`` token.
_EMAIL_FIELD_RE = re.compile(
    r"(?:^|[^a-z])(?:e-?mail)(?:$|[^a-z])",
    re.IGNORECASE,
)

_FORM_CONTROL_TAGS = frozenset({"input", "select", "textarea"})

#: Causes that need the whole document: tag balance, the document skeleton and
#: ids duplicated across otherwise independent top-level elements. Chunked
#: validation emits these only from the global pass.
_HTML_GLOBAL_CAUSES: frozenset[str] = frozenset(
    {
        "unclosed_tag",
        "unexpected_closing_tag",
        "missing_doctype",
        "missing_title",
        "missing_html_tag",
        "missing_head_tag",
        "missing_body_tag",
        "missing_viewport",
        "duplicate_id",
        # Form state (open form, controls inside it) and document landmarks
        # cannot be decided from one independent block.
        "input_missing_name",
        "password_not_required",
        "age_allows_negative",
        "prefilled_password",
        "password_missing_autocomplete",
        "email_input_type",
        "unsafe_form_method",
        "button_missing_type",
        "button_not_submit",
        "missing_fieldset",
        "missing_main",
        "missing_h1",
        "multiple_h1",
    }
)


class HtmlValidator:
    """Perform structural checks on an HTML document."""

    language = "html"
    coverage = COVERAGE

    def validate(
        self,
        source: str,
        context: ValidationContext | None = None,
    ) -> ValidationResult:
        """Return deterministic findings for ``source``."""
        context = context or ValidationContext()
        text = source[1:] if source.startswith("\ufeff") else source
        parser = _HtmlAnalyzer(text)
        issues = [
            issue if issue.file is not None else replace(issue, file=context.path)
            for issue in parser.issues
        ]

        issues.extend(_check_references(text, context))

        issue_tuple = tuple(issues)
        if issue_tuple:
            summary = f"HTML structural checks reported {len(issue_tuple)} issue(s)."
        else:
            summary = "HTML structural checks found no issues."
        return ValidationResult(
            language=self.language,
            detection=_detection(),
            issues=issue_tuple,
            score=compute_score(issue_tuple),
            summary=summary,
            metadata={
                "validator": {
                    "name": "html_parser",
                    "official": False,
                    "disclaimer": (
                        "Structural analysis only. No browser or build tool is run."
                    ),
                },
                "coverage": dict(COVERAGE),
            },
        )

    def validate_local(
        self,
        source: str,
        context: ValidationContext | None = None,
    ) -> list[LanguageIssue]:
        """Return findings that are safe for one independent top-level block."""
        result = self.validate(source, context)
        return [
            issue for issue in result.issues if issue.cause not in _HTML_GLOBAL_CAUSES
        ]

    def validate_global(
        self,
        source: str,
        context: ValidationContext | None = None,
    ) -> ValidationResult:
        """Return whole-document and structural findings."""
        result = self.validate(source, context)
        issues = tuple(
            issue for issue in result.issues if issue.cause in _HTML_GLOBAL_CAUSES
        )
        return replace(
            result,
            issues=issues,
            score=compute_score(issues),
            summary=(
                f"HTML structural checks reported {len(issues)} issue(s)."
                if issues
                else "HTML structural checks found no issues."
            ),
        )


def _detection() -> Detection:
    return Detection(
        language="html",
        source="extension",
        confidence=0.99,
        reason="html_validator",
        candidates=(("html", 0.99),),
    )


def _issue(
    severity: str,
    message: str,
    cause: str,
    context: ValidationContext,
    line: int | None = None,
    column: int | None = None,
) -> LanguageIssue:
    return LanguageIssue(
        severity=severity,  # type: ignore[arg-type]
        message=message,
        cause=cause,
        file=context.path,
        line=line,
        column=column,
        language="html",
    )


class _HtmlAnalyzer(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._source = source
        self.issues: list[LanguageIssue] = []
        self._stack: list[tuple[str, int, int]] = []
        self._saw_html = False
        self._saw_head = False
        self._saw_body = False
        self._saw_doctype = False
        self._saw_viewport = False
        self._saw_title = False
        self._open_buttons: list[dict[str, object]] = []
        self._ids: dict[str, int] = {}
        self._label_for: set[str] = set()
        self._inputs: list[dict[str, object]] = []
        self._controls: list[dict[str, object]] = []
        self._forms: list[dict[str, object]] = []
        self._open_forms: list[dict[str, object]] = []
        self._heading_lines: list[tuple[int, int]] = []
        self._saw_main = False
        self._body_line: int | None = None

        self.feed(source)
        self.close()
        self._finish()

    def handle_decl(self, decl: str) -> None:
        if decl.strip().lower().startswith("doctype html"):
            self._saw_doctype = True

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        self._start(tag, attrs, self_closing=False)

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        self._start(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._close_form()
        if tag == "button":
            self._close_button()
        if tag in _VOID_TAGS:
            return
        line, column = self.getpos()
        column += 1

        matching_index = next(
            (
                index
                for index in range(len(self._stack) - 1, -1, -1)
                if self._stack[index][0] == tag
            ),
            None,
        )
        if matching_index is None:
            self.issues.append(
                _issue(
                    "high",
                    f"Closing tag '</{tag}>' has no matching opening tag.",
                    "unexpected_closing_tag",
                    _context(None),
                    line,
                    column,
                )
            )
            return

        for open_tag, open_line, open_column in self._stack[matching_index + 1 :]:
            self.issues.append(
                _issue(
                    "high",
                    f"Tag '<{open_tag}>' is not closed before '</{tag}>'.",
                    "unclosed_tag",
                    _context(None),
                    open_line,
                    open_column,
                )
            )
        del self._stack[matching_index:]

    def _start(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        *,
        self_closing: bool,
    ) -> None:
        values = {name.lower(): value for name, value in attrs}
        line, column = self.getpos()
        column += 1

        # A descendant carrying its own accessible name labels the enclosing
        # button (e.g. an icon or wrapper with aria-label).
        if tag != "button" and self._open_buttons and (
            (values.get("aria-label") or "").strip()
            or (values.get("aria-labelledby") or "").strip()
        ):
            self._open_buttons[-1]["has_content"] = True

        if tag == "html":
            self._saw_html = True
            if not (values.get("lang") or "").strip():
                self.issues.append(
                    _issue(
                        "low",
                        "The <html> element has no lang attribute.",
                        "missing_lang",
                        _context(None),
                        line,
                        column,
                    )
                )
        elif tag == "head":
            self._saw_head = True
        elif tag == "body":
            self._saw_body = True
            self._body_line = line
        elif tag == "main":
            self._saw_main = True
        elif tag == "h1":
            self._heading_lines.append((line, column))
        elif tag == "meta":
            if (values.get("name") or "").strip().lower() == "viewport":
                self._saw_viewport = True
        elif tag == "title":
            # A <title> inside <svg> names the graphic, not the document.
            if not any(entry[0] == "svg" for entry in self._stack):
                self._saw_title = True
        elif tag in _UNSAFE_TARGET_TAGS:
            self._check_link_target(tag, values, line, column)
        elif tag == "form":
            record: dict[str, object] = {
                "attrs": values,
                "line": line,
                "column": column,
                "controls": [],
                "buttons": [],
                "has_fieldset": False,
            }
            self._forms.append(record)
            self._open_forms.append(record)
        elif tag == "fieldset":
            if self._open_forms:
                self._open_forms[-1]["has_fieldset"] = True
        elif tag in _FORM_CONTROL_TAGS:
            record = {
                "tag": tag,
                "attrs": values,
                "line": line,
                "column": column,
                "enclosed_in_label": any(
                    entry[0] == "label" for entry in self._stack
                ),
                "form": self._open_forms[-1] if self._open_forms else None,
            }
            self._controls.append(record)
            if tag == "input":
                self._inputs.append(record)
            if self._open_forms:
                controls = self._open_forms[-1]["controls"]
                assert isinstance(controls, list)
                controls.append(record)
        elif tag == "button" and not self_closing:
            self._open_buttons.append(
                {
                    "line": line,
                    "column": column,
                    "has_content": bool(
                        (values.get("aria-label") or "").strip()
                        or (values.get("aria-labelledby") or "").strip()
                        or (values.get("title") or "").strip()
                    ),
                }
            )
            if self._open_forms:
                buttons = self._open_forms[-1]["buttons"]
                assert isinstance(buttons, list)
                buttons.append(
                    {
                        "attrs": values,
                        "line": line,
                        "column": column,
                    }
                )
        elif tag == "label":
            target = (values.get("for") or "").strip()
            if target:
                self._label_for.add(target)
        elif tag == "img":
            if "alt" not in values:
                self.issues.append(
                    _issue(
                        "medium",
                        "Image is missing an alt attribute.",
                        "missing_alt",
                        _context(None),
                        line,
                        column,
                    )
                )
            elif self._open_buttons and (values.get("alt") or "").strip():
                # An icon button is labeled by the alt text of its image.
                self._open_buttons[-1]["has_content"] = True

        element_id = (values.get("id") or "").strip()
        if element_id:
            if element_id in self._ids:
                self.issues.append(
                    _issue(
                        "medium",
                        f"Duplicate id '{element_id}'.",
                        "duplicate_id",
                        _context(None),
                        line,
                        column,
                    )
                )
            else:
                self._ids[element_id] = line

        # Pop every open element implicitly closed by ``tag`` (for example
        # ``<li><p>text<li>`` closes both the paragraph and the item). This
        # runs before the void-tag return so ``<hr>`` also closes ``<p>``.
        while self._stack and tag in _OPTIONAL_CLOSE_MAP.get(
            self._stack[-1][0], frozenset()
        ):
            self._stack.pop()

        if self_closing or tag in _VOID_TAGS:
            return

        self._stack.append((tag, line, column))

    def _finish(self) -> None:
        if not self._saw_doctype:
            self.issues.append(
                _issue(
                    "low",
                    "Document is missing a <!DOCTYPE html> declaration.",
                    "missing_doctype",
                    _context(None),
                    1,
                    1,
                )
            )
        if not self._saw_title:
            self.issues.append(
                _issue(
                    "low",
                    "Document has no <title> element.",
                    "missing_title",
                    _context(None),
                    1,
                    1,
                )
            )
        for tag, cause in (
            ("html", "missing_html_tag"),
            ("head", "missing_head_tag"),
            ("body", "missing_body_tag"),
        ):
            present = {
                "html": self._saw_html,
                "head": self._saw_head,
                "body": self._saw_body,
            }[tag]
            if not present:
                self.issues.append(
                    _issue(
                        "medium",
                        f"Document is missing a <{tag}> element.",
                        cause,
                        _context(None),
                        1,
                        1,
                    )
                )

        if not self._saw_viewport:
            self.issues.append(
                _issue(
                    "low",
                    "Document has no viewport meta tag.",
                    "missing_viewport",
                    _context(None),
                    1,
                    1,
                )
            )

        for tag, line, column in self._stack:
            self.issues.append(
                _issue(
                    "high",
                    f"Tag '<{tag}>' is not closed.",
                    "unclosed_tag",
                    _context(None),
                    line,
                    column,
                )
            )

        for record in self._inputs:
            self._check_input_label(record)

        self._check_controls()
        self._check_forms()
        self._check_document_semantics()

    def handle_data(self, data: str) -> None:
        if self._open_buttons and data.strip():
            self._open_buttons[-1]["has_content"] = True

    def _close_form(self) -> None:
        if self._open_forms:
            self._open_forms.pop()

    def _close_button(self) -> None:
        if not self._open_buttons:
            return
        record = self._open_buttons.pop()
        if record["has_content"]:
            return
        self.issues.append(
            _issue(
                "low",
                (
                    "The <button> element has no text content, aria-label, "
                    "or title."
                ),
                "button_without_label",
                _context(None),
                int(record["line"]),  # type: ignore[arg-type]
                int(record["column"]),  # type: ignore[arg-type]
            )
        )

    def _check_link_target(
        self,
        tag: str,
        values: dict[str, str | None],
        line: int,
        column: int,
    ) -> None:
        if (values.get("target") or "").strip().lower() != "_blank":
            return
        rel_tokens = {
            token
            for token in (values.get("rel") or "").lower().split()
            if token
        }
        if rel_tokens & {"noopener", "noreferrer"}:
            return
        self.issues.append(
            _issue(
                "low",
                (
                    f"<{tag}> opens a new tab (target=\"_blank\") without "
                    'rel="noopener" or rel="noreferrer".'
                ),
                "unsafe_target_blank",
                _context(None),
                line,
                column,
            )
        )

    def _check_controls(self) -> None:
        for record in self._controls:
            attrs = _attrs_of(record)
            tag = str(record.get("tag") or "input")
            control_type = _control_type(tag, attrs)
            line = _record_int(record, "line")
            column = _record_int(record, "column")

            if not (tag == "input" and control_type in _UNNAMED_CONTROL_TYPES):
                if not (attrs.get("name") or "").strip():
                    self.issues.append(
                        _issue(
                            "medium",
                            f"Form control <{tag}> has no name attribute.",
                            "input_missing_name",
                            _context(None),
                            line,
                            column,
                        )
                    )

            if tag != "input":
                continue

            if control_type == "password":
                if record.get("form") is not None and "required" not in attrs:
                    self.issues.append(
                        _issue(
                            "medium",
                            "Password field is not marked as required.",
                            "password_not_required",
                            _context(None),
                            line,
                            column,
                        )
                    )
                if (attrs.get("value") or "").strip():
                    self.issues.append(
                        _issue(
                            "high",
                            "Password field is pre-filled with a value.",
                            "prefilled_password",
                            _context(None),
                            line,
                            column,
                        )
                    )
                if not (attrs.get("autocomplete") or "").strip():
                    self.issues.append(
                        _issue(
                            "low",
                            "Password field has no autocomplete attribute.",
                            "password_missing_autocomplete",
                            _context(None),
                            line,
                            column,
                        )
                    )

            if control_type == "number" and _matches_field(attrs, _AGE_FIELD_RE):
                minimum = (attrs.get("min") or "").strip()
                if _is_negative_number(minimum):
                    self.issues.append(
                        _issue(
                            "medium",
                            f"Age field accepts a negative minimum (min='{minimum}').",
                            "age_allows_negative",
                            _context(None),
                            line,
                            column,
                        )
                    )

            if control_type in {"", "text"} and _matches_field(
                attrs, _EMAIL_FIELD_RE
            ):
                self.issues.append(
                    _issue(
                        "low",
                        'E-mail field does not use type="email".',
                        "email_input_type",
                        _context(None),
                        line,
                        column,
                    )
                )

    def _check_forms(self) -> None:
        for form in self._forms:
            attrs = _attrs_of(form)
            line = _record_int(form, "line")
            column = _record_int(form, "column")
            controls = form.get("controls") or []
            buttons = form.get("buttons") or []
            assert isinstance(controls, list)
            assert isinstance(buttons, list)

            pass_controls = [
                control
                for control in controls
                if _control_type(
                    str(control.get("tag") or ""),
                    _attrs_of(control),
                )
                == "password"
            ]
            method = (attrs.get("method") or "get").strip().lower()

            if method == "get" and pass_controls:
                self.issues.append(
                    _issue(
                        "high",
                        (
                            'Form submits a password field with method="get", '
                            "exposing it in the URL."
                        ),
                        "unsafe_form_method",
                        _context(None),
                        line,
                        column,
                    )
                )

            if (
                pass_controls
                and len(controls) > 2
                and not form.get("has_fieldset")
            ):
                self.issues.append(
                    _issue(
                        "low",
                        (
                            "Password form groups more than two controls "
                            "without a <fieldset>."
                        ),
                        "missing_fieldset",
                        _context(None),
                        line,
                        column,
                    )
                )

            for button in buttons:
                button_attrs = _attrs_of(button)
                button_type = (
                    (button_attrs.get("type") or "").strip().lower()
                )
                button_line = _record_int(button, "line")
                button_column = _record_int(button, "column")
                if not button_type:
                    self.issues.append(
                        _issue(
                            "low",
                            (
                                "The <button> in a form has no type attribute; "
                                "the default is submit."
                            ),
                            "button_missing_type",
                            _context(None),
                            button_line,
                            button_column,
                        )
                    )
                    continue
                if button_type != "button" or not pass_controls:
                    continue
                has_submit = any(
                    _control_type(
                        str(control.get("tag") or ""),
                        _attrs_of(control),
                    )
                    in {"submit", "image"}
                    for control in controls
                ) or any(
                    other is not button
                    and (
                        _attrs_of(other).get("type") or ""
                    ).strip().lower()
                    in {"", "submit"}
                    for other in buttons
                )
                has_handler = bool(
                    (button_attrs.get("onclick") or "").strip()
                ) or "formaction" in button_attrs
                if not has_submit and not has_handler:
                    self.issues.append(
                        _issue(
                            "medium",
                            (
                                "The only button in a password form does not "
                                "submit the form."
                            ),
                            "button_not_submit",
                            _context(None),
                            button_line,
                            button_column,
                        )
                    )

    def _check_document_semantics(self) -> None:
        # Only full pages that contain a form are judged for landmarks and
        # heading structure; arbitrary fragments are not.
        if not self._saw_body or not self._forms:
            return
        line = self._body_line or 1
        if not self._saw_main:
            self.issues.append(
                _issue(
                    "low",
                    "Document has no <main> landmark.",
                    "missing_main",
                    _context(None),
                    line,
                    1,
                )
            )
        if not self._heading_lines:
            self.issues.append(
                _issue(
                    "low",
                    "Document has no <h1> heading.",
                    "missing_h1",
                    _context(None),
                    line,
                    1,
                )
            )
        elif len(self._heading_lines) > 1:
            heading_line, heading_column = self._heading_lines[1]
            self.issues.append(
                _issue(
                    "low",
                    "Document has more than one <h1> heading.",
                    "multiple_h1",
                    _context(None),
                    heading_line,
                    heading_column,
                )
            )

    def _check_input_label(self, record: dict[str, object]) -> None:
        attrs = record["attrs"]
        assert isinstance(attrs, dict)
        values = {str(key): value for key, value in attrs.items()}
        input_type = (values.get("type") or "text").strip().lower()
        if input_type in _UNLABELED_INPUT_TYPES:
            return
        if (values.get("aria-label") or "").strip():
            return
        if (values.get("aria-labelledby") or "").strip():
            return
        if record.get("enclosed_in_label"):
            return
        element_id = (values.get("id") or "").strip()
        if element_id and element_id in self._label_for:
            return

        self.issues.append(
            _issue(
                "medium",
                "Input element has no associated label.",
                "missing_label",
                _context(None),
                int(record["line"]),  # type: ignore[arg-type]
                int(record["column"]),  # type: ignore[arg-type]
            )
        )


def _attrs_of(record: dict[str, object]) -> dict[str, str | None]:
    attrs = record.get("attrs")
    if not isinstance(attrs, dict):
        return {}
    return {str(key): value for key, value in attrs.items()}


def _record_int(record: dict[str, object], key: str) -> int | None:
    value = record.get(key)
    return value if isinstance(value, int) else None


def _control_type(tag: str, attrs: dict[str, str | None]) -> str:
    if tag != "input":
        return ""
    return (attrs.get("type") or "text").strip().lower()


def _matches_field(
    attrs: dict[str, str | None],
    pattern: re.Pattern[str],
) -> bool:
    haystack = " ".join(
        (attrs.get(key) or "")
        for key in ("name", "id", "placeholder")
    )
    return pattern.search(haystack) is not None


def _is_negative_number(value: str) -> bool:
    if not value:
        return False
    try:
        return float(value) < 0
    except ValueError:
        return False


def _check_references(source: str, context: ValidationContext) -> list[LanguageIssue]:
    if not context.known_paths:
        return []

    complete = context.tree_complete and not context.truncated
    issues: list[LanguageIssue] = []
    for reference in iter_html_references(source):
        normalized = normalize_repo_path(context.path or "", reference.raw)
        target = normalized if normalized is not None else reference.raw
        classification = classify_reference(
            target,
            known_paths=context.known_paths,
            tree_complete=complete,
        )
        if classification == "missing":
            issues.append(
                _issue(
                    "high",
                    f"Referenced file '{reference.raw}' was not found in the repository tree.",
                    "reference_missing",
                    context,
                    reference.line,
                    reference.column,
                )
            )
        elif classification == "unknown":
            issues.append(
                _issue(
                    "info",
                    (
                        f"Referenced file '{reference.raw}' could not be checked "
                        "because the repository tree is incomplete."
                    ),
                    "reference_unknown",
                    context,
                    reference.line,
                    reference.column,
                )
            )
    return issues


def _context(path: str | None) -> ValidationContext:
    """Internal placeholder context; file names are filled by ``_check_references``.

    Tag-level issues do not need a repository path and are left with ``file``
    unset. The public validator could inject it, but keeping the placeholder
    local avoids making the parser stateful with repository concerns.
    """
    return ValidationContext(path=path)

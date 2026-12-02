"""Tests for the HTML structural validator."""

from __future__ import annotations

from app.languages.base import ValidationContext
from app.languages.validators.html import HtmlValidator
from tests.fixtures import manual_samples

VALID_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Example</title>
</head>
<body>
  <h1>Title</h1>
  <img src="logo.png" alt="Logo">
  <label for="name">Name</label>
  <input id="name" name="name" type="text">
</body>
</html>
"""


def validate(source: str, context: ValidationContext | None = None):
    return HtmlValidator().validate(source, context or ValidationContext())


def causes(result) -> list[str]:
    return [issue.cause for issue in result.issues]


def test_valid_html_has_no_issues() -> None:
    result = validate(VALID_HTML)

    assert result.language == "html"
    assert result.issues == ()
    assert result.score == 100
    assert result.metadata["validator"]["name"] == "html_parser"


def test_duplicate_ids_are_medium() -> None:
    source = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta name='viewport' content='width=device-width'></head><body>"
        "<div id='same'></div><div id='same'></div>"
        "</body></html>"
    )
    result = validate(source)
    duplicates = [issue for issue in result.issues if issue.cause == "duplicate_id"]

    assert len(duplicates) == 1
    assert duplicates[0].severity == "medium"


def test_image_without_alt_is_medium() -> None:
    result = validate(VALID_HTML.replace(' alt="Logo"', ""))
    missing = [issue for issue in result.issues if issue.cause == "missing_alt"]

    assert len(missing) == 1
    assert missing[0].severity == "medium"


def test_empty_alt_is_allowed() -> None:
    result = validate(VALID_HTML.replace(' alt="Logo"', ' alt=""'))
    assert "missing_alt" not in causes(result)


def test_input_without_label_is_medium() -> None:
    source = VALID_HTML.replace('<label for="name">Name</label>\n  ', "")
    result = validate(source)
    missing = [issue for issue in result.issues if issue.cause == "missing_label"]

    assert len(missing) == 1
    assert missing[0].severity == "medium"


def test_input_with_aria_label_is_allowed() -> None:
    source = VALID_HTML.replace(
        '<label for="name">Name</label>\n  ',
        "",
    ).replace('id="name"', 'id="name" aria-label="Name"')
    result = validate(source)
    assert "missing_label" not in causes(result)


def test_input_with_wrapping_label_is_allowed() -> None:
    source = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta name='viewport' content='width=device-width'></head><body>"
        "<label>Name <input type='text'></label>"
        "</body></html>"
    )
    result = validate(source)
    assert "missing_label" not in causes(result)


def test_missing_viewport_is_low() -> None:
    source = VALID_HTML.replace(
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n',
        "",
    )
    result = validate(source)
    viewport = [issue for issue in result.issues if issue.cause == "missing_viewport"]

    assert len(viewport) == 1
    assert viewport[0].severity == "low"


def test_missing_doctype_and_skeleton() -> None:
    result = validate("<p>fragment</p>")
    result_causes = causes(result)

    assert "missing_doctype" in result_causes
    assert "missing_html_tag" in result_causes
    assert "missing_head_tag" in result_causes
    assert "missing_body_tag" in result_causes


def test_missing_lang_is_low() -> None:
    source = VALID_HTML.replace(' lang="en"', "")
    result = validate(source)
    missing = [issue for issue in result.issues if issue.cause == "missing_lang"]

    assert len(missing) == 1
    assert missing[0].severity == "low"


def test_unclosed_tag_is_high() -> None:
    source = VALID_HTML.replace("</h1>", "")
    result = validate(source)
    unclosed = [issue for issue in result.issues if issue.cause == "unclosed_tag"]

    assert len(unclosed) == 1
    assert unclosed[0].severity == "high"
    assert unclosed[0].line == 8


def test_unexpected_closing_tag_is_high() -> None:
    source = VALID_HTML.replace("</body>", "</div></body>")
    result = validate(source)
    unexpected = [
        issue for issue in result.issues if issue.cause == "unexpected_closing_tag"
    ]

    assert len(unexpected) == 1
    assert unexpected[0].severity == "high"


def test_missing_reference_when_tree_is_complete() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="css/app.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png"}),
        tree_complete=True,
    )
    result = validate(source, context)
    missing = [issue for issue in result.issues if issue.cause == "reference_missing"]

    assert len(missing) == 1
    assert missing[0].severity == "high"
    assert missing[0].line == 6


def test_resolved_reference_is_silent() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="css/app.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png", "css/app.css"}),
        tree_complete=True,
    )
    result = validate(source, context)
    assert "reference_missing" not in causes(result)
    assert "reference_unknown" not in causes(result)


def test_external_reference_is_ignored() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="https://cdn.example/app.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png"}),
        tree_complete=True,
    )
    result = validate(source, context)
    assert "reference_missing" not in causes(result)


def test_unknown_reference_when_tree_is_incomplete() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="css/app.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png"}),
        tree_complete=False,
    )
    result = validate(source, context)
    unknown = [issue for issue in result.issues if issue.cause == "reference_unknown"]

    assert len(unknown) == 1
    assert unknown[0].severity == "info"


def test_no_reference_issues_without_repository_context() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="does-not-exist.css">\n</head>',
    )
    result = validate(source)
    assert "reference_missing" not in causes(result)


def test_placeholder_reference_is_unknown_instead_of_missing() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="{{ base }}/style.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png"}),
        tree_complete=True,
    )
    result = validate(source, context)

    assert "reference_missing" not in causes(result)
    unknown = [issue for issue in result.issues if issue.cause == "reference_unknown"]
    assert len(unknown) == 1
    assert unknown[0].severity == "info"


def test_drive_qualified_reference_is_unknown_instead_of_missing() -> None:
    source = VALID_HTML.replace(
        "</head>",
        '  <link rel="stylesheet" href="C:\\site\\style.css">\n</head>',
    )
    context = ValidationContext(
        path="index.html",
        known_paths=frozenset({"index.html", "logo.png"}),
        tree_complete=True,
    )
    result = validate(source, context)

    assert "reference_missing" not in causes(result)
    assert "reference_unknown" in causes(result)


def test_paragraph_is_implicitly_closed_by_a_block_element() -> None:
    source = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta name='viewport' content='width=device-width'></head><body>"
        "<p>texto<div>x</div>"
        "</body></html>"
    )
    result = validate(source)

    assert "unclosed_tag" not in causes(result)


def test_paragraph_still_open_at_eof_remains_high() -> None:
    source = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta name='viewport' content='width=device-width'></head><body>"
        "<p>ainda aberto"
        "</body></html>"
    )
    result = validate(source)
    unclosed = [issue for issue in result.issues if issue.cause == "unclosed_tag"]

    assert len(unclosed) == 1
    assert "'<p>'" in unclosed[0].message
    assert unclosed[0].severity == "high"


def test_crlf_and_bom_do_not_create_false_positives() -> None:
    source = "\ufeff" + VALID_HTML.replace("\n", "\r\n")
    result = validate(source)

    assert result.issues == ()


def test_manual_gaps_are_reported_once_each() -> None:
    result = validate(manual_samples.MANUAL_HTML_GAPS)
    result_causes = causes(result)

    assert result_causes.count("missing_title") == 1
    assert result_causes.count("unsafe_target_blank") == 1
    assert result_causes.count("button_without_label") == 1
    # The pre-existing checks keep firing on the same document.
    assert "missing_alt" in result_causes
    assert "missing_label" in result_causes

    by_cause = {issue.cause: issue for issue in result.issues}
    assert by_cause["missing_title"].severity == "low"
    assert by_cause["unsafe_target_blank"].severity == "low"
    assert by_cause["button_without_label"].severity == "low"


def test_missing_title_is_low() -> None:
    source = VALID_HTML.replace("  <title>Example</title>\n", "")
    result = validate(source)
    title = [issue for issue in result.issues if issue.cause == "missing_title"]

    assert len(title) == 1
    assert title[0].severity == "low"


def test_present_title_is_silent() -> None:
    result = validate(VALID_HTML)
    assert "missing_title" not in causes(result)


def test_target_blank_without_noopener_is_low() -> None:
    source = VALID_HTML.replace(
        "</body>",
        '<a href="https://example.com" target="_blank">site</a>\n</body>',
    )
    result = validate(source)
    unsafe = [issue for issue in result.issues if issue.cause == "unsafe_target_blank"]

    assert len(unsafe) == 1
    assert unsafe[0].severity == "low"
    assert unsafe[0].line == 12


def test_target_blank_with_rel_noopener_or_noreferrer_is_silent() -> None:
    source = VALID_HTML.replace(
        "</body>",
        (
            '<a href="https://example.com" target="_blank" rel="noopener">a</a>\n'
            '<a href="https://example.com" target="_blank" rel="noreferrer">b</a>\n'
            '<a href="https://example.com" target="_blank"'
            ' rel="noopener noreferrer">c</a>\n'
            '<a href="/local">d</a>\n'
            "</body>"
        ),
    )
    result = validate(source)
    assert "unsafe_target_blank" not in causes(result)


def test_button_without_text_or_aria_label_is_low() -> None:
    source = VALID_HTML.replace("</body>", "<button></button>\n</body>")
    result = validate(source)
    buttons = [
        issue for issue in result.issues if issue.cause == "button_without_label"
    ]

    assert len(buttons) == 1
    assert buttons[0].severity == "low"
    assert buttons[0].line == 12


def test_button_with_text_child_or_aria_label_is_silent() -> None:
    source = VALID_HTML.replace(
        "</body>",
        (
            "<button>Save</button>\n"
            '<button aria-label="Close"></button>\n'
            "<button><span>OK</span></button>\n"
            "</body>"
        ),
    )
    result = validate(source)
    assert "button_without_label" not in causes(result)


def test_button_labeled_by_child_image_alt_or_descendant_aria_label_is_silent() -> None:
    source = VALID_HTML.replace(
        "</body>",
        (
            '<button><img src="close.svg" alt="Close"></button>\n'
            '<button><span aria-label="Search"></span></button>\n'
            "</body>"
        ),
    )
    result = validate(source)
    assert "button_without_label" not in causes(result)


def test_button_with_image_without_alt_still_reports_missing_label() -> None:
    source = VALID_HTML.replace(
        "</body>", '<button><img src="close.svg"></button>\n</body>'
    )
    result = validate(source)
    result_causes = causes(result)

    assert result_causes.count("button_without_label") == 1
    assert "missing_alt" in result_causes


def test_svg_title_does_not_satisfy_document_title() -> None:
    source = VALID_HTML.replace(
        "  <title>Example</title>\n",
        "",
    ).replace(
        "<img src=\"logo.png\" alt=\"Logo\">",
        '<svg><title>Icon</title></svg><img src="logo.png" alt="Logo">',
    )
    result = validate(source)
    result_causes = causes(result)

    assert result_causes.count("missing_title") == 1
    assert result_causes.count("unclosed_tag") == 0


def test_coverage_metadata_declares_new_checks() -> None:
    coverage = validate(VALID_HTML).metadata["coverage"]

    for check in ("document_metadata", "link_targets", "form_controls"):
        assert check in coverage["checks"]
    assert coverage["limitations"]


FORM_CLEAN = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Form</title>
</head>
<body>
<main>
<h1>Login</h1>
<form method="post" action="/login">
  <label for="user">User</label>
  <input id="user" name="user" type="text">
  <label for="pass">Password</label>
  <input id="pass" name="pass" type="password" required autocomplete="current-password">
  <button type="submit">Send</button>
</form>
</main>
</body>
</html>
"""


def test_well_formed_form_has_no_new_findings() -> None:
    """False-positive guard: name/required/autocomplete/method post are clean."""
    result = validate(FORM_CLEAN)
    new_causes = {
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
    assert not (set(causes(result)) & new_causes)


def test_input_without_name_is_medium() -> None:
    source = FORM_CLEAN.replace(' name="user"', "")
    result = validate(source)
    missing = [
        issue for issue in result.issues if issue.cause == "input_missing_name"
    ]

    assert len(missing) == 1
    assert missing[0].severity == "medium"
    assert missing[0].line == 12


def test_password_without_required_is_medium() -> None:
    source = FORM_CLEAN.replace(" required", "")
    result = validate(source)
    missing = [
        issue for issue in result.issues if issue.cause == "password_not_required"
    ]

    assert len(missing) == 1
    assert missing[0].severity == "medium"
    assert missing[0].line == 14


def test_age_field_with_negative_min_is_medium() -> None:
    source = FORM_CLEAN.replace(
        '<input id="user" name="user" type="text">',
        '<input id="age" name="age" type="number" min="-1">',
    )
    result = validate(source)
    age = [
        issue for issue in result.issues if issue.cause == "age_allows_negative"
    ]

    assert len(age) == 1
    assert age[0].severity == "medium"


def test_form_with_password_and_method_get_is_high() -> None:
    source = FORM_CLEAN.replace('method="post"', 'method="get"')
    result = validate(source)
    unsafe = [
        issue for issue in result.issues if issue.cause == "unsafe_form_method"
    ]

    assert len(unsafe) == 1
    assert unsafe[0].severity == "high"
    assert unsafe[0].line == 10


def test_prefilled_password_is_high() -> None:
    source = FORM_CLEAN.replace(
        'type="password" required',
        'type="password" value="secret" required',
    )
    result = validate(source)
    prefilled = [
        issue for issue in result.issues if issue.cause == "prefilled_password"
    ]

    assert len(prefilled) == 1
    assert prefilled[0].severity == "high"


def test_button_without_type_is_a_low_recommendation() -> None:
    source = FORM_CLEAN.replace('<button type="submit">', "<button>")
    result = validate(source)
    buttons = [
        issue for issue in result.issues if issue.cause == "button_missing_type"
    ]

    assert len(buttons) == 1
    assert buttons[0].severity == "low"
    assert buttons[0].kind == "recommendation"


def test_form_pages_get_semantic_recommendations() -> None:
    source = FORM_CLEAN.replace("<main>\n", "").replace("</main>\n", "")
    source = source.replace("<h1>Login</h1>\n", "")
    result = validate(source)
    result_causes = causes(result)

    assert result_causes.count("missing_main") == 1
    assert result_causes.count("missing_h1") == 1
    assert "missing_main" not in causes(validate(VALID_HTML))


def test_multiple_h1_is_a_recommendation() -> None:
    source = FORM_CLEAN.replace("<h1>Login</h1>", "<h1>Login</h1>\n<h1>Other</h1>")
    result = validate(source)
    headings = [issue for issue in result.issues if issue.cause == "multiple_h1"]

    assert len(headings) == 1
    assert headings[0].severity == "low"
    assert "missing_h1" not in causes(result)


def test_text_field_named_email_is_a_recommendation() -> None:
    source = FORM_CLEAN.replace(
        '<label for="user">User</label>', '<label for="email">Email</label>'
    ).replace(
        '<input id="user" name="user" type="text">',
        '<input id="email" name="email" type="text">',
    )
    result = validate(source)
    email = [issue for issue in result.issues if issue.cause == "email_input_type"]

    assert len(email) == 1
    assert email[0].severity == "low"
    assert email[0].kind == "recommendation"


def test_type_button_without_another_submit_is_a_warning() -> None:
    source = FORM_CLEAN.replace(
        '<button type="submit">Send</button>',
        '<button type="button">Send</button>',
    )
    result = validate(source)
    not_submit = [
        issue for issue in result.issues if issue.cause == "button_not_submit"
    ]

    assert len(not_submit) == 1
    assert not_submit[0].severity == "medium"

    handled = source.replace(
        '<button type="button">', '<button type="button" onclick="send()">'
    )
    assert "button_not_submit" not in causes(validate(handled))

    with_submit = FORM_CLEAN.replace(
        '<button type="submit">Send</button>',
        '<button type="button">Cancel</button>'
        '<button type="submit">Send</button>',
    )
    assert "button_not_submit" not in causes(validate(with_submit))

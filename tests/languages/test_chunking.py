"""Safe partitioning and chunked validation tests."""

from __future__ import annotations

import pytest

from app.languages.base import ValidationContext
from app.languages.chunked import STRUCTURAL_CAUSES
from app.languages.partition import PartitionLimits, partition_source
from app.languages.registry import validate_source
from tests.fixtures.generators import generate

#: Force a split for sources that are small in the test, while keeping the hard
#: limit high enough that the splitter (and not truncation) is exercised.
SMALL_LIMITS = PartitionLimits(
    split_lines=1,
    split_bytes=1,
    hard_lines=10_000,
    hard_bytes=10_000_000,
    chunk_target_lines=50,
)


def _assert_offsets(source: str, partition) -> None:
    assert "".join(chunk.text for chunk in partition.chunks) == source
    lines = source.splitlines(keepends=True)
    previous_end = 0
    for chunk in partition.chunks:
        assert chunk.start_offset >= previous_end
        assert chunk.end_offset > chunk.start_offset
        assert source[chunk.start_offset : chunk.end_offset] == chunk.text
        assert chunk.text == "".join(lines[chunk.start_line - 1 : chunk.end_line])
        previous_end = chunk.end_offset


@pytest.mark.parametrize("language", ["python", "advpl", "javascript", "html", "css"])
def test_partition_preserves_global_offsets(language: str) -> None:
    generated = generate(language, 1_000)
    partition = partition_source(generated.source, language, SMALL_LIMITS)

    assert partition.split is True
    assert partition.unsplittable is False
    assert len(partition.chunks) > 1
    _assert_offsets(generated.source, partition)
    assert partition.chunks[0].start_line == 1
    assert partition.chunks[-1].end_line == 1_000


def test_advpl_structural_cause_is_emitted_only_by_the_global_pass() -> None:
    source = (
        "User Function First()\n"
        "    Local nValue := 0\n"
        "    If nValue > 1\n"
        "        nValue := 2\n"
        "    Return nValue\n"
        "EndFunc\n"
        "User Function Second()\n"
        "    Local nValue := 0\n"
        "    If nValue > 1\n"
        "        nValue := 2\n"
        "    Return nValue\n"
        "EndFunc\n"
    )
    limits = PartitionLimits(
        split_lines=1,
        split_bytes=1,
        hard_lines=100,
        hard_bytes=10_000,
        chunk_target_lines=2,
    )
    partition = partition_source(source, "advpl", limits)
    assert [chunk.start_line for chunk in partition.chunks] == [1, 7]

    result = validate_source(
        source,
        requested_language="advpl",
        context=ValidationContext(),
        limits=limits,
    )

    structural = [
        (issue.cause, issue.line)
        for issue in result.issues
        if issue.cause in STRUCTURAL_CAUSES
    ]
    # Two unclosed If blocks, each emitted exactly once by the global pass.
    # A local pass emitting structural causes would duplicate them per chunk.
    assert structural == [
        ("unclosed_block", 3),
        ("unclosed_block", 9),
    ]
    assert result.metadata["chunked"] is True
    assert result.metadata["chunks"] == 2
    assert result.metadata["analysis_completeness"] == "complete"


@pytest.mark.parametrize(
    ("language", "source", "cause"),
    [
        ("javascript", "const value = (1;\n", "unbalanced_delimiters"),
        ("css", "body { color: red; ", "unbalanced_braces"),
        ("html", "<div><span></div>\n", "unclosed_tag"),
    ],
)
def test_unsafe_split_is_explicitly_incomplete(
    language: str,
    source: str,
    cause: str,
) -> None:
    result = validate_source(
        source,
        requested_language=language,
        context=ValidationContext(),
        limits=SMALL_LIMITS,
    )

    assert result.metadata["unsplittable"] is True
    assert result.metadata["source_truncated"] is False
    assert result.metadata["analysis_completeness"] == "incomplete"
    reasons = result.metadata["completeness_reasons"]
    assert "unsplittable" in reasons
    assert any(reason.startswith("unsplittable:") for reason in reasons)
    # The whole-file pass still reports the structural defect.
    assert any(issue.cause == cause for issue in result.issues)


def test_finding_near_line_8990_keeps_its_global_line() -> None:
    generated = generate("javascript", 9_000)
    lines = generated.source.splitlines()
    replacement = [f"// near-end filler {index}" for index in range(12)] + [
        "function generatedTail() {",
        "  let value = 0;",
        "  if (value = 1) {",  # global line 8990
        "    value += 1;",
        "  }",
        "  return value;",
        "}",
    ] + [f"// trailing filler {index}" for index in range(6)]
    assert len(replacement) == 25
    lines[8_975:9_000] = replacement
    source = "\n".join(lines) + "\n"
    assert len(source.splitlines()) == 9_000

    result = validate_source(
        source,
        requested_language="javascript",
        path="near-end.js",
        context=ValidationContext(path="near-end.js"),
    )

    matches = [
        issue
        for issue in result.issues
        if issue.cause == "assignment_in_condition" and issue.line == 8_990
    ]
    assert len(matches) == 1
    assert matches[0].file == "near-end.js"
    assert result.metadata["chunked"] is True
    assert result.metadata["source_truncated"] is False
    assert result.metadata["line_count"] == 9_000


def test_split_never_cuts_inside_a_template_literal() -> None:
    source = (
        "const payload = `\n"
        "line one\n"
        "SENTINEL-NOT-IN-A-CHUNK-BOUNDARY\n"
        "line three;\n"
        "`;\n"
        + "function generated(value) {\n"
        "  return value;\n"
        "}\n"
    ) * 20
    partition = partition_source(
        source,
        "javascript",
        PartitionLimits(
            split_lines=1,
            split_bytes=1,
            hard_lines=10_000,
            hard_bytes=10_000_000,
            chunk_target_lines=3,
        ),
    )

    assert (
        sum(
            chunk.text.count("SENTINEL-NOT-IN-A-CHUNK-BOUNDARY")
            for chunk in partition.chunks
        )
        == 20
    )
    # Templates are opaque to the splitter, so every chunk contains whole
    # backtick pairs (never half of a template literal).
    for chunk in partition.chunks:
        assert chunk.text.count("`") % 2 == 0

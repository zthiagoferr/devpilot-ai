"""Structural validator for CSS3 using a small deterministic scanner.

The validator checks brace/parenthesis balance, empty selectors, duplicate
properties in a block, ``!important`` usage, ``@import`` ordering, and
repository references. It also validates property names and values against a
curated subset of the specification: unknown properties are reported as
``unknown_property``, colors are checked for every color/paint property
(hexadecimal, color functions, and the 148 named colors), and units are checked
against the type expected by the property (``invalid_unit``).

Values that cannot be resolved statically are always accepted: CSS-wide
keywords, custom properties (``--*``), and the ``var()``/``env()``/``calc()``/
``clamp()``/``min()``/``max()``/``url()`` functions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from app.languages.base import (
    Detection,
    LanguageIssue,
    ValidationContext,
    ValidationResult,
    compute_score,
)
from app.languages.references import (
    classify_reference,
    iter_css_references,
    normalize_repo_path,
)

#: Deterministic checks implemented by this validator and what it does not cover.
COVERAGE: dict[str, list[str]] = {
    "checks": [
        "structure",
        "delimiters",
        "selectors",
        "declarations",
        "conventions",
        "imports",
        "references",
        "property_names",
        "value_types",
        "colors",
        "units",
        "alignment_values",
        "custom_properties",
        "keyframes",
        "media_queries",
        "layout_conflicts",
    ],
    "limitations": [
        "No browser or runtime analysis",
        (
            "Property names and values are checked against a curated subset of "
            "the specification; custom properties and var()/calc() are not "
            "resolved across files"
        ),
        (
            "Unused custom properties and missing responsive breakpoints are "
            "not reported: both depend on intent the stylesheet does not encode"
        ),
        "Structural checks only; not a CSS validator",
    ],
}

_PROPERTY_RE = re.compile(r"-{0,2}[A-Za-z_][\w-]*")
_IMPORTANT_RE = re.compile(r"!\s*important\b", re.IGNORECASE)

#: Causes that require the whole stylesheet. Chunked validation emits these
#: only from the global pass, so a split between rules never fabricates an
#: ``unbalanced_*`` finding.
_CSS_GLOBAL_CAUSES: frozenset[str] = frozenset(
    {
        "unbalanced_braces",
        "unbalanced_parentheses",
        "import_after_rules",
        # A custom property or @keyframes name may be defined in another
        # top-level block, so only the whole-stylesheet pass can resolve it.
        "undefined_variable",
        "undefined_keyframes",
        "incomplete_keyframes",
    }
)

#: Value categories used by the curated property table.
_COLOR = "color"
_PAINT = "paint"
_LENGTH = "length"
_LENGTH_PERCENTAGE = "length-percentage"
_TIME = "time"
_ANGLE = "angle"
_NUMBER = "number"
_NUMBER_OR_LENGTH = "number-or-length"
_INTEGER = "integer"
_TRACK = "track"
_OPAQUE = "opaque"

#: Curated property -> value category table. Anything outside this table and
#: without a vendor prefix is reported as ``unknown_property``.
_PROPERTIES: dict[str, str] = {
    # Box model and layout.
    "align-content": _OPAQUE,
    "align-items": _OPAQUE,
    "align-self": _OPAQUE,
    "aspect-ratio": _NUMBER,
    "block-size": _LENGTH_PERCENTAGE,
    "bottom": _LENGTH_PERCENTAGE,
    "box-sizing": _OPAQUE,
    "clear": _OPAQUE,
    "color-scheme": _OPAQUE,
    "container-name": _OPAQUE,
    "container-type": _OPAQUE,
    "content-visibility": _OPAQUE,
    "columns": _OPAQUE,
    "column-count": _INTEGER,
    "column-gap": _LENGTH_PERCENTAGE,
    "column-rule-color": _PAINT,
    "column-rule-style": _OPAQUE,
    "column-rule-width": _LENGTH,
    "column-span": _OPAQUE,
    "column-width": _LENGTH,
    "contain": _OPAQUE,
    "display": _OPAQUE,
    "flex": _OPAQUE,
    "flex-basis": _LENGTH_PERCENTAGE,
    "flex-direction": _OPAQUE,
    "flex-flow": _OPAQUE,
    "flex-grow": _NUMBER,
    "flex-shrink": _NUMBER,
    "flex-wrap": _OPAQUE,
    "float": _OPAQUE,
    "gap": _LENGTH_PERCENTAGE,
    "grid": _OPAQUE,
    "grid-area": _OPAQUE,
    "grid-auto-columns": _TRACK,
    "grid-auto-flow": _OPAQUE,
    "grid-auto-rows": _TRACK,
    "grid-column": _OPAQUE,
    "grid-column-end": _OPAQUE,
    "grid-column-start": _OPAQUE,
    "grid-row": _OPAQUE,
    "grid-row-end": _OPAQUE,
    "grid-row-start": _OPAQUE,
    "grid-template": _OPAQUE,
    "grid-template-areas": _OPAQUE,
    "grid-template-columns": _TRACK,
    "grid-template-rows": _TRACK,
    "height": _LENGTH_PERCENTAGE,
    "inline-size": _LENGTH_PERCENTAGE,
    "inset": _LENGTH_PERCENTAGE,
    "inset-block": _LENGTH_PERCENTAGE,
    "inset-block-end": _LENGTH_PERCENTAGE,
    "inset-block-start": _LENGTH_PERCENTAGE,
    "inset-inline": _LENGTH_PERCENTAGE,
    "inset-inline-end": _LENGTH_PERCENTAGE,
    "inset-inline-start": _LENGTH_PERCENTAGE,
    "justify-content": _OPAQUE,
    "justify-items": _OPAQUE,
    "justify-self": _OPAQUE,
    "left": _LENGTH_PERCENTAGE,
    "margin": _LENGTH_PERCENTAGE,
    "margin-block": _LENGTH_PERCENTAGE,
    "margin-block-end": _LENGTH_PERCENTAGE,
    "margin-block-start": _LENGTH_PERCENTAGE,
    "margin-bottom": _LENGTH_PERCENTAGE,
    "margin-inline": _LENGTH_PERCENTAGE,
    "margin-inline-end": _LENGTH_PERCENTAGE,
    "margin-inline-start": _LENGTH_PERCENTAGE,
    "margin-left": _LENGTH_PERCENTAGE,
    "margin-right": _LENGTH_PERCENTAGE,
    "margin-top": _LENGTH_PERCENTAGE,
    "max-height": _LENGTH_PERCENTAGE,
    "max-inline-size": _LENGTH_PERCENTAGE,
    "max-block-size": _LENGTH_PERCENTAGE,
    "max-width": _LENGTH_PERCENTAGE,
    "min-block-size": _LENGTH_PERCENTAGE,
    "min-height": _LENGTH_PERCENTAGE,
    "min-inline-size": _LENGTH_PERCENTAGE,
    "min-width": _LENGTH_PERCENTAGE,
    "object-fit": _OPAQUE,
    "object-position": _OPAQUE,
    "order": _INTEGER,
    "outline-offset": _LENGTH,
    "overflow": _OPAQUE,
    "overflow-wrap": _OPAQUE,
    "overflow-x": _OPAQUE,
    "overflow-y": _OPAQUE,
    "padding": _LENGTH_PERCENTAGE,
    "padding-block": _LENGTH_PERCENTAGE,
    "padding-block-end": _LENGTH_PERCENTAGE,
    "padding-block-start": _LENGTH_PERCENTAGE,
    "padding-bottom": _LENGTH_PERCENTAGE,
    "padding-inline": _LENGTH_PERCENTAGE,
    "padding-inline-end": _LENGTH_PERCENTAGE,
    "padding-inline-start": _LENGTH_PERCENTAGE,
    "padding-left": _LENGTH_PERCENTAGE,
    "padding-right": _LENGTH_PERCENTAGE,
    "padding-top": _LENGTH_PERCENTAGE,
    "place-content": _OPAQUE,
    "place-items": _OPAQUE,
    "place-self": _OPAQUE,
    "position": _OPAQUE,
    "resize": _OPAQUE,
    "right": _LENGTH_PERCENTAGE,
    "row-gap": _LENGTH_PERCENTAGE,
    "top": _LENGTH_PERCENTAGE,
    "visibility": _OPAQUE,
    "width": _LENGTH_PERCENTAGE,
    "z-index": _INTEGER,
    # Color, background, and borders.
    "accent-color": _PAINT,
    "background": _PAINT,
    "background-attachment": _OPAQUE,
    "background-blend-mode": _OPAQUE,
    "background-clip": _OPAQUE,
    "background-color": _PAINT,
    "background-image": _OPAQUE,
    "background-origin": _OPAQUE,
    "background-position": _OPAQUE,
    "background-repeat": _OPAQUE,
    "background-size": _OPAQUE,
    "border": _PAINT,
    "border-block": _PAINT,
    "border-block-color": _PAINT,
    "border-block-end": _PAINT,
    "border-block-start": _PAINT,
    "border-bottom": _PAINT,
    "border-bottom-color": _PAINT,
    "border-bottom-left-radius": _LENGTH_PERCENTAGE,
    "border-bottom-right-radius": _LENGTH_PERCENTAGE,
    "border-bottom-width": _LENGTH,
    "border-collapse": _OPAQUE,
    "border-color": _PAINT,
    "border-image": _OPAQUE,
    "border-inline": _PAINT,
    "border-inline-color": _PAINT,
    "border-inline-end": _PAINT,
    "border-inline-start": _PAINT,
    "border-left": _PAINT,
    "border-left-color": _PAINT,
    "border-left-width": _LENGTH,
    "border-radius": _LENGTH_PERCENTAGE,
    "border-right": _PAINT,
    "border-right-color": _PAINT,
    "border-right-width": _LENGTH,
    "border-spacing": _OPAQUE,
    "border-style": _OPAQUE,
    "border-top": _PAINT,
    "border-top-color": _PAINT,
    "border-top-left-radius": _LENGTH_PERCENTAGE,
    "border-top-right-radius": _LENGTH_PERCENTAGE,
    "border-top-width": _LENGTH,
    "border-width": _LENGTH,
    "box-shadow": _PAINT,
    "caret-color": _PAINT,
    "color": _COLOR,
    "column-rule": _PAINT,
    "fill": _PAINT,
    "flood-color": _PAINT,
    "lighting-color": _PAINT,
    "outline": _PAINT,
    "outline-color": _PAINT,
    "outline-style": _OPAQUE,
    "outline-width": _LENGTH,
    "stop-color": _PAINT,
    "stroke": _PAINT,
    "stroke-dasharray": _OPAQUE,
    "stroke-dashoffset": _OPAQUE,
    "stroke-linecap": _OPAQUE,
    "stroke-linejoin": _OPAQUE,
    "stroke-miterlimit": _OPAQUE,
    "stroke-opacity": _NUMBER,
    "stroke-width": _OPAQUE,
    "fill-opacity": _NUMBER,
    "fill-rule": _OPAQUE,
    "clip-rule": _OPAQUE,
    "color-interpolation": _OPAQUE,
    "dominant-baseline": _OPAQUE,
    "marker": _OPAQUE,
    "marker-end": _OPAQUE,
    "marker-mid": _OPAQUE,
    "marker-start": _OPAQUE,
    "paint-order": _OPAQUE,
    "shape-rendering": _OPAQUE,
    "text-anchor": _OPAQUE,
    "vector-effect": _OPAQUE,
    "text-decoration": _PAINT,
    "text-decoration-color": _PAINT,
    "text-shadow": _PAINT,
    # Typography.
    "direction": _OPAQUE,
    "font": _OPAQUE,
    "font-display": _OPAQUE,
    "font-family": _OPAQUE,
    "font-feature-settings": _OPAQUE,
    "font-size": _LENGTH_PERCENTAGE,
    "font-style": _OPAQUE,
    "font-variant": _OPAQUE,
    "font-weight": _INTEGER,
    "hyphens": _OPAQUE,
    "letter-spacing": _LENGTH,
    "line-height": _NUMBER_OR_LENGTH,
    "quotes": _OPAQUE,
    "tab-size": _NUMBER_OR_LENGTH,
    "text-align": _OPAQUE,
    "text-indent": _LENGTH_PERCENTAGE,
    "text-overflow": _OPAQUE,
    "text-transform": _OPAQUE,
    "vertical-align": _OPAQUE,
    "white-space": _OPAQUE,
    "word-break": _OPAQUE,
    "word-spacing": _LENGTH,
    "word-wrap": _OPAQUE,
    # Lists, tables, and media.
    "caption-side": _OPAQUE,
    "content": _OPAQUE,
    "counter-increment": _OPAQUE,
    "counter-reset": _OPAQUE,
    "empty-cells": _OPAQUE,
    "list-style": _OPAQUE,
    "list-style-image": _OPAQUE,
    "list-style-position": _OPAQUE,
    "list-style-type": _OPAQUE,
    "src": _OPAQUE,
    "table-layout": _OPAQUE,
    "unicode-range": _OPAQUE,
    # Effects, transitions, and animation.
    "animation": _OPAQUE,
    "animation-delay": _TIME,
    "animation-direction": _OPAQUE,
    "animation-duration": _TIME,
    "animation-fill-mode": _OPAQUE,
    "animation-iteration-count": _NUMBER,
    "animation-name": _OPAQUE,
    "animation-play-state": _OPAQUE,
    "animation-timing-function": _OPAQUE,
    "backdrop-filter": _OPAQUE,
    "backface-visibility": _OPAQUE,
    "clip-path": _OPAQUE,
    "filter": _OPAQUE,
    "isolation": _OPAQUE,
    "mix-blend-mode": _OPAQUE,
    "opacity": _NUMBER,
    "perspective": _LENGTH,
    "perspective-origin": _OPAQUE,
    "rotate": _ANGLE,
    "transform": _OPAQUE,
    "transform-origin": _OPAQUE,
    "transform-style": _OPAQUE,
    "transition": _OPAQUE,
    "transition-delay": _TIME,
    "transition-duration": _TIME,
    "transition-property": _OPAQUE,
    "transition-timing-function": _OPAQUE,
    "animation-timeline": _OPAQUE,
    "anchor-name": _OPAQUE,
    "field-sizing": _OPAQUE,
    "interpolate-size": _OPAQUE,
    "interactivity": _OPAQUE,
    "mask": _OPAQUE,
    "mask-clip": _OPAQUE,
    "mask-composite": _OPAQUE,
    "mask-image": _OPAQUE,
    "mask-mode": _OPAQUE,
    "mask-origin": _OPAQUE,
    "mask-position": _OPAQUE,
    "mask-repeat": _OPAQUE,
    "mask-size": _OPAQUE,
    "mask-type": _OPAQUE,
    "offset-anchor": _OPAQUE,
    "offset-distance": _LENGTH_PERCENTAGE,
    "offset-path": _OPAQUE,
    "offset-rotate": _OPAQUE,
    "position-anchor": _OPAQUE,
    "position-area": _OPAQUE,
    "position-try": _OPAQUE,
    "position-visibility": _OPAQUE,
    "reading-flow": _OPAQUE,
    "reading-order": _OPAQUE,
    "scroll-timeline": _OPAQUE,
    "scroll-timeline-name": _OPAQUE,
    "text-box": _OPAQUE,
    "text-box-edge": _OPAQUE,
    "text-box-trim": _OPAQUE,
    "text-decoration-skip-ink": _OPAQUE,
    "text-decoration-thickness": _LENGTH_PERCENTAGE,
    "text-emphasis": _OPAQUE,
    "text-emphasis-color": _PAINT,
    "text-emphasis-position": _OPAQUE,
    "text-emphasis-style": _OPAQUE,
    "text-underline-offset": _LENGTH_PERCENTAGE,
    "text-underline-position": _OPAQUE,
    "view-timeline": _OPAQUE,
    "view-timeline-axis": _OPAQUE,
    "view-timeline-name": _OPAQUE,
    "view-transition-class": _OPAQUE,
    "view-transition-name": _OPAQUE,
    # Interaction and scrolling.
    "appearance": _OPAQUE,
    "cursor": _OPAQUE,
    "overscroll-behavior": _OPAQUE,
    "pointer-events": _OPAQUE,
    "scroll-behavior": _OPAQUE,
    "scroll-margin": _LENGTH_PERCENTAGE,
    "scroll-margin-bottom": _LENGTH_PERCENTAGE,
    "scroll-margin-left": _LENGTH_PERCENTAGE,
    "scroll-margin-right": _LENGTH_PERCENTAGE,
    "scroll-margin-top": _LENGTH_PERCENTAGE,
    "scroll-padding": _LENGTH_PERCENTAGE,
    "scroll-padding-bottom": _LENGTH_PERCENTAGE,
    "scroll-padding-left": _LENGTH_PERCENTAGE,
    "scroll-padding-right": _LENGTH_PERCENTAGE,
    "scroll-padding-top": _LENGTH_PERCENTAGE,
    "scroll-snap-align": _OPAQUE,
    "scroll-snap-type": _OPAQUE,
    "scrollbar-color": _PAINT,
    "scrollbar-width": _OPAQUE,
    "font-synthesis": _OPAQUE,
    "print-color-adjust": _OPAQUE,
    "text-size-adjust": _OPAQUE,
    "text-wrap": _OPAQUE,
    "touch-action": _OPAQUE,
    "user-select": _OPAQUE,
    "will-change": _OPAQUE,
}

#: CSS-wide keywords accepted for every property.
_GLOBAL_KEYWORDS = frozenset(
    {"inherit", "initial", "unset", "revert", "revert-layer"}
)

#: Functions whose arguments are never analyzed (unresolvable at parse time).
_OPAQUE_FUNCTIONS_RE = re.compile(
    r"\b(?:var|env|calc|clamp|min|max|attr|counter|counters|url)\s*\(",
    re.IGNORECASE,
)

_HEX_COLOR_RE = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_ANY_HASH_RE = re.compile(r"#[0-9A-Za-z_-]+")
_COMPONENT_RE = re.compile(r"(?<![\w#.-])(-?[A-Za-z_][\w-]*)\s*(\()?")
_NUMBER_WITH_UNIT_RE = re.compile(
    r"(?<![\w.#-])([+-]?(?:\d+(?:\.\d+)?|\.\d+))([A-Za-z%]+)?"
)
_COLOR_FUNCTION_RE = re.compile(
    r"(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch|color|color-mix|"
    r"light-dark|device-cmyk|gray)\s*\(",
    re.IGNORECASE,
)
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

#: CSS named colors (CSS Color Module Level 4) plus CSS-wide color keywords.
_NAMED_COLORS = frozenset(
    """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black
    blanchedalmond blue blueviolet brown burlywood cadetblue chartreuse
    chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan
    darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta
    darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
    darkslateblue darkslategray darkslategrey darkturquoise darkviolet
    deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite
    forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green
    greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender
    lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
    lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
    lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue
    lightyellow lime limegreen linen magenta maroon mediumaquamarine
    mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue
    mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream
    mistyrose moccasin navajowhite navy oldlace olive olivedrab orange
    orangered orchid palegoldenrod palegreen paleturquoise palevioletred
    papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red
    rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell
    sienna silver skyblue slateblue slategray slategrey snow springgreen
    steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke
    yellow yellowgreen
    """.split()
)

#: Non-color keywords accepted where a color may appear.
_PAINT_KEYWORDS = frozenset(
    {
        "auto",
        "border-box",
        "bottom",
        "center",
        "clone",
        "contain",
        "content-box",
        "cover",
        "currentcolor",
        "dashed",
        "dotted",
        "double",
        "fixed",
        "from-image",
        "groove",
        "hidden",
        "inset",
        "left",
        "line-through",
        "local",
        "medium",
        "no-repeat",
        "none",
        "outset",
        "overline",
        "padding-box",
        "repeat",
        "repeat-x",
        "repeat-y",
        "ridge",
        "right",
        "round",
        "scroll",
        "slice",
        "solid",
        "space",
        "text",
        "thick",
        "thin",
        "top",
        "transparent",
        "underline",
        "wavy",
    }
) | frozenset(
    {
        "canvas",
        "canvastext",
        "linktext",
        "visitedtext",
        "activetext",
        "buttonface",
        "buttontext",
        "field",
        "fieldtext",
        "highlight",
        "highlighttext",
        "selecteditem",
        "selecteditemtext",
        "mark",
        "marktext",
        "graytext",
        "accentcolor",
        "accentcolortext",
        "currentColor",
    }
)

_LENGTH_UNITS = frozenset(
    {
        "px",
        "em",
        "rem",
        "ex",
        "ch",
        "cap",
        "ic",
        "lh",
        "rlh",
        "vw",
        "vh",
        "vmin",
        "vmax",
        "dvw",
        "dvh",
        "dvmin",
        "dvmax",
        "svw",
        "svh",
        "lvw",
        "lvh",
        "cm",
        "mm",
        "q",
        "in",
        "pt",
        "pc",
    }
)
_TIME_UNITS = frozenset({"s", "ms"})
_ANGLE_UNITS = frozenset({"deg", "grad", "rad", "turn"})
_TRACK_UNITS = frozenset({"fr"})

#: Category -> units allowed on a non-zero number of that category.
_UNIT_RULES: dict[str, frozenset[str]] = {
    _LENGTH: _LENGTH_UNITS,
    _LENGTH_PERCENTAGE: _LENGTH_UNITS | {"%"},
    _TIME: _TIME_UNITS,
    _ANGLE: _ANGLE_UNITS,
    _TRACK: _LENGTH_UNITS | {"%"} | _TRACK_UNITS,
    _NUMBER: frozenset({"%"}),
    _NUMBER_OR_LENGTH: _LENGTH_UNITS | {"%"},
    _INTEGER: frozenset(),
}

#: Categories whose numeric values may omit the unit (zero always may).
_UNITLESS_CATEGORIES = frozenset({_NUMBER, _NUMBER_OR_LENGTH, _INTEGER})

#: Alignment properties whose keyword values are validated against a curated
#: table. ``align-items: middle`` is a common mistake (``middle`` belongs to
#: ``vertical-align``).
_ALIGNMENT_PROPERTIES = frozenset(
    {
        "align-content",
        "align-items",
        "align-self",
        "justify-content",
        "justify-items",
        "justify-self",
        "place-content",
        "place-items",
        "place-self",
        "vertical-align",
    }
)

_ALIGNMENT_KEYWORDS = frozenset(
    {
        "normal",
        "stretch",
        "center",
        "start",
        "end",
        "self-start",
        "self-end",
        "flex-start",
        "flex-end",
        "left",
        "right",
        "baseline",
        "first-baseline",
        "last-baseline",
        "first",
        "last",
        "space-between",
        "space-around",
        "space-evenly",
        "safe",
        "unsafe",
        "legacy",
        "anchor-center",
        "auto",
    }
)

_VERTICAL_ALIGN_KEYWORDS = frozenset(
    {
        "baseline",
        "sub",
        "super",
        "text-top",
        "text-bottom",
        "middle",
        "top",
        "bottom",
    }
)

#: Tokens of the ``animation`` shorthand that are not animation names.
_ANIMATION_KEYWORDS = frozenset(
    {
        "none",
        "normal",
        "reverse",
        "alternate",
        "alternate-reverse",
        "infinite",
        "forwards",
        "backwards",
        "both",
        "running",
        "paused",
        "ease",
        "linear",
        "ease-in",
        "ease-out",
        "ease-in-out",
        "step-start",
        "step-end",
        "inherit",
        "initial",
        "unset",
        "revert",
        "revert-layer",
    }
)

#: Media features accepted in ``(feature: value)`` syntax.
_KNOWN_MEDIA_FEATURES = frozenset(
    {
        "width",
        "min-width",
        "max-width",
        "height",
        "min-height",
        "max-height",
        "device-width",
        "min-device-width",
        "max-device-width",
        "device-height",
        "min-device-height",
        "max-device-height",
        "aspect-ratio",
        "min-aspect-ratio",
        "max-aspect-ratio",
        "device-aspect-ratio",
        "min-device-aspect-ratio",
        "max-device-aspect-ratio",
        "orientation",
        "resolution",
        "min-resolution",
        "max-resolution",
        "scan",
        "grid",
        "update",
        "overflow-block",
        "overflow-inline",
        "color",
        "min-color",
        "max-color",
        "color-index",
        "min-color-index",
        "max-color-index",
        "monochrome",
        "min-monochrome",
        "max-monochrome",
        "color-gamut",
        "pointer",
        "any-pointer",
        "hover",
        "any-hover",
        "prefers-color-scheme",
        "prefers-reduced-motion",
        "prefers-reduced-transparency",
        "prefers-contrast",
        "forced-colors",
        "display-mode",
        "dynamic-range",
        "video-dynamic-range",
        "scripting",
        "inverted-colors",
        "environment-blending",
        "nav-controls",
        "device-posture",
        "horizontal-viewport-segments",
        "vertical-viewport-segments",
        "device-pixel-ratio",
        "min-device-pixel-ratio",
        "max-device-pixel-ratio",
        "prefers-reduced-data",
    }
)

#: Media features that require a unit on a non-zero numeric value.
_MEDIA_LENGTH_FEATURES = frozenset(
    {
        "width",
        "min-width",
        "max-width",
        "height",
        "min-height",
        "max-height",
        "device-width",
        "min-device-width",
        "max-device-width",
        "device-height",
        "min-device-height",
        "max-device-height",
    }
)

_CUSTOM_PROPERTY_DEFINITION_RE = re.compile(
    r"(?:^|[;{])\s*(--[A-Za-z_][\w-]*)\s*:",
    re.MULTILINE,
)
_CUSTOM_PROPERTY_USAGE_RE = re.compile(r"\bvar\(\s*(--[A-Za-z_][\w-]*)")
_KEYFRAMES_DEFINITION_RE = re.compile(r"@keyframes\s+([-\w]+)", re.IGNORECASE)
_ANIMATION_DECLARATION_RE = re.compile(
    r"(?:^|[;{])\s*(animation(?:-name)?)\s*:\s*([^;}]+)",
    re.IGNORECASE | re.MULTILINE,
)
_KEYFRAME_SELECTOR_RE = re.compile(
    r"(?:^|[;{},])\s*(from|to|\d+(?:\.\d+)?%)",
    re.IGNORECASE | re.MULTILINE,
)
_MEDIA_RULE_RE = re.compile(r"@media\b([^{;]*)\{", re.IGNORECASE)
_MEDIA_FEATURE_RE = re.compile(r"\(([^()]*)\)")
_NUMBER_ONLY_RE = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)")
_IDENTIFIER_RE = re.compile(r"-?[A-Za-z_][\w-]*")



class CssValidator:
    """Perform structural checks on a CSS stylesheet."""

    language = "css"
    coverage = COVERAGE

    def validate(
        self,
        source: str,
        context: ValidationContext | None = None,
    ) -> ValidationResult:
        """Return deterministic findings for ``source``."""
        context = context or ValidationContext()
        text = source[1:] if source.startswith("\ufeff") else source
        masked = _mask_css(text)
        issues, first_brace = _scan_structure(masked, text, context)
        issues.extend(_check_custom_properties(masked, text, context))
        issues.extend(_check_keyframes(masked, text, context))
        issues.extend(_check_media_queries(masked, text, context))
        issues.extend(_check_references(text, context))
        issues.extend(_check_import_order(text, first_brace, context))

        issue_tuple = tuple(issues)
        if issue_tuple:
            summary = f"CSS structural checks reported {len(issue_tuple)} issue(s)."
        else:
            summary = "CSS structural checks found no issues."
        return ValidationResult(
            language=self.language,
            detection=_detection(),
            issues=issue_tuple,
            score=compute_score(issue_tuple),
            summary=summary,
            metadata={
                "validator": {
                    "name": "css_scanner",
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
        """Return findings that are safe for one independent top-level rule."""
        result = self.validate(source, context)
        return [
            issue for issue in result.issues if issue.cause not in _CSS_GLOBAL_CAUSES
        ]

    def validate_global(
        self,
        source: str,
        context: ValidationContext | None = None,
    ) -> ValidationResult:
        """Return whole-stylesheet and structural findings."""
        result = self.validate(source, context)
        issues = tuple(
            issue for issue in result.issues if issue.cause in _CSS_GLOBAL_CAUSES
        )
        return replace(
            result,
            issues=issues,
            score=compute_score(issues),
            summary=(
                f"CSS structural checks reported {len(issues)} issue(s)."
                if issues
                else "CSS structural checks found no issues."
            ),
        )


def _detection() -> Detection:
    return Detection(
        language="css",
        source="extension",
        confidence=0.99,
        reason="css_validator",
        candidates=(("css", 0.99),),
    )


@dataclass
class _Block:
    open_position: int
    segment_start: int
    is_root: bool = False
    declarations: dict[str, tuple[int, int]] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)


def _scan_structure(
    masked: str,
    original: str,
    context: ValidationContext,
) -> tuple[list[LanguageIssue], int | None]:
    issues: list[LanguageIssue] = []
    stack: list[_Block] = [_Block(open_position=0, segment_start=0, is_root=True)]
    parentheses: list[int] = []
    first_brace: int | None = None

    for index, char in enumerate(masked):
        if char == "(":
            parentheses.append(index)
            continue
        if char == ")":
            if not parentheses:
                line, column = _line_column(original, index)
                issues.append(
                    _issue(
                        "high",
                        "Closing parenthesis has no matching opening parenthesis.",
                        "unbalanced_parentheses",
                        context,
                        line,
                        column,
                    )
                )
            else:
                parentheses.pop()
            continue

        if char == "{":
            block = stack[-1]
            prelude = masked[block.segment_start:index].strip()
            if not prelude:
                line, column = _line_column(original, index)
                issues.append(
                    _issue(
                        "high",
                        "Rule has an empty selector before '{'.",
                        "empty_selector",
                        context,
                        line,
                        column,
                    )
                )
            if first_brace is None:
                first_brace = index
            stack.append(_Block(open_position=index, segment_start=index + 1))
            continue

        if char == ";":
            if not parentheses:
                block = stack[-1]
                _finalize_declaration(block, index, masked, original, context, issues)
                block.segment_start = index + 1
            continue

        if char == "}":
            if len(stack) == 1:
                line, column = _line_column(original, index)
                issues.append(
                    _issue(
                        "critical",
                        "Closing '}' has no matching opening '{'.",
                        "unbalanced_braces",
                        context,
                        line,
                        column,
                    )
                )
                continue
            block = stack.pop()
            _finalize_declaration(block, index, masked, original, context, issues)
            issues.extend(_check_block_layout(block, original, context))
            stack[-1].segment_start = index + 1
            continue

    for position in parentheses:
        line, column = _line_column(original, position)
        issues.append(
            _issue(
                "high",
                "Opening parenthesis is not closed.",
                "unbalanced_parentheses",
                context,
                line,
                column,
            )
        )

    for block in stack[1:]:
        line, column = _line_column(original, block.open_position)
        issues.extend(_check_block_layout(block, original, context))
        issues.append(
            _issue(
                "critical",
                "Opening '{' is not closed.",
                "unbalanced_braces",
                context,
                line,
                column,
            )
        )

    for match in _IMPORTANT_RE.finditer(masked):
        line, column = _line_column(original, match.start())
        issues.append(
            _issue(
                "low",
                "Declaration uses !important.",
                "important_usage",
                context,
                line,
                column,
            )
        )

    issues.sort(key=lambda item: (item.line or 0, item.column or 0))
    return issues, first_brace


def _finalize_declaration(
    block: _Block,
    end: int,
    masked: str,
    original: str,
    context: ValidationContext,
    issues: list[LanguageIssue],
) -> None:
    segment = masked[block.segment_start:end]
    stripped = segment.strip()
    if not stripped or stripped.startswith("@") or "{" in stripped:
        return
    colon = stripped.find(":")
    if colon <= 0:
        return
    property_name = stripped[:colon].strip()
    if _PROPERTY_RE.fullmatch(property_name) is None:
        return

    leading = len(segment) - len(segment.lstrip())
    line, column = _line_column(original, block.segment_start + leading)
    key = property_name.lower()
    if key in block.declarations:
        issues.append(
            _issue(
                "medium",
                f"Property '{property_name}' is declared more than once in the same block.",
                "duplicate_property",
                context,
                line,
                column,
            )
        )
    else:
        block.declarations[key] = (line, column)

    raw_segment = original[block.segment_start:end]
    raw_value = raw_segment[leading + colon + 1 :]
    block.values[key] = _clean_value(raw_value)
    issues.extend(
        _check_declaration_value(
            property_name,
            raw_value,
            context,
            line,
            column,
        )
    )


def _check_declaration_value(
    property_name: str,
    raw_value: str,
    context: ValidationContext,
    line: int,
    column: int,
) -> list[LanguageIssue]:
    """Validate ``property_name`` and its value against the curated table."""
    lowered = property_name.lower()
    if lowered.startswith("--"):
        # Custom properties accept arbitrary tokens by design.
        return []

    category = _PROPERTIES.get(lowered)
    if category is None:
        if lowered.startswith("-"):
            # Vendor-prefixed properties are outside the specification table.
            return []
        return [
            _issue(
                "low",
                f"Unknown CSS property '{property_name}'.",
                "unknown_property",
                context,
                line,
                column,
            )
        ]

    value = _clean_value(raw_value)
    if not value or _is_opaque_value(value):
        return []

    issues: list[LanguageIssue] = []
    if lowered in _ALIGNMENT_PROPERTIES:
        issues.extend(
            _check_alignment_value(lowered, value, context, line, column)
        )
    if category in {_COLOR, _PAINT}:
        issues.extend(_check_value_colors(value, category, context, line, column))
    unit_rule = _UNIT_RULES.get(category)
    if unit_rule is not None:
        issues.extend(
            _check_value_units(
                value,
                category,
                unit_rule,
                context,
                line,
                column,
            )
        )
    return issues


def _clean_value(raw_value: str) -> str:
    """Return the declaration value without comments and ``!important``."""
    value = _COMMENT_RE.sub(" ", raw_value)
    value = _IMPORTANT_RE.sub(" ", value)
    return value.strip()


def _check_alignment_value(
    property_name: str,
    value: str,
    context: ValidationContext,
    line: int,
    column: int,
) -> list[LanguageIssue]:
    """Reject keywords that are not valid for an alignment property."""
    allowed = (
        _VERTICAL_ALIGN_KEYWORDS
        if property_name == "vertical-align"
        else _ALIGNMENT_KEYWORDS
    )
    for token in value.replace(",", " ").split():
        if _IDENTIFIER_RE.fullmatch(token) is None:
            # Lengths, percentages and functions are outside this keyword table.
            continue
        lowered = token.lower()
        if lowered.startswith("-") and not lowered.startswith("--"):
            # Vendor-prefixed keyword (for example -webkit-baseline-middle).
            continue
        if lowered in _GLOBAL_KEYWORDS or lowered in allowed:
            continue
        return [
            _issue(
                "medium",
                f"Value '{token}' is not valid for the '{property_name}' property.",
                "invalid_value",
                context,
                line,
                column,
            )
        ]
    return []


def _check_block_layout(
    block: _Block,
    original: str,
    context: ValidationContext,
) -> list[LanguageIssue]:
    """Report objectively conflicting layout declarations in one block."""
    display = block.values.get("display", "").lower()
    float_value = block.values.get("float", "").strip().lower()
    if not display or not float_value or float_value == "none":
        return []
    display_tokens = set(display.replace(",", " ").split())
    if not display_tokens & {"flex", "inline-flex"}:
        return []
    line, column = block.declarations.get("float", (None, None))
    return [
        _issue(
            "medium",
            (
                f"'float: {float_value}' has no effect on a flex container "
                f"(display: {display})."
            ),
            "conflicting_layout",
            context,
            line,
            column,
        )
    ]


def _check_custom_properties(
    masked: str,
    original: str,
    context: ValidationContext,
) -> list[LanguageIssue]:
    """Report ``var(--x)`` usages whose custom property is never defined."""
    defined = {
        match.group(1)
        for match in _CUSTOM_PROPERTY_DEFINITION_RE.finditer(masked)
    }
    issues: list[LanguageIssue] = []
    for match in _CUSTOM_PROPERTY_USAGE_RE.finditer(masked):
        name = match.group(1)
        if name in defined:
            continue
        line, column = _line_column(original, match.start())
        issues.append(
            _issue(
                "high",
                (
                    f"Custom property '{name}' is used but never defined in "
                    "this document."
                ),
                "undefined_variable",
                context,
                line,
                column,
            )
        )
    return issues


def _check_keyframes(
    masked: str,
    original: str,
    context: ValidationContext,
) -> list[LanguageIssue]:
    """Resolve ``animation`` names and detect incomplete keyframe blocks."""
    issues: list[LanguageIssue] = []
    defined = {
        match.group(1)
        for match in _KEYFRAMES_DEFINITION_RE.finditer(masked)
    }

    for match in _ANIMATION_DECLARATION_RE.finditer(masked):
        property_name = match.group(1).lower()
        value = match.group(2).strip()
        line, column = _line_column(original, match.start(1))
        for name in _animation_names(property_name, value):
            if name in defined or name.lower() in _ANIMATION_KEYWORDS:
                continue
            issues.append(
                _issue(
                    "medium",
                    f"Animation '{name}' has no matching @keyframes rule.",
                    "undefined_keyframes",
                    context,
                    line,
                    column,
                )
            )

    for match in _KEYFRAMES_DEFINITION_RE.finditer(masked):
        name = match.group(1)
        open_brace = masked.find("{", match.end())
        if open_brace < 0:
            continue
        close_brace = _matching_brace(masked, open_brace)
        if close_brace is None:
            continue
        selectors = {
            selector.lower()
            for selector in _KEYFRAME_SELECTOR_RE.findall(
                masked[open_brace + 1 : close_brace]
            )
        }
        has_start = "from" in selectors or "0%" in selectors
        has_end = "to" in selectors or "100%" in selectors
        if has_start == has_end:
            continue
        line, column = _line_column(original, match.start())
        issues.append(
            _issue(
                "medium",
                (
                    f"@keyframes '{name}' defines only one of its start/end "
                    "frames."
                ),
                "incomplete_keyframes",
                context,
                line,
                column,
            )
        )
    return issues


def _check_media_queries(
    masked: str,
    original: str,
    context: ValidationContext,
) -> list[LanguageIssue]:
    """Validate the objective parts of ``(feature: value)`` media queries."""
    issues: list[LanguageIssue] = []
    for match in _MEDIA_RULE_RE.finditer(masked):
        line, column = _line_column(original, match.start())
        for feature_match in _MEDIA_FEATURE_RE.finditer(match.group(1)):
            content = feature_match.group(1).strip()
            if ":" not in content:
                # Range/boolean syntax is intentionally left opaque.
                continue
            name, _, value = content.partition(":")
            name = name.strip().lower()
            value = value.strip()
            if _IDENTIFIER_RE.fullmatch(name) is None:
                continue
            if _is_vendor_media_feature(name):
                continue
            if name not in _KNOWN_MEDIA_FEATURES:
                issues.append(
                    _issue(
                        "medium",
                        f"Unknown media feature '{name}'.",
                        "invalid_media_query",
                        context,
                        line,
                        column,
                    )
                )
                continue
            if (
                name in _MEDIA_LENGTH_FEATURES
                and _NUMBER_ONLY_RE.fullmatch(value) is not None
                and float(value) != 0
            ):
                issues.append(
                    _issue(
                        "medium",
                        (
                            f"Value '{value}' for media feature '{name}' is "
                            "missing a unit."
                        ),
                        "invalid_unit",
                        context,
                        line,
                        column,
                    )
                )
    return issues


def _is_vendor_media_feature(name: str) -> bool:
    if "device-pixel-ratio" in name:
        return True
    return name.startswith(("-webkit-", "-moz-", "-ms-", "-o-"))


def _animation_names(property_name: str, value: str) -> list[str]:
    """Return the animation names referenced by one declaration value."""
    names: list[str] = []
    for part in _split_top_level(value):
        if property_name == "animation-name":
            token = part.strip()
            if _IDENTIFIER_RE.fullmatch(token) is not None:
                names.append(token)
            continue
        for token in part.split():
            if _IDENTIFIER_RE.fullmatch(token) is None:
                continue
            if token.lower() in _ANIMATION_KEYWORDS:
                continue
            names.append(token)
            break
    return names


def _split_top_level(value: str) -> list[str]:
    """Split a CSS value on commas that are not inside functions."""
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(value):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def _matching_brace(masked: str, open_index: int) -> int | None:
    depth = 0
    for index in range(open_index, len(masked)):
        char = masked[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _is_opaque_value(value: str) -> bool:
    """Return ``True`` when the value cannot be analyzed deterministically."""
    if value.lower() in _GLOBAL_KEYWORDS:
        return True
    return _OPAQUE_FUNCTIONS_RE.search(value) is not None


def _paren_depths(value: str) -> list[int]:
    """Return the parenthesis depth at each character position of ``value``."""
    depths = [0] * (len(value) + 1)
    depth = 0
    for index, char in enumerate(value):
        depths[index] = depth
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
    depths[len(value)] = depth
    return depths


def _check_value_colors(
    value: str,
    category: str,
    context: ValidationContext,
    line: int,
    column: int,
) -> list[LanguageIssue]:
    issues: list[LanguageIssue] = []
    for match in _ANY_HASH_RE.finditer(value):
        if _HEX_COLOR_RE.fullmatch(match.group(0)) is not None:
            continue
        issues.append(
            _issue(
                "medium",
                f"'{match.group(0)}' is not a valid hexadecimal color.",
                "invalid_value",
                context,
                line,
                column,
            )
        )

    if category == _COLOR:
        if _is_single_color(value):
            return issues
        if issues:
            # A malformed hex color was already reported; do not duplicate it.
            return issues
        return [
            _issue(
                "medium",
                f"'{value.strip()}' is not a valid color.",
                "invalid_value",
                context,
                line,
                column,
            )
        ]

    depths = _paren_depths(value)
    for match in _COMPONENT_RE.finditer(value):
        if depths[match.start()] != 0:
            continue
        if match.group(2) is not None:
            # A function such as ``linear-gradient(...)``; arguments are opaque.
            continue
        word = match.group(1)
        lowered = word.lower()
        if lowered in _NAMED_COLORS or lowered in _PAINT_KEYWORDS:
            continue
        if lowered in _GLOBAL_KEYWORDS:
            continue
        issues.append(
            _issue(
                "medium",
                f"'{word}' is not a valid color or keyword for '{category}' values.",
                "invalid_value",
                context,
                line,
                column,
            )
        )
    return issues


def _is_single_color(value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return False
    if (
        _HEX_COLOR_RE.fullmatch(stripped) is not None
        or _COLOR_FUNCTION_RE.match(stripped) is not None
    ):
        return True
    lowered = stripped.lower()
    if lowered in _GLOBAL_KEYWORDS:
        return True
    return lowered in _NAMED_COLORS or lowered in _PAINT_KEYWORDS


def _check_value_units(
    value: str,
    category: str,
    allowed_units: frozenset[str],
    context: ValidationContext,
    line: int,
    column: int,
) -> list[LanguageIssue]:
    issues: list[LanguageIssue] = []
    depths = _paren_depths(value)
    for match in _NUMBER_WITH_UNIT_RE.finditer(value):
        if depths[match.start()] != 0:
            # Numbers inside functions (calc, gradients, shapes) are opaque.
            continue
        number = match.group(1)
        unit = (match.group(2) or "").lower()
        if unit == "":
            try:
                is_zero = float(number) == 0
            except ValueError:
                continue
            if is_zero or category in _UNITLESS_CATEGORIES:
                continue
            issues.append(
                _issue(
                    "medium",
                    f"Value '{number}' for a '{category}' property is missing a unit.",
                    "invalid_unit",
                    context,
                    line,
                    column,
                )
            )
            continue
        if unit in allowed_units:
            continue
        issues.append(
            _issue(
                "medium",
                f"Unit '{unit}' is not valid for a '{category}' property.",
                "invalid_unit",
                context,
                line,
                column,
            )
        )
    return issues


def _check_references(source: str, context: ValidationContext) -> list[LanguageIssue]:
    if not context.known_paths:
        return []

    complete = context.tree_complete and not context.truncated
    issues: list[LanguageIssue] = []
    for reference in iter_css_references(source):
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


def _check_import_order(
    source: str,
    first_brace: int | None,
    context: ValidationContext,
) -> list[LanguageIssue]:
    if first_brace is None:
        return []

    issues: list[LanguageIssue] = []
    line_starts = _line_starts(source)
    for reference in iter_css_references(source):
        if reference.kind != "import":
            continue
        if reference.line - 1 >= len(line_starts):
            continue
        offset = line_starts[reference.line - 1] + reference.column - 1
        if offset <= first_brace:
            continue
        issues.append(
            _issue(
                "medium",
                "@import is declared after style rules.",
                "import_after_rules",
                context,
                reference.line,
                reference.column,
            )
        )
    return issues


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
        language="css",
    )


def _mask_css(source: str) -> str:
    """Mask CSS strings and comments while preserving newlines and offsets."""
    chars = list(source)
    index = 0
    length = len(source)
    quote: str | None = None

    while index < length:
        char = source[index]
        if quote is not None:
            if char == "\\" and index + 1 < length:
                chars[index] = " "
                if source[index + 1] != "\n":
                    chars[index + 1] = " "
                index += 2
                continue
            if char == quote:
                chars[index] = " "
                quote = None
                index += 1
                continue
            if char == "\n":
                quote = None
                index += 1
                continue
            chars[index] = " "
            index += 1
            continue

        if char in "\"'":
            quote = char
            chars[index] = " "
            index += 1
            continue
        if char == "/" and index + 1 < length and source[index + 1] == "*":
            chars[index] = " "
            chars[index + 1] = " "
            index += 2
            while index + 1 < length:
                if source[index] == "*" and source[index + 1] == "/":
                    chars[index] = " "
                    chars[index + 1] = " "
                    index += 2
                    break
                if source[index] != "\n":
                    chars[index] = " "
                index += 1
            else:
                index = length
            continue
        index += 1

    return "".join(chars)


def _line_starts(source: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(source):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _line_column(source: str, position: int) -> tuple[int, int]:
    line = source.count("\n", 0, position) + 1
    last_newline = source.rfind("\n", 0, position)
    return line, position - last_newline

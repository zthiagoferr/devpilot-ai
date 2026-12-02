"""Auditable manifest for the reconstructed manual-validation cases.

The source files of the original manual mission were **not** committed to the
repository. Each case below was rebuilt from the written description of the
manual test and is therefore tagged ``provenance="reconstructed"``. The
manifest is the single place that records:

* the source fixture (``original``) and, when the case had one, the expected
  corrected output (``desired``) or the output returned by the correction
  attempt (``correction.output``);
* the diagnostics the deterministic pipeline is expected to report, with
  ``rule_id``/``cause``/``line``/``kind``/``severity`` — never only a count;
* the criteria that could not be reconstructed as detectable diagnostics, so a
  limitation is visible in code instead of being hidden in prose;
* the status of the case: ``resolved`` (fully reproduced), ``partial`` (only
  part of the expected outcome is observable) or ``limitation`` (the engine
  does not implement the check at all).

``validate_manifest()`` is a guard: it fails when a case lacks ``provenance`` or
an expected outcome, or when a fixture file is missing. Tests call it before
trusting the data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent

STATUSES = frozenset({"resolved", "partial", "limitation"})
PROVENANCE = "reconstructed"
FINAL_STATUSES = frozenset({"complete", "partial", "blocked", "failed"})
CRITERION_STATUSES = frozenset({"detected", "not_detected", "satisfied"})


@dataclass(frozen=True, slots=True)
class ExpectedDiagnostic:
    """One diagnostic the reconstruction must find at an exact location."""

    cause: str
    rule_id: str
    line: int
    kind: str
    severity: str


@dataclass(frozen=True, slots=True)
class Criterion:
    """One criterion from the manual review matrix.

    ``detected`` means the pipeline reports the diagnostic at ``line``.
    ``not_detected`` means the criterion is a real defect of the fixture that
    the validator does not implement (documented limitation). ``satisfied``
    means the original fixture already meets the criterion.
    """

    id: str
    description: str
    status: str
    cause: str | None = None
    line: int | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class TargetSpec:
    """One correction target sent to the engine (may be AI-only)."""

    message: str
    severity: str
    line: int
    cause: str | None = None
    rule_id: str | None = None


@dataclass(frozen=True, slots=True)
class CorrectionExpectation:
    """Expected outcome of the iterative correction flow for one case."""

    final_status: str
    output: str
    targets: tuple[TargetSpec, ...]
    remaining_causes: tuple[str, ...] = ()
    max_iterations: int = 3


@dataclass(frozen=True, slots=True)
class ManualCase:
    id: str
    language: str
    description: str
    provenance: str
    status: str
    original: str
    expected_diagnostics: tuple[ExpectedDiagnostic, ...]
    desired: str | None = None
    correction: CorrectionExpectation | None = None
    criteria: tuple[Criterion, ...] = ()
    notes: tuple[str, ...] = ()
    origin_verification_required: bool = False

    @property
    def directory(self) -> Path:
        return CASE_DIR / f"case_{self.id}"

    @property
    def original_path(self) -> Path:
        return self.directory / self.original

    def read(self, name: str) -> str:
        return (self.directory / name).read_text(encoding="utf-8")


CASES: tuple[ManualCase, ...] = (
    ManualCase(
        id="01",
        language="advpl",
        description=(
            "ADVPL: correção incompleta. A comparação foi alterada, mas a "
            "referência a nTaxa permaneceu sem resolução."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.prw",
        desired="correction_output.prw",
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="undeclared_variable",
                rule_id="ADVPL-UNDECLARED_VARIABLE",
                line=5,
                kind="error",
                severity="medium",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="partial",
            output="correction_output.prw",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message=(
                        "Variable 'nTaxa' is used but has no Local, Private, "
                        "Public, Static, parameter, or For declaration in this file."
                    ),
                    severity="medium",
                    line=5,
                    cause="undeclared_variable",
                    rule_id="ADVPL-UNDECLARED_VARIABLE",
                ),
            ),
            remaining_causes=("undeclared_variable",),
        ),
        criteria=(
            Criterion(
                id="comparison_changed",
                description="A comparação do código corrigido difere da original.",
                status="satisfied",
                note="original usa '=' e a saída da correção usa '=='.",
            ),
            Criterion(
                id="reference_still_unresolved",
                description="nTaxa continua sem declaração no código corrigido.",
                status="detected",
                cause="undeclared_variable",
                line=5,
                note="deve aparecer explicitamente em remaining_targets.",
            ),
        ),
        notes=(
            "O código original não estava no repositório; reconstruído a partir "
            "da descrição do Teste 01.",
            "O esperado é correção parcial explícita, nunca 'complete'.",
        ),
    ),
    ManualCase(
        id="03",
        language="python",
        description=(
            "Python simples: aprovado. O retorno da variável foi corrigido."
        ),
        provenance=PROVENANCE,
        status="resolved",
        original="original.py",
        desired="desired.py",
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="undefined_name",
                rule_id="PY-UNDEFINED_NAME",
                line=5,
                kind="error",
                severity="high",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="complete",
            output="desired.py",
            targets=(
                TargetSpec(
                    message=(
                        "Name 'total_calculado' is read but never bound in this "
                        "scope and is not a known builtin."
                    ),
                    severity="high",
                    line=5,
                    cause="undefined_name",
                    rule_id="PY-UNDEFINED_NAME",
                ),
            ),
        ),
        notes=(
            "Reconstrução mínima: retorno de variável inexistente corrigido "
            "para a variável calculada.",
        ),
    ),
    ManualCase(
        id="04",
        language="python",
        description=(
            "Python complexo: correção incompleta. Referências indefinidas, "
            "concatenação incompatível e problemas de retorno foram mantidos."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.py",
        desired="correction_output.py",
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="incompatible_operand_types",
                rule_id="PY-INCOMPATIBLE_OPERAND_TYPES",
                line=2,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="undefined_name",
                rule_id="PY-UNDEFINED_NAME",
                line=3,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="undefined_name",
                rule_id="PY-UNDEFINED_NAME",
                line=10,
                kind="error",
                severity="high",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="partial",
            output="correction_output.py",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message=(
                        "Cannot add a str literal and a number literal."
                    ),
                    severity="medium",
                    line=2,
                    cause="incompatible_operand_types",
                    rule_id="PY-INCOMPATIBLE_OPERAND_TYPES",
                ),
                TargetSpec(
                    message=(
                        "Name 'total_final' is read but never bound in this "
                        "scope and is not a known builtin."
                    ),
                    severity="high",
                    line=3,
                    cause="undefined_name",
                    rule_id="PY-UNDEFINED_NAME",
                ),
                TargetSpec(
                    message=(
                        "Name 'quantidade' is read but never bound in this "
                        "scope and is not a known builtin."
                    ),
                    severity="high",
                    line=10,
                    cause="undefined_name",
                    rule_id="PY-UNDEFINED_NAME",
                ),
            ),
            remaining_causes=(
                "incompatible_operand_types",
                "undefined_name",
                "undefined_name",
            ),
        ),
        criteria=(
            Criterion(
                id="undefined_references",
                description="Referências a nomes inexistentes são detectadas.",
                status="detected",
                cause="undefined_name",
                line=3,
            ),
            Criterion(
                id="incompatible_concatenation",
                description="Concatenação de str com número é detectada.",
                status="detected",
                cause="incompatible_operand_types",
                line=2,
            ),
            Criterion(
                id="return_problem",
                description=(
                    "Retorno referencia variável não definida (total_final / "
                    "quantidade)."
                ),
                status="detected",
                cause="undefined_name",
                line=10,
            ),
            Criterion(
                id="return_path_problem",
                description=(
                    "Função sem retorno em algum caminho: o validador Python "
                    "estático não modela fluxo de retorno."
                ),
                status="not_detected",
                note="limitação: o motor não detecta caminho sem return.",
            ),
        ),
        notes=(
            "Os três diagnósticos detectáveis foram reconstruídos exatamente.",
            "O 'problema de retorno' observável é o uso de variável indefinida "
            "no return; ausência de return em um caminho não é detectada.",
        ),
    ),
    ManualCase(
        id="05",
        language="advpl",
        description=(
            "ADVPL: declaração, referência e conversão de tipos mantidos. "
            "Depende de confirmação da origem da saída."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.prw",
        desired=None,
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="undeclared_variable",
                rule_id="ADVPL-UNDECLARED_VARIABLE",
                line=4,
                kind="error",
                severity="medium",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="partial",
            output="correction_output.prw",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message=(
                        "Variable 'nFator' is used but has no Local, Private, "
                        "Public, Static, parameter, or For declaration in this file."
                    ),
                    severity="medium",
                    line=4,
                    cause="undeclared_variable",
                    rule_id="ADVPL-UNDECLARED_VARIABLE",
                ),
            ),
            remaining_causes=("undeclared_variable",),
        ),
        criteria=(
            Criterion(
                id="declaration_kept",
                description="Declarações Locais permanecem no código.",
                status="satisfied",
            ),
            Criterion(
                id="reference_kept",
                description="A referência a nFator permanece não resolvida.",
                status="detected",
                cause="undeclared_variable",
                line=4,
            ),
            Criterion(
                id="type_conversion",
                description=(
                    "Conversão Val(cEntrada) mantida; o validador ADVPL não "
                    "infere tipos nem valida conversões."
                ),
                status="not_detected",
                note="limitação: sem verificação de tipos/conversões ADVPL.",
            ),
        ),
        notes=(
            "O material da missão pede confirmar a origem da saída antes de "
            "tratá-la como falha definitiva; o caso fica como parcial.",
            "A conversão de tipos não é avaliada pelo motor determinístico.",
        ),
        origin_verification_required=True,
    ),
    ManualCase(
        id="06",
        language="javascript",
        description=(
            "JavaScript básico: aprovado. Quatro problemas corrigidos com a "
            "lógica preservada."
        ),
        provenance=PROVENANCE,
        status="resolved",
        original="original.js",
        desired="desired.js",
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="assignment_in_condition",
                rule_id="JS-ASSIGNMENT_IN_CONDITION",
                line=3,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="debugger_statement",
                rule_id="JS-DEBUGGER_STATEMENT",
                line=4,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="suspicious_loose_equality",
                rule_id="JS-SUSPICIOUS_LOOSE_EQUALITY",
                line=6,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="eval_usage",
                rule_id="JS-EVAL_USAGE",
                line=9,
                kind="recommendation",
                severity="low",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="complete",
            output="desired.js",
            targets=(
                TargetSpec(
                    message=(
                        "Assignment to 'total' inside a condition; '=' was "
                        "probably intended as a comparison."
                    ),
                    severity="high",
                    line=3,
                    cause="assignment_in_condition",
                    rule_id="JS-ASSIGNMENT_IN_CONDITION",
                ),
                TargetSpec(
                    message="Debugger statement found.",
                    severity="low",
                    line=4,
                    cause="debugger_statement",
                    rule_id="JS-DEBUGGER_STATEMENT",
                ),
                TargetSpec(
                    message=(
                        "Loose equality between a string literal and a number "
                        "literal relies on type coercion."
                    ),
                    severity="low",
                    line=6,
                    cause="suspicious_loose_equality",
                    rule_id="JS-SUSPICIOUS_LOOSE_EQUALITY",
                ),
                TargetSpec(
                    message="Use of eval().",
                    severity="low",
                    line=9,
                    cause="eval_usage",
                    rule_id="JS-EVAL_USAGE",
                ),
            ),
        ),
        criteria=(
            Criterion(
                id="four_problems",
                description="Os quatro problemas são detectados e corrigidos.",
                status="detected",
                cause="assignment_in_condition",
                line=3,
            ),
        ),
        notes=(
            "Teste de preservação: a lógica (soma em total, função finalizar "
            "retornando nome) deve continuar no código corrigido.",
        ),
    ),
    ManualCase(
        id="07",
        language="javascript",
        description=(
            "JavaScript avançado: problemas originais mantidos e chamada "
            "incorreta ejecutar() no código apresentado."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.js",
        desired=None,
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="assignment_in_condition",
                rule_id="JS-ASSIGNMENT_IN_CONDITION",
                line=2,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="undeclared_reference",
                rule_id="JS-UNDECLARED_REFERENCE",
                line=3,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="loop_without_progress",
                rule_id="JS-LOOP_WITHOUT_PROGRESS",
                line=5,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="nan_comparison",
                rule_id="JS-NAN_COMPARISON",
                line=8,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="undeclared_function",
                rule_id="JS-UNDECLARED_FUNCTION",
                line=9,
                kind="error",
                severity="high",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="partial",
            output="correction_output.js",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message=(
                        "Assignment to 'estado' inside a condition; '=' was "
                        "probably intended as a comparison."
                    ),
                    severity="high",
                    line=2,
                    cause="assignment_in_condition",
                    rule_id="JS-ASSIGNMENT_IN_CONDITION",
                ),
                TargetSpec(
                    message=(
                        "Name 'total' is read but never declared in this file "
                        "and is not a known global."
                    ),
                    severity="medium",
                    line=3,
                    cause="undeclared_reference",
                    rule_id="JS-UNDECLARED_REFERENCE",
                ),
                TargetSpec(
                    message=(
                        "'for' loop updates 'i' in the opposite direction of its "
                        "condition ('<'), so it never makes progress."
                    ),
                    severity="medium",
                    line=5,
                    cause="loop_without_progress",
                    rule_id="JS-LOOP_WITHOUT_PROGRESS",
                ),
                TargetSpec(
                    message=(
                        "NaN is never equal to any value, including itself; the "
                        "comparison always evaluates to false."
                    ),
                    severity="medium",
                    line=8,
                    cause="nan_comparison",
                    rule_id="JS-NAN_COMPARISON",
                ),
                TargetSpec(
                    message=(
                        "Function 'ejecutar' is called but is never declared in "
                        "this file and is not a known global."
                    ),
                    severity="high",
                    line=9,
                    cause="undeclared_function",
                    rule_id="JS-UNDECLARED_FUNCTION",
                ),
            ),
            remaining_causes=(
                "assignment_in_condition",
                "undeclared_reference",
                "loop_without_progress",
                "nan_comparison",
                "undeclared_function",
            ),
        ),
        criteria=(
            Criterion(
                id="original_problems",
                description="Os quatro problemas originais são detectados.",
                status="detected",
                cause="nan_comparison",
                line=8,
            ),
            Criterion(
                id="ejecutar_call",
                description=(
                    "A chamada ejecutar() é reportada como função não "
                    "declarada."
                ),
                status="detected",
                cause="undeclared_function",
                line=9,
            ),
        ),
        notes=(
            "O material pede confirmar a origem da saída; o caso fica como "
            "parcial porque a saída da correção mantém os problemas.",
            "ejecutar() é detectado como JS-UNDECLARED_FUNCTION (high): a "
            "chamada resolve para um nome nunca declarado no arquivo.",
        ),
        origin_verification_required=True,
    ),
    ManualCase(
        id="08",
        language="css",
        description=(
            "CSS básico: 3 de 4 problemas corrigidos; permaneceu "
            "'align-items: middle'."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.css",
        desired=None,
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="invalid_value",
                rule_id="CSS-INVALID_VALUE",
                line=3,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="invalid_value",
                rule_id="CSS-INVALID_VALUE",
                line=4,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="unknown_property",
                rule_id="CSS-UNKNOWN_PROPERTY",
                line=5,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="invalid_unit",
                rule_id="CSS-INVALID_UNIT",
                line=6,
                kind="error",
                severity="medium",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="partial",
            output="correction_output.css",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message=(
                        "Value 'middle' is not valid for the 'align-items' "
                        "property."
                    ),
                    severity="medium",
                    line=3,
                    cause="invalid_value",
                    rule_id="CSS-INVALID_VALUE",
                ),
                TargetSpec(
                    message="'#11223' is not a valid hexadecimal color.",
                    severity="medium",
                    line=4,
                    cause="invalid_value",
                    rule_id="CSS-INVALID_VALUE",
                ),
                TargetSpec(
                    message="Unknown CSS property 'widht'.",
                    severity="low",
                    line=5,
                    cause="unknown_property",
                    rule_id="CSS-UNKNOWN_PROPERTY",
                ),
                TargetSpec(
                    message=(
                        "Value '10' for a 'length-percentage' property is "
                        "missing a unit."
                    ),
                    severity="medium",
                    line=6,
                    cause="invalid_unit",
                    rule_id="CSS-INVALID_UNIT",
                ),
            ),
            remaining_causes=("invalid_value",),
        ),
        criteria=(
            Criterion(
                id="three_detected",
                description="Cor inválida, propriedade desconhecida e unidade ausente.",
                status="detected",
                cause="invalid_value",
                line=4,
            ),
            Criterion(
                id="align_items_middle",
                description="align-items: middle é um valor inválido.",
                status="detected",
                cause="invalid_value",
                line=3,
            ),
        ),
        notes=(
            "O código corrigido mantém align-items: middle de propósito.",
            "O valor é validado pela tabela de alinhamento (middle só existe "
            "para vertical-align), então o alvo permanece not_corrected e o "
            "estado final é partial.",
        ),
    ),
    ManualCase(
        id="09",
        language="css",
        description=(
            "CSS avançado: 10 de 12 critérios detectados. Restam variável não "
            "usada e conflito grid+flex (não objetivo)."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.css",
        desired=None,
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="invalid_value",
                rule_id="CSS-INVALID_VALUE",
                line=8,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="unknown_property",
                rule_id="CSS-UNKNOWN_PROPERTY",
                line=9,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="invalid_unit",
                rule_id="CSS-INVALID_UNIT",
                line=10,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="invalid_value",
                rule_id="CSS-INVALID_VALUE",
                line=11,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="duplicate_property",
                rule_id="CSS-DUPLICATE_PROPERTY",
                line=13,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="important_usage",
                rule_id="CSS-IMPORTANT_USAGE",
                line=24,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="undefined_variable",
                rule_id="CSS-UNDEFINED_VARIABLE",
                line=7,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="undefined_keyframes",
                rule_id="CSS-UNDEFINED_KEYFRAMES",
                line=14,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="incomplete_keyframes",
                rule_id="CSS-INCOMPLETE_KEYFRAMES",
                line=17,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="invalid_media_query",
                rule_id="CSS-INVALID_MEDIA_QUERY",
                line=27,
                kind="error",
                severity="medium",
            ),
        ),
        criteria=(
            Criterion(
                id="undefined_variable",
                description="var(--cor-inexistente) usa variável não definida.",
                status="detected",
                cause="undefined_variable",
                line=7,
            ),
            Criterion(
                id="unused_variable",
                description="--nao-usada é declarada e nunca usada.",
                status="not_detected",
                line=3,
                note=(
                    "limitação: a definição document-wide permite resolver "
                    "var(), mas uso não é analisado para reportar variáveis "
                    "declaradas e nunca usadas."
                ),
            ),
            Criterion(
                id="unknown_property",
                description="Propriedade 'widht' não existe.",
                status="detected",
                cause="unknown_property",
                line=9,
            ),
            Criterion(
                id="invalid_color",
                description="'not-a-color' não é uma cor válida.",
                status="detected",
                cause="invalid_value",
                line=8,
            ),
            Criterion(
                id="missing_unit",
                description="padding: 10 não tem unidade.",
                status="detected",
                cause="invalid_unit",
                line=10,
            ),
            Criterion(
                id="malformed_hex",
                description="#12345 não é hexadecimal válido.",
                status="detected",
                cause="invalid_value",
                line=11,
            ),
            Criterion(
                id="duplicate_property",
                description="margin aparece duas vezes na mesma regra.",
                status="detected",
                cause="duplicate_property",
                line=13,
            ),
            Criterion(
                id="important_usage",
                description="!important inadequado.",
                status="detected",
                cause="important_usage",
                line=24,
            ),
            Criterion(
                id="missing_keyframes",
                description="animation: slide referencia @keyframes inexistente.",
                status="detected",
                cause="undefined_keyframes",
                line=14,
            ),
            Criterion(
                id="incomplete_keyframes",
                description="@keyframes fade não declara o frame 'to'.",
                status="detected",
                cause="incomplete_keyframes",
                line=17,
            ),
            Criterion(
                id="invalid_media_feature",
                description="Media query usa feature inválida 'max-widht'.",
                status="detected",
                cause="invalid_media_query",
                line=27,
            ),
            Criterion(
                id="layout_conflict",
                description="display: grid combinado com flex na mesma regra.",
                status="not_detected",
                line=22,
                note=(
                    "limitação: 'flex' em um grid container não é um conflito "
                    "objetivo; a regra CSS-CONFLICTING_LAYOUT cobre apenas "
                    "float com display:flex, que é ignorado pelo navegador."
                ),
            ),
        ),
        notes=(
            "Matriz de 12 critérios com o que o motor realmente detecta.",
            "Dez critérios detectáveis; permanecem duas limitações honestas: "
            "variável declarada e não usada, e grid+flex (não é conflito "
            "objetivo).",
        ),
    ),
    ManualCase(
        id="10",
        language="html",
        description=(
            "HTML básico: os três defeitos descritos (name ausente, senha não "
            "obrigatória e idade negativa) são detectados; recomendações "
            "estruturais permanecem."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.html",
        desired="desired.html",
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="missing_main",
                rule_id="HTML-MISSING_MAIN",
                line=7,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="missing_h1",
                rule_id="HTML-MISSING_H1",
                line=7,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="missing_fieldset",
                rule_id="HTML-MISSING_FIELDSET",
                line=8,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="input_missing_name",
                rule_id="HTML-INPUT_MISSING_NAME",
                line=10,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="input_missing_name",
                rule_id="HTML-INPUT_MISSING_NAME",
                line=12,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="password_not_required",
                rule_id="HTML-PASSWORD_NOT_REQUIRED",
                line=12,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="password_missing_autocomplete",
                rule_id="HTML-PASSWORD_MISSING_AUTOCOMPLETE",
                line=12,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="input_missing_name",
                rule_id="HTML-INPUT_MISSING_NAME",
                line=14,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="age_allows_negative",
                rule_id="HTML-AGE_ALLOWS_NEGATIVE",
                line=14,
                kind="error",
                severity="medium",
            ),
        ),
        correction=CorrectionExpectation(
            final_status="complete",
            output="desired.html",
            max_iterations=1,
            targets=(
                TargetSpec(
                    message="Form control <input> has no name attribute.",
                    severity="medium",
                    line=10,
                    cause="input_missing_name",
                    rule_id="HTML-INPUT_MISSING_NAME",
                ),
                TargetSpec(
                    message="Password field is not marked as required.",
                    severity="medium",
                    line=12,
                    cause="password_not_required",
                    rule_id="HTML-PASSWORD_NOT_REQUIRED",
                ),
                TargetSpec(
                    message="Age field accepts a negative minimum (min='-1').",
                    severity="medium",
                    line=14,
                    cause="age_allows_negative",
                    rule_id="HTML-AGE_ALLOWS_NEGATIVE",
                ),
            ),
            remaining_causes=(),
        ),
        criteria=(
            Criterion(
                id="email_missing_name",
                description="Campo de e-mail sem name.",
                status="detected",
                cause="input_missing_name",
                line=10,
            ),
            Criterion(
                id="password_not_required",
                description="Campo de senha sem required.",
                status="detected",
                cause="password_not_required",
                line=12,
            ),
            Criterion(
                id="age_negative",
                description="Campo de idade com min=-1.",
                status="detected",
                cause="age_allows_negative",
                line=14,
            ),
            Criterion(
                id="email_type",
                description="Campo de e-mail usa type=email.",
                status="satisfied",
                line=11,
            ),
            Criterion(
                id="labels",
                description="Os três inputs têm label associada.",
                status="satisfied",
                line=9,
            ),
            Criterion(
                id="submit_button",
                description="Botão de envio explícito (type=submit).",
                status="satisfied",
                line=17,
            ),
        ),
        notes=(
            "Os três defeitos descritos agora são reportados pelo validador "
            "determinístico e verificados na correção.",
            "O desired.html também corrige os nomes e o min; a correção dos "
            "três alvos é confirmada por ausência real, não presumida.",
            "Recomendações estruturais (main/h1/fieldset/autocomplete) "
            "permanecem no output e não são contadas como correção completa do "
            "arquivo; o estado complete refere-se apenas aos alvos pedidos.",
        ),
    ),
    ManualCase(
        id="11",
        language="html",
        description=(
            "HTML avançado: 14 de 15 critérios detectados; apenas o "
            "agrupamento com fieldset fica fora do escopo do formulário de 2 "
            "campos."
        ),
        provenance=PROVENANCE,
        status="partial",
        original="original.html",
        desired=None,
        expected_diagnostics=(
            ExpectedDiagnostic(
                cause="missing_lang",
                rule_id="HTML-MISSING_LANG",
                line=2,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="missing_label",
                rule_id="HTML-MISSING_LABEL",
                line=9,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="missing_label",
                rule_id="HTML-MISSING_LABEL",
                line=10,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="missing_alt",
                rule_id="HTML-MISSING_ALT",
                line=16,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="unsafe_target_blank",
                rule_id="HTML-UNSAFE_TARGET_BLANK",
                line=17,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="duplicate_id",
                rule_id="HTML-DUPLICATE_ID",
                line=19,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="unsafe_form_method",
                rule_id="HTML-UNSAFE_FORM_METHOD",
                line=8,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="input_missing_name",
                rule_id="HTML-INPUT_MISSING_NAME",
                line=9,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="password_not_required",
                rule_id="HTML-PASSWORD_NOT_REQUIRED",
                line=9,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="prefilled_password",
                rule_id="HTML-PREFILLED_PASSWORD",
                line=9,
                kind="error",
                severity="high",
            ),
            ExpectedDiagnostic(
                cause="password_missing_autocomplete",
                rule_id="HTML-PASSWORD_MISSING_AUTOCOMPLETE",
                line=9,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="input_missing_name",
                rule_id="HTML-INPUT_MISSING_NAME",
                line=10,
                kind="error",
                severity="medium",
            ),
            ExpectedDiagnostic(
                cause="button_missing_type",
                rule_id="HTML-BUTTON_MISSING_TYPE",
                line=11,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="missing_main",
                rule_id="HTML-MISSING_MAIN",
                line=7,
                kind="recommendation",
                severity="low",
            ),
            ExpectedDiagnostic(
                cause="missing_h1",
                rule_id="HTML-MISSING_H1",
                line=7,
                kind="recommendation",
                severity="low",
            ),
        ),
        criteria=(
            Criterion(
                id="form_get_password",
                description="Formulário usa method=get com campo de senha.",
                status="detected",
                cause="unsafe_form_method",
                line=8,
            ),
            Criterion(
                id="password_prefilled",
                description="Senha pré-preenchida em value.",
                status="detected",
                cause="prefilled_password",
                line=9,
            ),
            Criterion(
                id="password_missing_name",
                description="Campo de senha sem name.",
                status="detected",
                cause="input_missing_name",
                line=9,
            ),
            Criterion(
                id="coupon_missing_name",
                description="Campo de cupom sem name.",
                status="detected",
                cause="input_missing_name",
                line=10,
            ),
            Criterion(
                id="button_type",
                description="Botão sem type=submit declarado.",
                status="detected",
                cause="button_missing_type",
                line=11,
            ),
            Criterion(
                id="password_missing_label",
                description="Campo de senha sem label associada.",
                status="detected",
                cause="missing_label",
                line=9,
            ),
            Criterion(
                id="coupon_missing_label",
                description="Campo de cupom sem label associada.",
                status="detected",
                cause="missing_label",
                line=10,
            ),
            Criterion(
                id="banner_missing_alt",
                description="Imagem sem alt.",
                status="detected",
                cause="missing_alt",
                line=16,
            ),
            Criterion(
                id="target_blank",
                description="Link target=_blank sem rel=noopener.",
                status="detected",
                cause="unsafe_target_blank",
                line=17,
            ),
            Criterion(
                id="duplicate_id",
                description="id 'resumo' duplicado.",
                status="detected",
                cause="duplicate_id",
                line=19,
            ),
            Criterion(
                id="missing_lang",
                description="<html> sem atributo lang.",
                status="detected",
                cause="missing_lang",
                line=2,
            ),
            Criterion(
                id="non_semantic_layout",
                description="Não há <main>; a estrutura principal é uma div.",
                status="detected",
                cause="missing_main",
                line=7,
            ),
            Criterion(
                id="missing_h1",
                description="Documento não possui heading h1.",
                status="detected",
                cause="missing_h1",
                line=7,
            ),
            Criterion(
                id="missing_fieldset",
                description="Formulário sem fieldset/legend.",
                status="not_detected",
                line=8,
                note=(
                    "limitação de escopo: o formulário tem apenas 2 controles; "
                    "a recomendação de agrupamento só é emitida acima de 2 "
                    "controles."
                ),
            ),
            Criterion(
                id="password_autocomplete",
                description="Campo de senha sem autocomplete apropriado.",
                status="detected",
                cause="password_missing_autocomplete",
                line=9,
            ),
        ),
        notes=(
            "Matriz de 15 critérios: 14 detectáveis; apenas o agrupamento com "
            "fieldset permanece fora do escopo para este formulário de 2 campos.",
            "Formulário GET com senha e senha pré-preenchida são tratados como "
            "erros de segurança; semântica (main/h1/autocomplete/botão) é "
            "recomendação.",
        ),
    ),
)


def case_by_id(case_id: str) -> ManualCase:
    for case in CASES:
        if case.id == case_id:
            return case
    raise KeyError(f"Unknown manual case: {case_id}")


def validate_manifest() -> None:
    """Fail fast when the audit data is incomplete or inconsistent."""
    seen: set[str] = set()
    for case in CASES:
        if case.id in seen:
            raise AssertionError(f"duplicate manual case id: {case.id}")
        seen.add(case.id)
        if case.provenance != PROVENANCE:
            raise AssertionError(
                f"case {case.id}: provenance must be {PROVENANCE!r}"
            )
        if case.status not in STATUSES:
            raise AssertionError(f"case {case.id}: invalid status {case.status!r}")
        if not case.notes:
            raise AssertionError(f"case {case.id}: notes are required")
        if not case.expected_diagnostics and not case.criteria:
            raise AssertionError(f"case {case.id}: expected outcome is missing")
        if not case.original_path.is_file():
            raise AssertionError(
                f"case {case.id}: missing original fixture {case.original_path}"
            )
        if not case.original_path.read_text(encoding="utf-8").strip():
            raise AssertionError(f"case {case.id}: original fixture is empty")
        for name in filter(None, (case.desired,)):
            if not (case.directory / name).is_file():
                raise AssertionError(
                    f"case {case.id}: missing desired fixture {name}"
                )
        if case.correction is not None:
            correction = case.correction
            if correction.final_status not in FINAL_STATUSES:
                raise AssertionError(
                    f"case {case.id}: invalid final status "
                    f"{correction.final_status!r}"
                )
            if not correction.targets:
                raise AssertionError(f"case {case.id}: correction has no targets")
            if not (case.directory / correction.output).is_file():
                raise AssertionError(
                    f"case {case.id}: missing correction output "
                    f"{correction.output}"
                )
            if correction.final_status == "complete" and correction.remaining_causes:
                raise AssertionError(
                    f"case {case.id}: complete correction cannot have remaining"
                )
        if case.status in {"partial", "limitation"} and not any(
            criterion.status != "satisfied" for criterion in case.criteria
        ) and not case.correction:
            raise AssertionError(
                f"case {case.id}: partial/limitation needs documented criteria"
            )

        detected_criteria = {
            (criterion.cause, criterion.line)
            for criterion in case.criteria
            if criterion.status == "detected"
        }
        expected = {
            (item.cause, item.line) for item in case.expected_diagnostics
        }
        if detected_criteria - expected:
            raise AssertionError(
                f"case {case.id}: detected criteria without an expected "
                f"diagnostic: {sorted(detected_criteria - expected)}"
            )
        for criterion in case.criteria:
            if criterion.status not in CRITERION_STATUSES:
                raise AssertionError(
                    f"case {case.id}: invalid criterion status "
                    f"{criterion.status!r}"
                )
            if criterion.status == "detected" and (
                criterion.cause is None or criterion.line is None
            ):
                raise AssertionError(
                    f"case {case.id}: detected criterion {criterion.id} "
                    "needs cause and line"
                )
            if criterion.status == "not_detected" and not criterion.note:
                raise AssertionError(
                    f"case {case.id}: limitation {criterion.id} needs a note"
                )


__all__ = [
    "CASES",
    "CASE_DIR",
    "CorrectionExpectation",
    "Criterion",
    "ExpectedDiagnostic",
    "ManualCase",
    "TargetSpec",
    "case_by_id",
    "validate_manifest",
]

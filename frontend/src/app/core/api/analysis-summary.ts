import { Analysis, AnalysisResult } from './api.types';

function asCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? Math.round(value)
    : null;
}

/**
 * Canonical issue count of one result.
 *
 * The backend guarantees `issue_counts.total == total_issues == len(issues)`.
 * The canonical counter wins over the list length so a payload whose list was
 * trimmed for transport still shows the authoritative number, and no count is
 * ever derived from the free-text summary.
 */
export function canonicalIssueCount(
  result: AnalysisResult | null | undefined,
): number {
  const counted = asCount(result?.issue_counts?.total);
  if (counted !== null) {
    return counted;
  }
  return result?.issues?.length ?? 0;
}

/** Short pt-BR summary shared by the manual and repository result panels. */
export function analysisSuccessMessage(analysis: Analysis): string {
  const score = analysis.result?.score;
  const validationSkipped = analysis.result?.validation_skipped === true;
  const scoreStatus = analysis.result?.score_status;
  const notEvaluated =
    validationSkipped || scoreStatus === 'skipped' || scoreStatus === 'unavailable';
  const issueCount = canonicalIssueCount(analysis.result);
  const parts = [analysis.status === 'completed' ? 'Análise concluída.' : 'Análise finalizada.'];

  // A neutral 100 from a skipped validation (or an error score) is not an
  // evaluation and must not be announced as one.
  if (!notEvaluated && typeof score === 'number' && Number.isFinite(score)) {
    parts.push(`Score ${score}/100.`);
  }
  parts.push(
    issueCount === 0
      ? 'Nenhum problema encontrado.'
      : `${issueCount} ${issueCount === 1 ? 'problema encontrado' : 'problemas encontrados'}.`,
  );
  return parts.join(' ');
}

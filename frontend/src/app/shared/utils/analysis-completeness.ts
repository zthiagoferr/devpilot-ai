/**
 * Presentation of the canonical `analysis_completeness` contract.
 *
 * The backend reports the completeness status plus machine-readable reasons.
 * The UI must never hide a partial/incomplete analysis behind a plain total:
 * the number becomes a lower bound and the reasons are shown explicitly.
 */

import {
  AnalysisCompleteness,
  AnalysisResult,
  RepositoryOmittedFile,
} from '../../core/api/api.types';

export interface CompletenessNotice {
  readonly status: 'partial' | 'incomplete';
  readonly label: string;
  readonly message: string;
  readonly reasons: readonly string[];
  readonly omittedFiles: readonly RepositoryOmittedFile[];
}

const STATUS_LABELS: Readonly<Record<'partial' | 'incomplete', string>> = {
  partial: 'Análise parcial',
  incomplete: 'Análise incompleta',
};

const LIMIT_LABELS: Readonly<Record<string, string>> = {
  max_bytes: 'tamanho do código',
  max_lines: 'quantidade de linhas',
  max_issues: 'quantidade de problemas',
  max_chunks: 'quantidade de partes',
};

/** Translate one completeness reason code, keeping unknown codes visible. */
export function completenessReasonPtBr(reason: string): string {
  const value = reason.trim();
  if (value === '') {
    return '';
  }
  if (value === 'tree_truncated') {
    return 'a árvore de arquivos do repositório foi truncada';
  }
  if (value === 'source_truncated') {
    return 'parte do código-fonte não foi analisada (fonte truncada)';
  }
  if (value === 'score_status:skipped') {
    return 'a linguagem não foi reconhecida e nenhum validador executou';
  }
  if (value === 'score_status:unavailable') {
    return 'o validador local não concluiu a análise';
  }
  if (value === 'score_status:partial') {
    return 'a detecção de linguagem foi parcial';
  }

  const skipped = /^skipped_files:(\d+)$/.exec(value);
  if (skipped !== null) {
    const count = Number.parseInt(skipped[1] ?? '0', 10);
    return `${count} ${count === 1 ? 'arquivo omitido' : 'arquivos omitidos'} no carregamento do repositório`;
  }

  const failed = /^failed_chunks:(\d+)$/.exec(value);
  if (failed !== null) {
    const count = Number.parseInt(failed[1] ?? '0', 10);
    return `${count} ${count === 1 ? 'parte do arquivo não pôde ser analisada' : 'partes do arquivo não puderam ser analisadas'}`;
  }

  const limit = /^limit_exceeded:(.+)$/.exec(value);
  if (limit !== null) {
    const name = (limit[1] ?? '').trim();
    return `limite excedido: ${LIMIT_LABELS[name] ?? name}`;
  }

  const disabled = /^checks_disabled:(.+)$/.exec(value);
  if (disabled !== null) {
    const names = (disabled[1] ?? '')
      .split(',')
      .map((name) => name.trim())
      .filter((name) => name !== '');
    return `verificações desabilitadas: ${names.join(', ')}`;
  }

  if (value === 'unsplittable' || value.startsWith('unsplittable:')) {
    return 'o código não pôde ser dividido e foi analisado apenas em parte';
  }
  return value;
}

/**
 * Build the completeness banner of a result, or `null` when it is complete.
 *
 * `omittedFiles` comes from the repository load/context and is listed
 * explicitly so an omitted file never disappears from the UI.
 */
export function completenessNotice(
  result: AnalysisResult | null | undefined,
  omittedFiles?: readonly RepositoryOmittedFile[] | null,
): CompletenessNotice | null {
  const status = result?.analysis_completeness;
  if (status !== 'partial' && status !== 'incomplete') {
    return null;
  }

  const reasons = uniqueReasons(result?.completeness_reasons);
  const omitted = omittedFiles ?? [];
  const label = STATUS_LABELS[status];
  const parts: string[] = [label];
  if (reasons.length > 0) {
    parts.push(`motivos: ${reasons.join('; ')}`);
  } else {
    parts.push('a análise não cobriu todo o código');
  }
  if (omitted.length > 0) {
    const files = omitted
      .map((file) => `${file.path} (${file.reason})`)
      .join('; ');
    parts.push(`arquivos omitidos: ${files}`);
  }

  return {
    status,
    label,
    message: `${parts.join(' — ')}.`,
    reasons,
    omittedFiles: omitted,
  };
}

/** Label of the issue count; a partial/incomplete count is a lower bound. */
export function completenessIssueCountLabel(
  count: number,
  status: AnalysisCompleteness | null | undefined,
): string {
  const noun = count === 1 ? 'problema' : 'problemas';
  if (status === 'incomplete') {
    return `≥ ${count} ${noun}`;
  }
  if (status === 'partial') {
    return `${count} ${noun} (parcial)`;
  }
  return `${count} ${noun}`;
}

function uniqueReasons(reasons: readonly string[] | null | undefined): string[] {
  const translated: string[] = [];
  for (const reason of reasons ?? []) {
    const value = completenessReasonPtBr(reason);
    if (value !== '' && !translated.includes(value)) {
      translated.push(value);
    }
  }
  return translated;
}

import { describe, expect, it } from 'vitest';

import { Analysis } from './api.types';
import { analysisSuccessMessage, canonicalIssueCount } from './analysis-summary';

function analysis(result: Analysis['result']): Analysis {
  return {
    id: 'analysis-1',
    task: 'code_analysis',
    project_name: 'Sample',
    source_code: 'print(1)',
    repository_url: null,
    result,
    status: 'completed',
    created_at: '2026-11-01T12:00:00Z',
  };
}

describe('canonicalIssueCount', () => {
  it('prefers the canonical issue_counts total over the list length', () => {
    expect(
      canonicalIssueCount({
        score: 80,
        issues: [{ message: 'one', severity: 'low' }],
        issue_counts: {
          total: 5,
          errors: 3,
          recommendations: 2,
          by_severity: { low: 1 },
          by_state: { detected: 1 },
        },
      }),
    ).toBe(5);
  });

  it('falls back to the issue list length on a legacy payload', () => {
    expect(
      canonicalIssueCount({
        score: 80,
        issues: [
          { message: 'one', severity: 'low' },
          { message: 'two', severity: 'high' },
        ],
      }),
    ).toBe(2);
    expect(canonicalIssueCount(null)).toBe(0);
  });
});

describe('analysisSuccessMessage', () => {
  it('never parses the issue count from the legacy summary text', () => {
    const message = analysisSuccessMessage(
      analysis({
        score: 90,
        summary: 'Analysis completed with an overall score of 90/100 and 7 issue(s) found.',
        issues: [
          { message: 'real one', severity: 'low' },
          { message: 'real two', severity: 'high' },
        ],
        issue_counts: { total: 2, errors: 1, recommendations: 1 },
      }),
    );

    expect(message).toBe('Análise concluída. Score 90/100. 2 problemas encontrados.');
    expect(message).not.toContain('7 problemas');
  });
});

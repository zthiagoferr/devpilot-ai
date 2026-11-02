import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiClient } from '../../../core/api/api-client';
import { Analysis } from '../../../core/api/api.types';
import { AuthService } from '../../../core/auth/auth.service';
import { LoginPromptService } from '../../../core/auth/login-prompt.service';
import { AnalysisDetailComponent } from './analysis-detail.component';

const ANALYSIS: Analysis = {
  id: 'analysis-1',
  task: 'code',
  project_name: 'Financeiro',
  source_code: 'User Function Teste()\nIf .T.\nReturn\n',
  repository_url: 'owner/repo',
  result: {
    score: 68,
    summary: 'Dois problemas encontrados.',
    language: 'advpl',
    language_source: 'extension',
    confidence: 0.9,
    issues: [
      {
        severity: 'info',
        message: 'Variável global',
        line: 10,
        cause: 'global_variable',
        language: 'advpl',
        origin: 'validator',
        analysis_kind: 'heuristic_validation',
        file: 'src/app.prg',
      },
      {
        severity: 'critical',
        message: 'Bloco IF sem fechamento',
        line: 2,
        column: 4,
        cause: 'unclosed_block',
        code: 'unclosed_block',
        language: 'advpl',
        origin: 'validator',
        analysis_kind: 'heuristic_validation',
        file: 'src/app.prg',
      },
    ],
  },
  status: 'completed',
  created_at: '2026-10-28T12:00:00Z',
};

describe('AnalysisDetailComponent', () => {
  const getAnalysis = vi.fn();
  const loginOpen = vi.fn();

  beforeEach(async () => {
    getAnalysis.mockReset();
    loginOpen.mockReset();
    getAnalysis.mockResolvedValue(ANALYSIS);

    await TestBed.configureTestingModule({
      imports: [AnalysisDetailComponent],
      providers: [
        provideRouter([]),
        { provide: ApiClient, useValue: { getAnalysis } },
        { provide: AuthService, useValue: { isAuthenticated: () => false } },
        { provide: LoginPromptService, useValue: { open: loginOpen } },
      ],
    }).compileComponents();
  });

  async function settle(fixture: ComponentFixture<AnalysisDetailComponent>): Promise<void> {
    for (let index = 0; index < 10; index += 1) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      fixture.detectChanges();
    }
  }

  it('renders language, translated causes, origin, location and the ADVPL disclaimer', async () => {
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(getAnalysis).toHaveBeenCalledWith('analysis-1', expect.any(AbortSignal));
    expect(element.textContent).toContain('Financeiro');
    expect(element.textContent).toContain('ADVPL');
    expect(element.textContent).toContain('90% de confiança');
    expect(element.textContent).toContain('Causa: Bloco sem fechamento');
    expect(element.textContent).toContain('Causa: Variável global');
    expect(element.textContent).toContain('src/app.prg:2:4');
    expect(element.textContent).toContain('Validação local (heurística)');
    expect(element.textContent).toContain('Análise estática — não valida compilação');
    expect(element.textContent).toContain('Corrigir com IA');
  });

  it('shows "Não avaliado" when the language was not recognized', async () => {
    getAnalysis.mockResolvedValue({
      ...ANALYSIS,
      result: {
        score: 100,
        summary: 'Language detection did not select a structural validator.',
        language: 'unknown',
        language_source: 'fallback',
        confidence: 0,
        issues: [
          {
            severity: 'info',
            message: 'Language could not be detected from the file path or content.',
            cause: 'language_undetected',
            language: 'unknown',
            origin: 'validator',
            analysis_kind: 'heuristic_validation',
          },
        ],
        validation_skipped: true,
      },
    });
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(element.textContent).toContain('Não avaliado');
    expect(element.textContent).toContain('Idioma não reconhecido — selecione manualmente.');
    expect(element.textContent).not.toContain('100/100');
  });

  it('shows the completeness banner and the canonical count of a partial analysis', async () => {
    getAnalysis.mockResolvedValue({
      ...ANALYSIS,
      result: {
        ...ANALYSIS.result,
        issue_counts: { total: 3, errors: 2, recommendations: 1 },
        analysis_completeness: 'partial',
        completeness_reasons: ['limit_exceeded:max_lines'],
      },
    });
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(element.textContent).toContain('Análise parcial');
    expect(element.textContent).toContain('limite excedido: quantidade de linhas');
    expect(element.textContent).toContain('3 problemas (parcial)');
    expect(element.textContent).toContain('Todos (3)');
  });

  it('sorts issues by severity before rendering', async () => {
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    const text = element.textContent ?? '';
    expect(text.indexOf('Bloco IF sem fechamento')).toBeLessThan(text.indexOf('Variável global'));
  });

  it('shows the local structural caveat when an evaluation finds no issues', async () => {
    getAnalysis.mockResolvedValue({
      ...ANALYSIS,
      result: {
        score: 100,
        summary: 'HTML structural checks found no issues.',
        language: 'html',
        confidence: 0.99,
        score_status: 'evaluated',
        coverage: {
          html: {
            score_status: 'evaluated',
            checks: ['structure', 'accessibility'],
            limitations: ['Structural and basic accessibility checks only; not an HTML validator'],
          },
        },
        issues: [],
      },
    });
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(element.textContent).toContain('não garante ausência de riscos');
    expect(element.textContent).toContain('Cobertura da análise');
    expect(element.textContent).toContain('O que foi verificado');
    expect(element.textContent).toContain('Estrutura');
    expect(element.textContent).toContain('O que não é coberto');
    expect(element.textContent).toContain('não é um validador HTML');
  });

  it('explains a partial evaluation while keeping the score', async () => {
    getAnalysis.mockResolvedValue({
      ...ANALYSIS,
      result: {
        ...ANALYSIS.result,
        score: 90,
        score_status: 'partial',
      },
    });
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(element.textContent).toContain('90');
    expect(element.textContent).toContain('Análise parcial — confirme a linguagem manualmente.');
  });

  it('does not present the error score as an evaluation when the validator is unavailable', async () => {
    getAnalysis.mockResolvedValue({
      ...ANALYSIS,
      result: {
        ...ANALYSIS.result,
        score: 90,
        score_status: 'unavailable',
        summary: 'Structural validation could not be completed.',
      },
    });
    const fixture = TestBed.createComponent(AnalysisDetailComponent);
    fixture.componentRef.setInput('id', 'analysis-1');
    fixture.detectChanges();
    await settle(fixture);

    const element = fixture.nativeElement as HTMLElement;
    expect(element.textContent).toContain('Indisponível');
    expect(element.textContent).toContain('Validação indisponível');
    expect(element.textContent).not.toContain('90/100');
  });
});

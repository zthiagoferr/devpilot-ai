# Modelo de diagnóstico

Este documento descreve o contrato canônico de diagnósticos usado pela análise,
pela correção assistida e pela interface. O objetivo é ter **uma única
definição de identidade e de contagem**: a lista consolidada de diagnósticos é a
fonte de verdade do total exibido ao usuário.

## 1. Diagnostic

Um `Diagnostic` (`app/diagnostics/model.py`) é um registro imutável com:

| Campo | Descrição |
| --- | --- |
| `id` | Identidade estável da ocorrência: `sha256("<base_id>:<occurrence>")[:24]`. |
| `base_id` | Identidade do problema independente de linha/coluna. |
| `fingerprint_version` | Versão do algoritmo de fingerprint (atualmente `1`). |
| `language` | Linguagem do arquivo (`python`, `advpl`, `javascript`, `html`, `css`...). |
| `file` | Caminho relativo, quando disponível. |
| `line`, `column` | Posição; usada para distinguir ocorrências, nunca para o `base_id`. |
| `severity` | Severidade original do achado. |
| `kind` | `error` ou `recommendation`. |
| `rule_id` | Regra canônica (`PY-PYTHON_SYNTAX`, `CA1001`, `TEST-...`, `DOC-...`). |
| `cause` | Causa estável do validador, quando houver. |
| `message` | Mensagem legível. |
| `code` | Trecho/alias de código associado. |
| `origin` | Origem (`validator`, `ai`, `mixed`). |
| `analysis_kind` | Tipo de análise que gerou o achado. |
| `provenance` | Agents/analisadores que reportaram o mesmo diagnóstico (tupla ordenada). |
| `occurrence` | Ocorrência 1..N dentro do mesmo `base_id`. |
| `state` | Estado do ciclo de vida do diagnóstico. |

Estados válidos (`DiagnosticState`):

- `detected`: detectado na análise atual;
- `corrected`: corrigido e confirmado;
- `not_corrected`: tentou corrigir e não resolveu;
- `not_verifiable`: não foi possível verificar;
- `false_positive`: classificado como falso positivo;
- `regressed`: corrigido anteriormente e reapareceu.

As transições permitidas ficam em `app/diagnostics/state.py`.

## 2. Fingerprint

O `base_id` responde "que problema é este?" e **não** responde "onde ele
está?". Por isso `line` e `column` ficam fora do fingerprint: mover um bloco de
código não cria um problema novo.

```
anchor   = normalize_message(message)   # ou trecho de linha normalizado
base_id  = sha256(canonical_json({
    "v": 1,
    "language": language,
    "file": file,
    "rule_id": rule_id,
    "kind": kind,
    "anchor": anchor,
}))[:24]
id       = sha256(f"{base_id}:{occurrence}")[:24]
```

`anchor` é normalizado (`app/diagnostics/text.py`): minúsculas, remoção de
referências a linha (`line 7`, `linha 7`, `line:column`) e espaços colapsados.

Duas ocorrências reais do **mesmo** problema no mesmo arquivo (por exemplo duas
imagens sem `alt`) têm o mesmo `base_id`, mas `occurrence` 1 e 2 — e, portanto,
`id` diferentes. A numeração de `occurrence` é determinística: ordenada por
linha/coluna e depois pela ordem de entrada (`assign_ids`).

## 3. Catálogo de regras

`app/diagnostics/catalog.py` resolve `rule_id` e `kind`:

1. `rule_id` explícito existente é preservado (ex.: `CA1001`, `CA3001`).
2. Sem `rule_id`, usa-se `<PREFIXO>-<CAUSE>` com prefixo por linguagem
   (`PY`, `ADVPL`, `JS`, `HTML`, `CSS`, `TEST`, `DOC`, `AI`).
3. Sem `cause`, a mensagem é transformada em slug para completar a regra.
4. `kind` explícito é preservado; sem ele:
   - `critical`, `high`, `medium`, `warning`, `error` → `error`;
   - `low`, `info` → `recommendation`;
   - causas de estilo/segurança listadas no catálogo (`naming_convention`,
     `global_variable`, `important_usage`, `debugger_statement`, `eval_usage`,
     `duplicate_dict_key`) → `recommendation`;
   - regras `DOC-*` e `TEST-*` → `recommendation`;
   - `unverified_totvs_api` → `error` (sinal de segurança).

## 4. Deduplicação e contagem única

`app/diagnostics/aggregate.py`:

1. canonicaliza cada issue (regra, tipo, fingerprint);
2. agrupa por `(language, file, base_id, line, column)` para mesclar
   proveniência — o mesmo erro de sintaxe reportado por `code_agent`,
   `test_agent` e `docs_agent` vira **um** diagnóstico com 3 provenances;
3. atribui `occurrence` por `base_id`, ordenando por linha/coluna, para manter
   ocorrências reais separadas;
4. ordena a lista de forma estável;
5. calcula `issue_counts`:

```json
{
  "total": 3,
  "errors": 2,
  "recommendations": 1,
  "by_severity": {"critical": 1, "medium": 1, "low": 1},
  "by_state": {"detected": 3}
}
```

**Regra de contagem única:** em qualquer payload,

```
total_issues == len(issues) == issue_counts["total"]
errors + recommendations == total
```

O `ReportAgent` e o `AnalysisService` usam essa lista consolidada. Nenhum campo
de total é calculado por soma de listas não deduplicadas.

## 5. Matching antes/depois

`app/diagnostics/matching.py` compara diagnósticos de duas execuções por
`base_id` + `occurrence`, usando a linha apenas como desempate de proximidade.
Isso substitui a contenção textual de mensagens como critério principal. Issues
legadas sem `base_id`/`id` continuam usando a assinatura por
`rule_id`/`cause`/mensagem normalizada como fallback.

## 6. Completude da análise

`app/diagnostics/completeness.py` deriva:

- `complete`: todos os checks planejados rodaram;
- `partial`: a análise rodou com limitações (árvore truncada, score parcial,
  checks desabilitados);
- `incomplete`: a análise não cobriu o alvo (linguagem não avaliada, validador
  indisponível, arquivos ignorados ou limite excedido).

`completeness_reasons` lista as causas legíveis, por exemplo
`score_status:skipped`, `tree_truncated`, `skipped_files:2` ou
`limit_exceeded:max_lines`.

## 7. Compatibilidade

Os novos campos de `AnalysisIssue` (`id`, `kind`, `state`, `provenance`,
`occurrence`, `fingerprint_version`) são aditivos e opcionais. Campos sem valor
continuam sendo omitidos na serialização; `severity`, `message` e `line`
mantêm o formato histórico.

## 8. Correção iterativa verificável (Fase 4)

`POST /corrections` em modo `full` não rejeita mais por quantidade de issues.
O `CorrectionPlanner` (`app/corrections/plan.py`) ordena os alvos por
severidade/kind e os divide em lotes de `correction_batch_size` (o antigo
`correction_full_max_issues` continua como alias). Acima de
`correction_block_threshold_lines`/`_bytes`, a fonte é particionada nos mesmos
blocos sintáticos da análise (`app/languages/partition.py`) e cada bloco é
aplicado por offsets (`app/corrections/blocks.py`), sem truncamento.

O `IterativeCorrectionEngine` executa uma iteração por lote/bloco:

1. chama o provedor com timeout limitado ao orçamento restante;
2. aceita `corrected_code` (arquivo inteiro) ou `corrected_block` (bloco);
3. aplica as verificações de segurança (`correction_safety.py`);
4. revalida o **arquivo inteiro** com `validate_source`;
5. casa antes/depois por `base_id` + `occurrence` (`diagnostics/matching.py`),
   usando contenção textual apenas como fallback legado;
6. classifica cada alvo como `corrected`, `not_corrected`, `not_verifiable` ou
   `regressed`; uma regressão reverte o bloco e é registrada em `issues_new`.
   Um alvo que o validador determinístico nunca reportou (por exemplo, um
   achado apenas de IA) é `not_verifiable`: a ausência depois da correção não é
   evidência de resolução;
7. detecta ciclo (hash normalizado repetido, inclusive o original) e para com
   `blocked`/`cycle`;
8. agrega `complete | partial | blocked | failed` e a lista de
   `remaining_targets`.

`correction_sync_budget_seconds` limita a requisição síncrona: ao esgotar, a
resposta é `partial` com os alvos restantes, nunca um timeout de proxy.

### Jobs retomáveis (serverless)

Como não há worker, `POST /corrections/full/jobs` apenas valida e persiste o
plano (`correction_jobs`, migration `0004`, estritamente aditiva). `GET
/corrections/full/jobs/{id}` é somente leitura e informa o próximo bloco;
`POST .../advance` executa exatamente uma iteração do engine sob um lease
otimista. Lease ativo concorrente responde `409`; lease expirado retoma de
`current_code`/`remaining` persistidos. Jobs são owner-scoped e exigem
autenticação; cada `advance` consome uma requisição do rate limit de correções.

O limite de iterações de um job é derivado dos seus próprios alvos (uma
iteração por lote mais margem de retentativa), não do
`correction_max_iterations` síncrono (default 3). Um teto absoluto de segurança,
`correction_job_max_iterations` (default 300), e a detecção de ciclo por hash
impedem retomada infinita. `next_action` continua `advance` enquanto houver
alvos processáveis; `partial` só aparece quando o teto, o orçamento ou uma
condição terminal é atingido.

Falhas transitórias do provider (timeout, resposta inválida, erro do provider)
liberam o lease e mantêm o job retomável (`running`) com `last_error_code` e um
contador de tentativas no JSON de baseline. `correction_job_max_transient_attempts`
(default 3) limita as retentativas consecutivas; só então o job vira `failed`
com o código `<motivo>_attempts_exhausted`. Rejeição de segurança, linguagem não
suportada e ciclo confirmado continuam terminais.

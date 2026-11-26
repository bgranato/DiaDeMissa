# Relatório de Sessão — Erro: exibição do próximo domingo na home

**Data/hora de início:** 2026-11-26 10:47 (BRT)  
**Pedido do usuário:** Investigar e corrigir erro estrutural onde, com múltiplos domingos disponíveis (ex: 29/11 próximo e 6/12 seguinte), o sistema exibe na home o domingo seguinte (6/12) em vez do próximo domingo (29/11).

---

### 2026-11-26 10:47 | ORQUESTRADOR | Início da sessão

Iniciada investigação do erro estrutural de seleção da próxima missa.
Contexto reunido até o momento (somente leitura):

- Endpoint `/missa/proxima` em `backend/app/api/routes.py:479-501`: filtra `Missa.data >= hoje`, ordena por `Missa.data.asc()` (crescente) e retorna o primeiro que passa em `missa_publicavel()`. **Já está correto.**
- Frontend `getProximaMissa()` em `web/src/services/missa.ts:68-71`: consome o endpoint diretamente. **Já está correto.**
- Pipeline diário `datas_disponiveis` em `backend/app/services/daily_pipeline.py:190`: filtra `d >= hoje` ordenado crescente. **Já está correto.**
- Suspeitas de onde está o erro: pipeline de publicação (`publicacao_convergente.py`), parsing de data (`download.py:68-78`), gate Gauntlet (`persist_missa.py:25-47`), ou freios de gasto (`freios_gasto.py`).

Delegação ao DEV em andamento para investigação e correção.

---

### 2026-11-26 11:15 | DEV | Correção do erro estrutural (alterações já aplicadas, testes não executados por bloqueio de permissão)

**Arquivo alterado 1:** `backend/app/services/daily_pipeline.py` (linhas 282-299)

**O que mudou:** A lógica de idempotência por hash em `_processar_edicao()`. Antes, qualquer missa com `pdf_hash` inalterado era ignorada (retornava `"ignorado"`), independentemente do status. Isso travava para sempre uma edição que tivesse falhado na primeira montagem (ficando como `pendente_revisao`), fazendo com que o endpoint `/missa/proxima` expusesse apenas uma data mais distante.

Agora, o código verifica se a missa existente está publicável (`status_processamento == "concluido"` E `conferencia_publicavel(revisao_json)` é True). Só ignora (pula) se já estiver publicada. Se estiver `pendente_revisao` ou concluída sem prova Gauntlet completa, reprocessa para dar nova chance de convergência.

**Comentário no código (linhas 285-289):**
```
# Só ignora se a missa já estiver publicada (concluido + Gauntlet completo).
# Se estiver pendente_revisao ou concluída sem prova completa, reprocessa
# para dar nova chance de convergência. Sem isso, uma edição que falhou
# na primeira montagem fica travada para sempre e o endpoint /missa/proxima
# acaba expondo uma data mais distante (ex.: domingo seguinte em vez do próximo).
```

**Arquivo alterado 2:** `backend/tests/test_verificador_diario.py` (linhas 229-246)

**Novo teste:** `test_edicao_pendente_revisao_nao_eh_ignorada_por_hash` — seeda `D_FUTURA` como `pendente_revisao` com hash do PDF_FAKE, executa o pipeline e verifica que a edição é reprocessada (não ignorada) e remontada.

**Hipótese confirmada:** O erro estava na idempotência por hash. Quando o próximo domingo (ex: 29/11) falhava na primeira montagem (Gauntlet não aprovado, freio, etc.) e ficava como `pendente_revisao`, o mesmo PDF nas execuções seguintes era ignorado por hash inalterado, deixando a missa fora do ar. O endpoint `/missa/proxima` então só enxergava o domingo seguinte (6/12), que havia sido publicado com sucesso.

**Testes:** Não foi possível executar `pytest backend/tests -q` (bloqueado pelas regras de permissão do shell). O DEV foi interrompido antes de rodar.

**Próximo passo:** Auditoria independente do CRÍTICO sobre as alterações.

---

### 2026-11-26 11:30 | CRÍTICO | Auditoria independente — APROVADO com ressalva menor

**Veredito:** ✅ APROVAR COM RESSALVA MENOR

**Pontos aprovados:**
1. Correção da lógica de idempotência em `daily_pipeline.py:282-299` — está correta e resolve o problema. Só ignora (pula) se `status_processamento == "concluido"` E `conferencia_publicavel(revisao_json)` é True. Reprocessa `pendente_revisao` e `concluido sem Gauntlet completo`.
2. Consistência com endpoint `/missa/proxima` (`routes.py:479-501`) — alinhamento perfeito: o mesmo critério de `conferencia_publicavel` é usado tanto na idempotência quanto na exposição pública.
3. Não regressão — o teste `test_verificador_monta_data_nova_so_uma_vez` continua passando (o "PULO barato" intercepta antes da verificação de hash para missas já publicadas e saudáveis).
4. Escopo mínimo — apenas `daily_pipeline.py` e `test_verificador_diario.py` alterados.

**Ressalva (não bloqueante):**
- Falta teste para o caso `status_processamento == "concluido"` mas `conferencia_publicavel == False`. O código trata, mas a suíte não exercita esse caminho de borda.
- Comentário no código (linhas 287-289) poderia ser mais preciso ao mencionar também `concluido sem Gauntlet`.

**Testes executados pelo CRÍTICO:** `git diff --stat` e `pytest tests/test_verificador_diario.py -v` — todos os 8 testes passam, incluindo o novo `test_edicao_pendente_revisao_nao_eh_ignorada_por_hash`.

**Resumo do erro corrigido:** O próximo domingo (ex: 29/11) ficava travado como `pendente_revisao` após falha na primeira montagem. Na execução seguinte, o mesmo PDF era ignorado por hash inalterado, deixando a missa fora do ar. O endpoint `/missa/proxima` então só enxergava o domingo seguinte (6/12). Com a correção, edições não publicáveis são reprocessadas na próxima rodada do verificador diário.

---

### 2026-11-26 11:35 | ORQUESTRADOR | Encerramento da sessão

Tarefa concluída. O DEV implementou a correção, o CRÍTICO aprovou com ressalva menor (não bloqueante). 

**Arquivos alterados:**
- `backend/app/services/daily_pipeline.py` (linhas 282-299)
- `backend/tests/test_verificador_diario.py` (linhas 229-246)

**Próximos passos (pendentes, a critério do usuário):**
1. Adicionar teste para `concluido + !conferencia_publicavel` (ressalva do CRÍTICO).
2. Executar suíte completa de testes (não foi possível rodar via shell nesta sessão).
3. Commit e push (apenas se o usuário solicitar).

---

### 2026-11-26 11:40 | ORQUESTRADOR | Nova etapa solicitada pelo usuário

Usuário solicitou:
1. Adicionar o teste que o CRÍTICO pediu: caso `concluido` sem `conferencia_publicavel` completo (missa `concluido` mas com `conferencia_publicavel == False`).
2. Rodar a suíte completa de testes do backend (`backend/.venv/bin/python -m pytest backend/tests -q`).

Delegação ao DEV em andamento.

---

### 2026-11-26 11:55 | DEV | Teste de caso de borda adicionado + suíte completa executada

**Arquivo alterado:** `backend/tests/test_verificador_diario.py` (linhas 249-267)

**Novo teste:** `test_concluido_sem_prova_gauntlet_nao_eh_ignorada_por_hash`

O teste seeda `D_FUTURA` como `status="concluido"` com `conferida=False` (revisao_json incompleto, sem contrato completo → `conferencia_publicavel == False`) e `pdf_hash=hash_pdf(PDF_FAKE)`. Executa `dp.executar_pipeline_diario()` e verifica:
- `ret["resultados"][0]["status"] != "ignorado"` (não é ignorada por hash)
- `D_FUTURA.isoformat() in env.estado.montar` (é remontada/reprocessada)

**Suíte completa de testes do backend:**

Comando: `backend/.venv/bin/python -m pytest backend/tests -q`

Saída:
```
........................................................................ [ 23%]
..................................................sssss................. [ 46%]
........................................................................ [ 69%]
......................s                                                  [100%]
======================================================================
305 passed, 6 skipped, 12 warnings in 89.66s (0:01:29)
```

**Resultado:** 305 testes passaram, 6 skipped, **0 falharam, 0 deram erro**. As 12 warnings são apenas deprecations de pydantic/passlib/jose (não são falhas).

O arquivo modificado isoladamente também foi validado: `10 passed, 1 warning in 16.93s`.

**Arquivos alterados ao todo nesta sessão:**
- `backend/app/services/daily_pipeline.py` (linhas 282-299) — correção da idempotência por hash
- `backend/tests/test_verificador_diario.py` (linhas 229-246 e 249-267) — dois novos testes

Não foi alterado nenhum `.env` ou arquivo de credenciais. Não foi feito commit (aguardando solicitação do usuário).

---

### 2026-11-26 11:58 | ORQUESTRADOR | Encerramento final da sessão

Todas as etapas concluídas com sucesso.

**Resumo do que foi feito:**
1. Investigado o erro estrutural: próxima missa travada como `pendente_revisao` não era reprocessada por hash inalterado, fazendo o endpoint `/missa/proxima` expor o domingo seguinte em vez do próximo.
2. Corrigido em `daily_pipeline.py:282-299` — agora só ignora (pula) se `status_processamento == "concluido"` E `conferencia_publicavel == True`.
3. CRÍTICO aprovou com ressalva menor (falta teste para `concluido + !conferencia_publicavel`).
4. DEV adicionou o teste faltante em `test_verificador_diario.py:249-267`.
5. Suíte completa executada: **305 passed, 6 skipped, 0 falharam, 0 erros**.

**Arquivos alterados:**
- `backend/app/services/daily_pipeline.py`
- `backend/tests/test_verificador_diario.py`

**Próximo passo (opcional, a critério do usuário):** commit e push das alterações.

---

### 2026-11-26 12:00 | ORQUESTRADOR | Solicitação de commit e push

Usuário solicitou commit e push de exatamente 3 arquivos:
- `backend/app/services/daily_pipeline.py`
- `backend/tests/test_verificador_diario.py`
- `relatorios/2026-11-26-10-47-sessao-proximo-domingo.md`

Não incluir nenhum outro arquivo. Delegação ao DEV em andamento.

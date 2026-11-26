# Relatório de Sessão — Home só exibe próximo domingo

**Data/hora de início:** 2026-11-26 13:34 (BRT)  
**Pedido do usuário:** Corrigir para que a home só exiba a missa do próximo domingo, nunca uma posterior. Calcular o próximo domingo (hoje se hoje for domingo) e só aceitar missas com data entre hoje e esse domingo, inclusive. Se nenhuma estiver publicável nesse intervalo, retornar montada False com a data do próximo domingo. Aplicar a mesma regra nos endpoints /missa/proxima e /missa/agenda, usando uma função comum. Criar testes para 3 cenários. Rode suíte completa, peça revisão ao CRÍTICO, registre no relatório. Não faça commit.

---

### 2026-11-26 13:34 | ORQUESTRADOR | Início da sessão

Iniciada investigação dos endpoints /missa/proxima e /missa/agenda para entender a lógica atual antes de aplicar a correção.

Contexto conhecido:
- Endpoint /missa/proxima em backend/app/api/routes.py:479-501: filtra Missa.data >= hoje, ordena por Missa.data.asc(), retorna o primeiro que passa em missa_publicavel()
- Endpoint /missa/agenda: precisa ser localizado e lido
- Função auxiliar necessária: calcular próximo domingo e filtrar por intervalo [hoje, proximo_domingo]

Delegação ao CODEBASE para mapear ambos os endpoints e a função missa_publicavel.

---

### 2026-11-26 13:45 | CODEBASE | Investigação concluída

**Arquivo:** backend/app/api/routes.py

**Endpoint /missa/proxima (linhas 479-501):**
- Filtra `Missa.data >= hoje`, ordena por `Missa.data.asc()`, retorna o primeiro que passa em `missa_publicavel()`
- Se nenhuma, retorna `{"data": None, "celebracao": None, "categoria": None, "montada": False}`

**Endpoint /missa/agenda (linhas 517-558):**
- Exige conta de usuário
- Busca 3 missas anteriores + a próxima
- Para a próxima: filtra `Missa.data >= hoje`, ordena asc, retorna primeira publicável com `montada: True`
- Se nenhuma: calcula próximo domingo com `(6 - hoje.weekday()) % 7` e retorna `montada: False` com a data do próximo domingo

**Função missa_publicavel (linhas 221-232):**
- Exige `status_processamento == "concluido"` + `conferencia_publicavel()` + blocos não vazios

**Função data_liturgica_do_dia (linhas 451-457):**
- Trata vigília: sábado após 16h → domingo

**Cálculo de próximo domingo já existe na linha 554:** `(6 - hoje.weekday()) % 7` onde domingo=6

**Plano de correção:**
1. Criar função comum `_proximo_domingo(hoje: date) -> date` que calcula o próximo domingo (hoje se hoje for domingo)
2. Criar função comum para filtrar missas no intervalo [hoje, proximo_domingo]
3. Aplicar em ambos os endpoints
4. Se nenhuma publicável no intervalo, retornar montada False com data do próximo domingo

Delegação ao DEV em andamento.

---

### 2026-11-26 13:50 | DEV | Implementação concluída

**Arquivo modificado:** `backend/app/api/routes.py`

**Funções comuns adicionadas (linhas 460-482):**
- `_proximo_domingo(hoje: date) -> date` — retorna hoje se for domingo, senão o próximo domingo.
- `_missas_ate_proximo_domingo(db, hoje) -> list[Missa]` — filtra `Missa.data >= hoje`, `Missa.data <= prox_dom`, `status_processamento == "concluido"`, ordenado por data asc.

**Endpoint `/missa/proxima` (linhas 504-530):**
- Agora usa `_missas_ate_proximo_domingo` em vez de filtrar apenas `data >= hoje`.
- Se nenhuma publicável no intervalo, retorna `{"data": prox_dom.isoformat(), "celebracao": None, "categoria": None, "montada": False}`.

**Endpoint `/missa/agenda` (linhas 546-586):**
- A busca de `proxima` usa `_missas_ate_proximo_domingo`.
- `proxima` sem montagem recebe `montada: False` + data do próximo domingo.
- Busca de `anteriores` (`data < hoje`) permanece inalterada.

**Arquivo novo:** `backend/tests/test_proximo_domingo.py` — 7 testes:
1. `test_proxima_retorna_primeiro_domingo_dentro_do_intervalo` — 29/11 e 06/12 prontas → retorna 29/11 montada.
2. `test_proxima_somente_domingo_seguinte_retorna_nao_montada` — só 06/12 pronta → montada False, data 29/11.
3. `test_proxima_hoje_e_domingo_retorna_hoje` — hoje domingo (29/11) pronto → retorna 29/11.
4. `test_proxima_ignora_missa_fora_do_intervalo` — 06/12 pronta mas fora do intervalo → montada False, data 29/11.
5. `test_agenda_retorna_primeiro_domingo_dentro_do_intervalo` — agenda.proxima = 29/11 montada.
6. `test_agenda_somente_domingo_seguinte_retorna_nao_montada` — agenda.proxima montada False, data 29/11.
7. `test_solenidade_entre_semana_dentro_do_intervalo_eh_retornada` — solenidade em dia útil dentro de [hoje, prox_dom] é retornada.

**Suíte completa:** `backend/.venv/bin/python -m pytest backend/tests -q` → **312 passed, 6 skipped** (inclui os 7 testes novos).

**Não foi feito commit.** Não foi feito push.

**Próximo passo:** Revisão independente do CRÍTICO.

---

### 2026-11-26 14:10 | CRÍTICO | Auditoria independente — APROVADO com observação

**Veredito:** ✅ APROVAR a alteração do próximo domingo

**Pontos aprovados:**
1. `_proximo_domingo` (routes.py:460-463) — fórmula `(6 - weekday) % 7` correta, retorna hoje se domingo.
2. `_missas_ate_proximo_domingo` (routes.py:466-482) — filtra `data >= hoje`, `data <= prox_dom`, `status_processamento == "concluido"`, ordenado por data asc. Usada por ambos os endpoints (DRY satisfeito).
3. `/missa/proxima` (routes.py:504-530) — usa a função comum; se nenhuma publicável, retorna montada False com data do próximo domingo (não `data: None`).
4. `/missa/agenda` (routes.py:546-587) — `proxima` usa a função comum; `anteriores` (`data < hoje`) inalterado; se nenhuma publicável, montada False com data do próximo domingo.
5. Testes (7 em `test_proximo_domingo.py`) — cobrem todos os 3 cenários exigidos + casos de borda (hoje é domingo, missa fora do intervalo, ordem embaralhada no DB).
6. Não regressão — suíte completa: **312 passed, 6 skipped**.

**Observação (fora do escopo da tarefa atual):**
- `git status` mostra dois arquivos adicionais modificados que NÃO fazem parte deste pedido:
  - `backend/app/pipeline/structure.py` — mudanças substanciais no parser de PDF (regex de referência, descrição, blocos L., Vivência, nova função `gerar_mapa_python`)
  - `backend/tests/test_folhetos_snapshot.py` — 2 novos testes para as mudanças do `structure.py`
- Essas alterações são do trabalho anterior (correção de idempotência por hash) e não foram auditadas neste relatório. O usuário deve confirmar se deseja incluí-las em algum commit futuro.

**Observação extra:**
- A função `_missa_publica_para_visitante` (routes.py:247-268) ainda usa lógica antiga para visitantes (filtra `data > hoje` sem limite do próximo domingo). Não foi pedido para corrigir nesta tarefa.

---

### 2026-11-26 14:15 | ORQUESTRADOR | Registro da observação sobre arquivos extra

O CRÍTICO apontou que `backend/app/pipeline/structure.py` e `backend/tests/test_folhetos_snapshot.py` estão modificados no repositório, mas não fazem parte desta tarefa (próximo domingo na home). Essas alterações são do trabalho anterior (correção de idempotência por hash).

**Decisão necessária do usuário:**
- Estas alterações extras devem ser incluídas em algum commit, ou devem ser deixadas de fora (não commitadas)?
- O usuário pediu explicitamente "Não faça commit até eu pedir" para esta tarefa.

Nenhum commit ou push foi feito nesta sessão.

---

### 2026-11-26 14:20 | ORQUESTRADOR | Solicitação de commit e push

Usuário decidiu deixar `structure.py` e `test_folhetos_snapshot.py` de fora (não commitados).

Usuário solicitou commit e push de exatamente 3 arquivos:
- `backend/app/api/routes.py`
- `backend/tests/test_proximo_domingo.py`
- `relatorios/2026-11-26-13-34-sessao-proximo-domingo-home.md`

Mensagem de commit: "Home exibe apenas a missa até o próximo domingo"

Não incluir nenhum outro arquivo. Delegação ao DEV em andamento.
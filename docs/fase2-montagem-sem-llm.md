# FASE 2 — Montagem 100% por Código, Sem LLM

**Arquivo:** `docs/fase2-montagem-sem-llm.md`  
**Versão:** 1.0 (planejamento)  
**Contexto:** TAREFA 38 do CANAL.md — continuação da FASE 1 (TAREFA 37, commit 14586f9 publicado na VPS, health 200)

---

## (a) O que a FASE 1 já entregou e pode ser reaproveitado

| Item | Arquivo / Função | Descrição |
|------|------------------|-----------|
| **Des-hifenização** | `backend/app/pipeline/clean.py:7-61` → `limpar()` | Junta palavras quebradas no fim de linha (`Raste-\njarás` → `Rastejarás`) preservando hífens legítimos (`põe-se`, `Gn 3,9-15`, `todo-poderoso`). Remove soft-hyphen (U+00AD). |
| **Seções por cabeçalho do folheto** | `backend/app/pipeline/secao.py:108-149` → `dividir_em_secoes()` | Divide `texto_limpo` em seções pelos cabeçalhos numerados e divisores exatos do folheto (ex.: "1. Canto de Entrada", "Ritos Iniciais"). Cada seção vai do seu cabeçalho até o próximo. |
| **Ancoragem de blocos ao PDF** | `backend/app/pipeline/secao.py:366-408` → `ancorar_blocos()` | Substitui o conteúdo de cada bloco pelo trecho EXATO da seção correspondente no PDF. Blocos sem seção correspondente ("fala fora do folheto") são removidos. Canto só com título no PDF fica só com o título (não é divergência). |
| **Referências bíblicas por regex** | `backend/app/pipeline/secao.py:213-227` → `extrair_referencia_secao()` | Extrai referências (Sl/Mt/Mc/Lc/Jo/At/Rm/Gn/etc.) do `texto_limpo`, presas ao cabeçalho da respectiva leitura — nunca aceita a referência enviada pelo modelo. |
| **Cabeçalho preenchido por código** | `backend/app/pipeline/montagem_convergente.py:355-367` (dentro de `_montar_mm`) | Se o modelo omitir `data`, `ano_liturgico`, `titulo_celebracao`, `categoria`, `creditos_cantos`, o código preenche (data = data do pipeline; demais extraídos do cabeçalho do PDF via `structure.py:159-241` → `extrair_metadados()`). |
| **Verificador determinístico** | `backend/app/services/verificador_lexical.py` + `backend/app/services/auditor_missa.py` → `conferir_cobertura_liturgica()` | Duas camadas: (1) léxico — nenhuma palavra da montagem pode estar fora do vocabulário do `texto_limpo`; (2) cobertura palavra-a-palavra — âncoras essenciais + tokens distintivos do corpo litúrgico (sem rodapé/masthead). Gate de publicação: `conferencia_publicavel()` em `persist_missa.py:25-59` exige `conferida=True`, `divergencias_restantes=[]` e contrato Gauntlet válido. |
| **Decisão de publicar pelo código** | `backend/app/services/persist_missa.py:25-59` → `conferencia_publicavel()` | O revisor LLM vira apenas aviso (`observacao_llm`); divergência apontada pelo LLM em bloco idêntico ao PDF é descartada. |

**Arquivos da FASE 1 que a FASE 2 reaproveita integralmente:**
- `backend/app/pipeline/clean.py` (des-hifenização)
- `backend/app/pipeline/secao.py` (seções, ancoragem, referências)
- `backend/app/services/verificador_lexical.py` (camada léxica)
- `backend/app/services/auditor_missa.py` (camada de cobertura + âncoras)
- `backend/app/services/persist_missa.py` (gate `conferencia_publicavel`)
- `backend/app/pipeline/structure.py:159-241` (`extrair_metadados` para cabeçalho)

---

## (b) Algoritmo para identificar cada bloco por código (sem LLM)

### 1. Cabeçalhos conhecidos do folheto (ordem fixa do rito)

O array `_CABEÇALHOS_NUMERADOS` em `secao.py:43-66` já mapeia os títulos numerados para IDs de seção canônicos. A FASE 2 usa **exatamente essa lista** como fonte de verdade da ordem litúrgica:

```
1. Canto de Entrada              → canto_entrada
2. Saudação / Antífona da Entrada → saudacao / antifona_entrada
3. Ato Penitencial               → ato_penitencial
4. Hino de Louvor / Glória       → hino_louvor
5. Coleta                        → coleta
6. Primeira Leitura              → primeira_leitura
7. Salmo Responsorial            → salmo
8. Segunda Leitura (quando houver) → segunda_leitura
9. Aclamação ao Evangelho        → aclamacao
10. Evangelho                    → evangelho
11. Homilia (divisor, sem bloco)
12. Profissão de Fé (Creio)      → creio
13. Oração dos Fiéis             → preces
14. Canto das Ofertas            → canto_ofertorio
15. Convite à Oração             → convite_oracao
16. Sobre as Oferendas           → sobre_ofertas
17. Oração Eucarística           → oracao_eucaristica
18. Rito da Comunhão             → rito_comunhao
19. Canto de Comunhão            → canto_comunhao
20. Depois da Comunhão           → depois_comunhao
21. Vivência                     → vivencia
22. Bênção Final                 → bencao_final
23. Canto Final                  → canto_final
```

**Divisores/antífonas não numerados** (linha inteira exata) em `secao.py:69-81`:
- "Ritos Iniciais", "Liturgia da Palavra", "Liturgia Eucarística", "Ritos Finais"
- "Antífona da Entrada", "Antífona da Comunhão", "Antífona Mariana"

### 2. Tipos de bloco e como preencher

| Tipo de bloco | Seção(es) de origem | Campos preenchidos do PDF |
|---------------|---------------------|---------------------------|
| `leitura` (1ª/2ª) | `primeira_leitura`, `segunda_leitura` | `introducao` (1ª linha sem número), `versiculos` (numerados), `conclusao` ("Palavra do Senhor"), `resposta` ("Graças a Deus"), `referencia` (regex do cabeçalho) |
| `salmo` / `salmo_responsorial` | `salmo` | `refrao` (linha "REFRÃO: ..."), `estrofes` (linhas numeradas 1., 2., 3...), `referencia` (regex do cabeçalho) |
| `aclamacao` | `aclamacao` | `refrao` = ["Aleluia"], `versiculo` (corpo da seção) |
| `oracao` (Creio) | `creio` | `texto` (corpo da seção) |
| `oracao` / `preces` (Oração dos Fiéis) | `preces` | `turnos` (L/T alternados, extraídos por `_separar_preces_numeradas` em `structure.py:985-999`) |
| `canto` | `canto_entrada`, `canto_ofertorio`, `canto_comunhao`, `canto_final` | `refrao`, `estrofes` (mesmo parser do salmo) |
| `antifona` | `antifona_entrada`, `antifona_comunhao`, `antifona_mariana` | `texto`, `referencia` (se houver no PDF) |
| `dialogo` | `saudacao`, `ato_penitencial`, `vivencia` | `turnos` (P/T/L/V/R) |

### 3. Algoritmo de identificação (pseudo-código)

```python
def identificar_blocos_por_codigo(texto_limpo: str) -> list[Bloco]:
    # 1. Divide em seções pelos cabeçalhos do folheto (já existe)
    secoes = dividir_em_secoes(texto_limpo)  # → list[Sessao(secao, titulo, texto, corpo, inicio, fim)]
    
    # 2. Ordem canônica do rito (fixa, derivada de _CABEÇALHOS_NUMERADOS)
    ORDEM_RITO = [
        "canto_entrada", "saudacao", "ato_penitencial", "hino_louvor", "coleta",
        "primeira_leitura", "salmo", "segunda_leitura", "aclamacao", "evangelho",
        "creio", "preces", "canto_ofertorio", "convite_oracao", "sobre_ofertas",
        "oracao_eucaristica", "rito_comunhao", "canto_comunhao", "depois_comunhao",
        "vivencia", "bencao_final", "canto_final",
    ]
    # Antífonas são anexadas ao canto correspondente (não são blocos navegáveis separados)
    
    # 3. Para cada seção na ordem do rito, se existir no PDF → cria bloco
    blocos = []
    ordem = 0
    for secao_id in ORDEM_RITO:
        sessao = next((s for s in secoes if s.secao == secao_id), None)
        if sessao is None:
            continue  # seção não existe neste folheto (ex.: 2ª Leitura em dia de semana)
        
        ordem += 1
        tipo = _mapear_secao_para_tipo(secao_id)
        bloco = _construir_bloco_do_pdf(ordem, secao_id, tipo, sessao, texto_limpo)
        blocos.append(bloco)
    
    # 4. Anexar antífonas aos cantos correspondentes (busca por nome, não posição)
    _anexar_antifonas_aos_cantos(blocos, secoes)
    
    # 5. Divisores de seção (Ritos Iniciais, Liturgia da Palavra, etc.) → blocos tipo "secao"
    for s in secoes:
        if s.secao.startswith("divisor_") or s.secao.startswith("antifona_"):
            continue  # já tratado ou anexado
    
    return blocos
```

### 4. Seção desconhecida (não está na lista de cabeçalhos)

- **Regra:** Registrar em log/observação com `secao_desconhecida: true`, título original e trecho do texto.
- **Ação:** Não cria bloco navegável, não derruba a rodada, não chama LLM.
- **Implementação:** Em `dividir_em_secoes()`, qualquer linha que não casa com `_CABEÇALHOS_NUMERADOS` nem `_DIVISORES_EXATOS` não vira limite de seção; fica no corpo da seção anterior. Se uma linha isolada não classificada aparecer entre seções conhecidas, é logada e ignorada.

---

## (c) GABARITO

### 1. Missas publicadas como `concluido` (fonte: `docs/fase2-gabarito-bruto.txt`)

| ID | Data | PDF esperado (versão Celular) | Local proposto do PDF |
|----|------|-------------------------------|------------------------|
| 71 | 2026-09-06 | `missa_2026-09-06.pdf` | `backend/tests/fixtures/folhetos/` |
| 72 | 2026-09-13 | `missa_2026-09-13.pdf` | `backend/tests/fixtures/folhetos/` |
| 73 | 2026-09-20 | `missa_2026-09-20.pdf` | `backend/tests/fixtures/folhetos/` |
| 74 | 2026-09-27 | `missa_2026-09-27.pdf` | `backend/tests/fixtures/folhetos/` |
| 75 | 2026-10-04 | `missa_2026-10-04.pdf` | `backend/tests/fixtures/folhetos/` |
| 76 | 2026-10-11 | `missa_2026-10-11.pdf` | `backend/tests/fixtures/folhetos/` |
| 77 | 2026-10-12 | `missa_2026-10-12.pdf` | `backend/tests/fixtures/folhetos/` |
| 78 | 2026-10-18 | `missa_2026-10-18.pdf` | `backend/tests/fixtures/folhetos/` |
| 79 | 2026-10-25 | `missa_2026-10-25.pdf` | `backend/tests/fixtures/folhetos/` |
| 82 | 2026-11-15 | `missa_2026-11-15.pdf` | `backend/tests/fixtures/folhetos/` |
| 83 | 2026-11-29 | `missa_2026-11-29.pdf` | `backend/tests/fixtures/folhetos/` |

**Nota:** Os PDFs **ainda não estão guardados localmente** nessas pastas. O plano propõe `backend/tests/fixtures/folhetos/` como local padrão (já existe e contém `08-12-2026-celular.pdf` e `13-12-2026-celular.pdf` da TAREFA 37). Alternativa: `docs/fase2-gabarito-pdfs/`. A escolha final será confirmada na TAREFA 39 (execução).

### 2. BLOCOS OBRIGATÓRIOS (devem estar presentes e idênticos ao PDF)

| Bloco obrigatório | Condição de existência |
|-------------------|------------------------|
| 1ª Leitura | Sempre |
| Salmo Responsorial | Sempre |
| 2ª Leitura | Apenas quando houver no folheto (domingos/solenidades; dias de semana não têm) |
| Evangelho | Sempre |
| Profissão de Fé (Creio) | Domingos e solenidades |
| Oração dos Fiéis | Sempre |

**Blocos NÃO obrigatórios** (não contam para a meta): Canto de Entrada, Ato Penitencial, Glória, Coleta, Aclamação, Canto das Ofertas, Oração Eucarística, Rito da Comunhão, Canto de Comunhão, Vivência, Bênção Final, Canto Final, antífonas, divisores de seção.

### 3. O que conta como IDÊNTICO

Duas strings são **idênticas** se, após:
1. Aplicar a **des-hifenização** (`clean.limpar()` — junta quebras de linha com hífen, remove soft-hyphen),
2. **Normalizar espaços e quebras de linha** (colapsar `\s+` → espaço único, `strip()` nas bordas),
3. **Remover marcadores de página** (`\f` injetado pelo extrator),

...as strings forem **byte-a-byte iguais** (pontuação, acentos, letras, números devem bater exatamente).

**Exemplo:**  
PDF: `"Rastejarás sobre o ventre"` (após des-hifenização)  
Montagem: `"Rastejarás sobre o ventre"` → **IDÊNTICO**  
Montagem: `"Rastejaras sobre o ventre"` (sem acento) → **NÃO IDÊNTICO**  
Montagem: `"Rastejarás sobre o ventre."` (ponto final extra) → **NÃO IDÊNTICO**

### 4. Medida: % de blocos obrigatórios idênticos

Para cada missa do gabarito:
```
%_idênticos = (blocos_obrigatórios_idênticos / total_blocos_obrigatórios_na_missa) * 100
```

**Linha de base (F0, 27/11):** 41%  
**Meta para ligar em produção:** **100% dos blocos obrigatórios em pelo menos 8 missas** das 11 do gabarito.  
Se houver menos de 8 concluídas no momento da medição, usa todas as concluídas e completa com as próximas que forem publicadas.

### 5. Regra de divergência entre FASE 2 e gabarito (sem conferência humana)

O gabarito veio do LLM (FASE 1) e **pode ter erros**. A decisão é **por código contra o PDF**:

- Se a FASE 2 bate com o PDF (textos idênticos após normalização) e o gabarito **não** bate → **o erro é do gabarito** e **não conta contra a meta**.
- Se a FASE 2 **não** bate com o PDF → conta como falha da FASE 2.
- Comparação automatizada: para cada bloco obrigatório, extrai o trecho exato do PDF (via `secao.texto_da_secao()` ou `secao.corpo_da_secao()`) e compara com a saída da FASE 2.

---

## (d) Forma de ligar com segurança (rollout)

1. **Fase de sombra (shadow mode):**  
   - A FASE 2 roda **em paralelo** com a montagem atual (LLM + conferência) em cada execução do pipeline.  
   - A FASE 2 **não publica**; só compara sua saída com o PDF e registra métricas (blocos idênticos, divergências, % por missa).  
   - A montagem atual continua sendo a que vai para o banco e para o fiel.

2. **Critério de troca:**  
   - Quando a FASE 2 atingir a meta (100% blocos obrigatórios em ≥ 8 missas do gabarito) **em 3 domingos consecutivos** (ou 3 execuções consecutivas do pipeline cobrindo o gabarito), a troca é autorizada.

3. **Troca (cutover):**  
   - Deploy da versão com FASE 2 como caminho principal.  
   - A montagem atual (LLM) fica mantida como **reserva (fallback)** por **2 domingos** (14 dias).  
   - Se a FASE 2 falhar (exceção, PDF não baixado, etc.), o fallback assume automaticamente.

4. **Pós-troca:**  
   - Após 2 domingos sem incidentes, o código de fallback (LLM) é removido.  
   - Nenhuma chamada de LLM permanece na montagem, conferência nem publicação.

---

## (e) Etapas em tarefas curtas (uma entrega por tarefa, cada uma com "PRONTA QUANDO")

| Tarefa | Entrega | PRONTA QUANDO |
|--------|---------|---------------|
| **TAREFA 39** — Preparar gabarito local | Baixar/copiar os 11 PDFs Celular das missas concluídas para `backend/tests/fixtures/folhetos/` (nomes: `missa_YYYY-MM-DD.pdf`). Criar script `scripts/preparar_gabarito_fase2.py` que extrai os blocos obrigatórios de cada PDF (via `secao.py`) e grava `docs/fase2-gabarito.json` com a estrutura esperada. | `docs/fase2-gabarito.json` existe com 11 entradas; cada entrada tem `data`, `blocos_obrigatorios` (dict: `primeira_leitura` → texto exato, `salmo` → {refrao, estrofes}, `segunda_leitura` → texto ou `null`, `evangelho` → texto, `creio` → texto ou `null`, `preces` → texto). |
| **TAREFA 40** — Identificação de blocos por código (núcleo) | Implementar `backend/app/pipeline/fase2_identificar.py` com `identificar_blocos_por_codigo(texto_limpo)` conforme seção (b). Não usa LLM. Reutiliza `secao.dividir_em_secoes`, `secao.corpo_da_secao`, parsers de `structure.py` (`_parse_refrao_estrofes`, `_extrair_versiculos`, `_separar_preces_numeradas`). | Teste offline com os 2 PDFs da TAREFA 37 (`08-12-2026-celular.pdf`, `13-12-2026-celular.pdf`) produz blocos idênticos aos da FASE 1 (verificador determinístico = 0 divergências). |
| **TAREFA 41** — Montagem completa FASE 2 (end-to-end) | Implementar `backend/app/pipeline/fase2_montagem.py` com `montar_fase2(pdf_bytes, data_hint)` que: (1) extrai + limpa PDF, (2) identifica blocos por código (TAREFA 40), (3) preenche cabeçalho por código (`structure.extrair_metadados`), (4) roda verificador determinístico (`verificador_lexical` + `auditor_missa.conferir_cobertura_liturgica`), (5) decide publicar se `divergencias_restantes == []`. Integra no pipeline como caminho alternativo (shadow mode). | Em shadow mode, roda nas 11 missas do gabarito e registra métricas em `logs/fase2_shadow.log` (uma linha por missa: `data, %_obrigatorios, blocos_ok, blocos_total`). |
| **TAREFA 42** — Comparador automático contra gabarito | Implementar `scripts/comparar_fase2_gabarito.py` que: (1) lê `docs/fase2-gabarito.json`, (2) roda FASE 2 em cada PDF, (3) compara bloco a bloco obrigatório contra o PDF (não contra o gabarito LLM), (4) aplica regra "erro do gabarito não conta", (5) emite relatório `relatorios/fase2_gabarito_YYYY-MM-DD.md` com % por missa e total. | Relatório mostra % de blocos obrigatórios idênticos por missa e acumulado. Meta visível: ≥ 8 missas com 100%. |
| **TAREFA 43** — Shadow mode em produção (3 domingos) | Deploy da versão com shadow mode ativo (`FASE2_SHADOW=1` no `.env` da VPS). Pipeline roda FASE 2 em paralelo, só loga. Após 3 domingos, `consulta-producao.sh` + logs confirmam meta atingida consistentemente. | `deploy/status.sh` mostra versão com shadow; logs de 3 domingos mostram meta ≥ 8/11 missas com 100% blocos obrigatórios. |
| **TAREFA 44** — Cutover (troca para FASE 2 principal) | Deploy da versão com FASE 2 como caminho principal (`FASE2_SHADOW=0`, `FASE2_ATIVO=1`). Mantém código LLM como fallback (guarda `USE_LLM_FALLBACK=1`). Monitora 2 domingos. | Health check 200; 2 domingos consecutivos com missas publicadas como `concluido` via FASE 2 (verificado em `consulta-producao.sh sql`). |
| **TAREFA 45** — Remoção do fallback LLM | Apagar código de montagem/conferência LLM (`montagem_convergente.py`, `structure_llm.py`, `publicacao_convergente.py` — mantendo só o que a FASE 2 usa). Remover variáveis de ambiente de modelos. Atualizar `requirements.txt` (remover clientes LLM se não usados elsewhere). | `grep -r "anthropic\|gemini\|openrouter" backend/app/pipeline/` → 0 resultados (exceto comentários). Suíte de testes passa. Deploy final. |

---

## Riscos e pontos que exigem confirmação do usuário

1. **Local dos PDFs do gabarito:** Confirmar se `backend/tests/fixtures/folhetos/` ou `docs/fase2-gabarito-pdfs/`. Afeta TAREFA 39.
2. **Nomes dos PDFs:** Padrão `missa_YYYY-MM-DD.pdf` ou manter nomenclatura atual (`DD-MM-YYYY-celular.pdf`)? Afeta script de preparação.
3. **Critério "3 domingos consecutivos" na TAREFA 43:** Aceitável ou prefere "3 execuções consecutivas do pipeline cobrindo o gabarito"?
4. **Remoção total de clientes LLM na TAREFA 45:** Confirmar se `custo_llm_service`, `monitor_llm`, `alerta_folheto_faltando` (que usa `monitor_llm`) devem ficar — eles servem para outros fins (custos, alertas de gasto) e não para montagem.
5. **Métrica de "bloco idêntico" para Salmo:** O gabarito LLM pode ter `refrao` e `estrofes` separados; a FASE 2 extrai do PDF. Confirmar que a comparação é campo a campo (refrao vs refrao, estrofes vs estrofes) após normalização, não string única.

---

**Fim do documento.**  
Este plano será revisado pelo CRÍTICO (item 3 da TAREFA 38) antes de qualquer implementação.
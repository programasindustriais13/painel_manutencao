# 🧠 SPEC — SIMPLIFICAÇÃO DA TELA DE DETALHES DAS PRENSAS

---

## 📌 1. CONTEXTO

- **URL(s) envolvidas:** `/producao/maquinas/<id>/` (name: `production:machine_detail`)
- **Contexto(s):** Módulo de Produção — Visão Detalhada de Prensa e Cavidades, Histórico de Paradas e Histórico Unificado de Intervenções.
- **Perfil(s) afetados:** Líder de Produção, Operador, Manutenção, Matrizaria.

---

## ❗ 2. PROBLEMA ATUAL

1. **Excesso de poluição visual e baixa usabilidade:**
   - A seção "Linha do Tempo Operacional" exibe uma barra gráfica horizontal de segmentação por segundo/minuto que gera ruído visual desnecessário para o líder no chão de fábrica. No entanto, os pequenos cards de resumo de tempo ("Tempo Produzindo", "Tempo Parado", "Sem Comunicação", "Ciclos de Produção", "Quantidade de Paradas", "Duração Média Parada") são indicadores operacionais cruciais que devem ser mantidos.
   - A seção "Anomalias de Parâmetros de Processo" ocupa espaço significativo e agrega informações de diagnóstico de engenharia que não pertencem ao fluxo primário de supervisão da prensa.
2. **Filtro de período inicial inadequado:**
   - Ao acessar a tela de detalhes de uma prensa sem especificar parâmetros GET, o sistema aplica como padrão os "Últimos 7 dias", gerando consultas longas e não alinhadas com a rotina imediata de supervisão do turno atual.
   - Os filtros rápidos não oferecem atalhos para "Turno atual", "Turno anterior" e "Ontem", dificultando a alternância entre os turnos de trabalho dos líderes.
3. **Falta de paginação no Histórico Unificado de Intervenções:**
   - O "Histórico Unificado de Intervenções no Equipamento" (mescla de Ordens de Manutenção e Serviços de Matrizaria) não possui paginação, crescendo indefinidamente e sem controle de navegação por página.
   - Não há independência entre a paginação do "Histórico de Eventos de Parada" e a tabela de intervenções unificadas, correndo o risco de uma navegação sobrescrever a outra ou perder filtros de período.

---

## 🎯 3. OBJETIVO

1. **Remover a visualização gráfica da Linha do Tempo Operacional**, preservando rigorosamente os pequenos cards com os 6 indicadores e totais resumidos do período ("Tempo Produzindo", "Tempo Parado", "Sem Comunicação", "Ciclos de Produção", "Quantidade de Paradas" e "Duração Média Parada").
2. **Remover a seção de "Anomalias de Parâmetros de Processo" da interface** de `/producao/maquinas/<id>/`, otimizando o contexto e o desempenho da consulta sem apagar modelos, rotinas de coleta ou regras de negócio do sistema.
3. **Reorganizar os Filtros Rápidos por Período**:
   - Oferecer atalhos intuitivos: `Turno atual` (padrão obrigatório), `Turno anterior`, `Hoje`, `Ontem`, `Últimos 7 dias` e `Período personalizado` (com data/hora inicial e final).
   - Ao carregar sem parâmetros GET, carregar compulsoriamente os dados do **TURNO ATUAL**, respeitando a configuração centralizada (`ProductionShift`), timezone local do Django e a correta travessia da meia-noite (ex.: acesso às 02:00 pertence ao turno iniciado às 18:00 da véspera).
   - Destacar visualmente o botão do filtro ativo e manter filtros personalizados e intervalos válidos.
4. **Implementar Paginação Independente no Histórico Unificado de Intervenções**:
   - 10 intervenções por página, ordenadas cronologicamente de forma estável (mais recente primeiro).
   - Paginação independente do Histórico de Paradas através de parâmetros GET distintos (`page_paradas` e `page_intervencoes`, com compatibilidade retroativa para `page`).
   - Ambas as tabelas e indicadores devem respeitar o período filtrado, sem calcular totais apenas com os 10 registros visíveis na página.

---

## 🧩 4. ESCOPO DA ALTERAÇÃO

### Arquivos modificados:
- `production/views.py`: Recepção e repasse dos parâmetros de período (`periodo`, `inicio`, `fim`, `page_paradas`, `page_intervencoes`), integração das paginações independentes e alimentação do contexto.
- `production/services.py`:
  - `get_active_shift` e nova função auxiliar `get_previous_shift`: cálculo exato do turno anterior baseado na configuração centralizada de `ProductionShift`.
  - `ProductionStateService.get_machine_detail`: ajuste do período padrão para `turno_atual`, implementação dos filtros `turno_atual`, `turno_anterior`, `hoje`, `ontem`, `7d` e `custom`; remoção de consultas desnecessárias de anomalias para a view; preservação de todos os cálculos de KPIs e totais do período.
- `matrizaria/services.py`:
  - `MatrizariaService.get_unified_press_timeline`: adição dos parâmetros opcionais `start_dt` e `end_dt` para filtrar intervenções de Matrizaria e Manutenção pelo período selecionado com ordenação estável.
- `production/templates/production/machine_detail.html`:
  - Remoção da barra gráfica e legendas da Linha do Tempo Operacional, mantendo os cards de resumo de indicadores do período em bloco responsivo e limpo.
  - Remoção da seção de Anomalias de Parâmetros de Processo.
  - Reorganização da barra de filtros rápidos com botões (Turno Atual, Turno Anterior, Hoje, Ontem, 7 Dias) e campos de data/hora início e fim.
  - Paginação do Histórico Unificado de Intervenções com controle independente (10 itens por página).
- `production/tests.py`: Atualização dos testes existentes e criação de novos testes cobrindo turnos, paginação independente e integridade dos indicadores.

---

## 🚫 5. FORA DE ESCOPO

- Não alterar a tela principal `/producao/`.
- Não alterar PCP, Metas, Matrizaria externa, Bladders, Catálogo de Matrizes, Contadores SCADA ou Coletor de dados.
- Não alterar cálculos históricos de produção ou fluxos de manutenção.
- Não alterar permissões existentes nem decorators de acesso.
- Não criar migrations nem alterar tabelas do banco de dados (zero migrations necessárias).
- Não executar deploy, commit ou push.

---

## 🔐 6. REGRAS OBRIGATÓRIAS (CONSTITUTION)

- ❌ Não criar múltiplos ambientes (.venv adicionais).
- ❌ Não duplicar projeto ou apps.
- ❌ Não duplicar cadastros de turnos (reutilizar `ProductionShift`).
- ✅ Usar timezone local do Django com suporte à virada da meia-noite.
- ✅ Compatibilidade garantida com SQLite (dev) e MySQL (prod).
- ✅ Usar Django ORM com `.select_related()` / `.prefetch_related()` para evitar N+1.
- ❌ Não calcular totais de KPIs limitando-se aos 10 registros da página visível.

---

## ⚙️ 7. REGRAS DE NEGÓCIO

1. **Turno Atual e Turno Anterior**:
   - O turno atual é obtido via `get_active_shift(now)`. Se os turnos cadastrados forem Turno A (06:00 às 18:00) e Turno B (18:00 às 06:00 do dia seguinte):
     - Se `now` for 07:45 do dia 24/11: Turno Atual é Turno A (24/11 06:00 às 24/11 18:00). O Turno Anterior é Turno B (23/11 18:00 às 24/11 06:00).
     - Se `now` for 02:00 do dia 24/11: Turno Atual é Turno B (23/11 18:00 às 24/11 06:00). O Turno Anterior é Turno A (23/11 06:00 às 23/11 18:00).
   - Caso `ProductionShift.objects.filter(ativo=True)` não possua turnos cadastrados no banco (ex.: ambiente de teste vazio), utilizar fallback determinístico (06:00-18:00 e 18:00-06:00).
2. **Padrão Obrigatório sem Parâmetros**:
   - Acesso a `/producao/maquinas/<id>/` sem parâmetros GET carrega automaticamente o `turno_atual`.
   - O botão "Turno Atual" recebe a classe visual de destaque ativo.
3. **Preservação de Indicadores e Totais**:
   - Os 6 cards operacionais resumidos (Tempo Produzindo, Tempo Parado, Sem Comunicação, Ciclos de Produção, Quantidade de Paradas, Duração Média de Parada) calculam os valores sobre **100% dos eventos do período filtrado**, jamais sobre os 10 itens paginados da página atual.
4. **Paginações Independentes**:
   - Paradas: parâmetro `page_paradas` (fallback para `page`).
   - Intervenções: parâmetro `page_intervencoes`.
   - Mudar de página em uma tabela preserva o estado da outra e mantém todos os filtros de período e origem ativos.
5. **Histórico Unificado com Período**:
   - Intervenções de Matrizaria e Manutenção respeitam o período filtrado através de interseção temporal segura, ordenadas de forma decrescente pela data mais recente e ID.

---

## 🧪 8. CRITÉRIOS DE ACEITAÇÃO

- [ ] Acessar `/producao/maquinas/<id>/` sem parâmetros carrega os dados do Turno Atual.
- [ ] O botão "Turno Atual" aparece destacado visualmente.
- [ ] Atalhos "Turno atual", "Turno anterior", "Hoje", "Ontem" e "Últimos 7 dias" funcionam e exibem seus intervalos nos campos de início e fim.
- [ ] Acesso noturno (atravessando meia-noite) calcula corretamente as datas do Turno Atual e Turno Anterior.
- [ ] A barra gráfica horizontal da Linha do Tempo Operacional não aparece mais na tela.
- [ ] Os pequenos cards com totais e indicadores de tempo (Produzindo, Parado, Sem Comunicação, Ciclos, Qtd Paradas, Média Parada) continuam sendo exibidos responsivamente.
- [ ] A seção "Anomalias de Parâmetros de Processo" não aparece mais na tela.
- [ ] O Histórico Unificado de Intervenções exibe até 10 registros por página, com controles de paginação (anterior, páginas, próxima).
- [ ] As paginações de Paradas e Intervenções são independentes (`page_paradas` e `page_intervencoes`).
- [ ] Os totais dos indicadores continuam considerando todos os eventos do período, e não apenas a página atual.
- [ ] `python manage.py check` retorna 0 erros.
- [ ] `python manage.py test` passa integralmente sem regressões.

---

## ⚠️ 9. RISCOS E MITIGAÇÕES

- **Risco:** Regressão em testes legados que verificavam a presença textual de "Linha do Tempo Operacional" ou "Anomalias de Parâmetros de Processo".
  - *Mitigação:* Atualizar os testes específicos em `production/tests.py` para validar a nova regra de negócio (assertNotContains) e criar novos testes para os novos requisitos.
- **Risco:** Quebra de paginação legada onde chamadas usavam `page=2`.
  - *Mitigação:* Manter fallback em `page_paradas = request.GET.get("page_paradas") or request.GET.get("page", "1")`.
- **Risco:** Consultas pesadas ou lentas ao paginar histórico mesclado em memória.
  - *Mitigação:* O filtro por máquina e período reduz o conjunto de intervenções a poucas dezenas de itens. As queries usam `select_related` e `prefetch_related` sem N+1.

---

## 🔍 10. PLANO DE IMPLEMENTAÇÃO (OBRIGATÓRIO)

1. **Arquiteto:** Mapeamento completo dos fluxos em `views.py`, `services.py`, `matrizaria/services.py` e template `machine_detail.html`.
2. **Backend:**
   - Adicionar função auxiliar `get_previous_shift` e suporte a fallback robusto.
   - Atualizar `ProductionStateService.get_machine_detail` para suportar `turno_atual`, `turno_anterior`, `ontem`, `hoje`, `7d`, `custom` com padrão `turno_atual`.
   - Adicionar filtro de período temporal em `MatrizariaService.get_unified_press_timeline`.
   - Implementar paginação em `historico_unificado` na view `machine_detail` com preservação mútua de parâmetros GET.
3. **Frontend (Template):**
   - Remover bloco gráfico da Linha do Tempo e exibir os 6 cards de KPIs em bloco limpo ("Indicadores Operacionais do Período").
   - Remover bloco de Anomalias de Parâmetros de Processo.
   - Atualizar barra de filtros rápidos e formulário de período.
   - Adicionar controles de paginação ao Histórico Unificado de Intervenções.
4. **QA:**
   - Executar suíte de testes de regressão e novos testes de turnos, virada de meia-noite e paginação independente.

---

## 🧪 11. TESTES MANUAIS

1. Acessar `/producao/maquinas/1/`:
   - Verificar se o Turno Atual está selecionado e se os cards de KPI refletem o turno em andamento.
2. Clicar em "Turno Anterior":
   - Verificar se as datas de início e fim no formulário mudam para o turno anterior.
3. Clicar em "Hoje", "Ontem", "Últimos 7 dias":
   - Validar se os filtros atualizam os períodos e indicadores.
4. Navegar na paginação de "Histórico de Eventos de Parada" (ex.: página 2):
   - Verificar que a página de intervenções não se perde.
5. Navegar na paginação de "Histórico Unificado de Intervenções":
   - Verificar que a página de paradas e os filtros de período são preservados.
6. Testar intervalo inválido (Início posterior ao Fim):
   - Confirmar mensagem amigável de erro sem quebrar a aplicação.

---

## 📂 12. EVIDÊNCIAS OBRIGATÓRIAS DO AGENTE

- Arquivos analisados e arquivos alterados documentados.
- Relatório de testes executados com resultados.
- Registro em `Instrucoes.txt`.

# Mini-SPEC — Correções operacionais Bladder (Nível 3)

## Objetivo

- Eliminar repetição das boas-vindas, permitir a conclusão de extrusão abaixo da meta, impedir entradas duplicadas e tornar atividade/máquina inequívocas no chão de fábrica.

## Impacto técnico identificado

- `maintenance/views.py` contém o roteamento comum pós-login e permanece sem alteração. `bladder/middleware.py` atualiza o atalho de sessão do Bladder a partir do registro persistente; `bladder/views.py` marca a visualização. A escala fica em `ConfiguracaoEscalaBladder` e `calcular_turma_do_dia`.
- `bladder/producao.py` salva a execução em `ApontamentoTurnoBladder` com chave única e libera manuseio pela quantidade real. A OP só encerra no fechamento do turno, com eventual saldo no ledger.
- `bladder/services.py` e `MovimentacaoEstoqueBladder` controlam saldo, idempotência e fila DR-201; entradas atuais só consultam chave opcional, sem janela nem chave na tela.
- Cards e formulários operacionais estão nos templates `operador_turno.html`, `producao_form.html` e `includes/modal_movimentacao_estoque.html`.

## Regras de negócio relevantes

- Ocorrência de turno = data de início operacional e turma calculada pela escala; madrugada pertence ao período iniciado na véspera se o horário configurado atravessar a meia-noite.
- Conclusão da execução de extrusão independe do percentual; o manuseio usa a quantidade efetiva e o fechamento da OP preserva o saldo planejado.
- Duplicidade recente de entrada compara produto, lote e quantidade no estoque único existente; o campo `destino` da entrada descreve a origem/entregador e não identifica outro estoque. O bloqueio vale entre operadores e dispositivos, sem unicidade permanente por lote.

## Riscos e decisões técnicas

- Guardar o último turno de boas-vindas por usuário no backend, com atualização transacional da linha do usuário, evita corrida entre logins; requer migração aditiva.
- Serializar entradas pela linha de `ProdutoBladder`, com escrita antes da consulta para funcionar também em SQLite; a chave única da movimentação protege reenvios fora da janela. Repetir erro transitório de lock na transação completa.
- Não criar uma OP nova para manuseio: a etapa pendente já é derivada do apontamento salvo e tem vínculo único quando executada. Mostrar essa distinção ao operador.
- `registrar_ou_atualizar_apontamento` e o fechamento legado também relacionam status da OP à meta; são fluxos de fechamento/ledger, sem a regra compartilhada que salva a execução de extrusão. Permanecem fora desta alteração.
- Preservar enqueue/APPEND/reconciliação da DR-201 sem mudança; bloqueio ocorre antes de saldo e fila.

## Plano de implementação

1. Adicionar controle persistente por usuário/turno e usá-lo apenas no desvio de boas-vindas Bladder.
2. Garantir a conclusão da extrusão e a liberação rastreável do manuseio; corrigir mensagens e confirmação abaixo da meta.
3. Centralizar a proteção de entradas no serviço, enviar chave estável por formulário e proteger o botão.
4. Reorganizar identificação dos cards e formulários, testar fluxos e registrar operação.

## Critérios de aceitação e validação

- [x] Primeiro login por usuário/ocorrência, inclusive outro dispositivo e virada de data.
- [x] 76/80, 80/80 e 84/80 concluem execução, mantêm meta e liberam um manuseio pela quantidade real.
- [x] Entrada repetida não altera saldo/fila; entradas diferentes ou após 60 s são válidas; mesma chave nunca duplica.
- [x] Cards e formulários exibem atividade, máquina, modelo e estado; conferidos por HTML de resposta. Inspeção visual móvel ainda pendente.
- [x] `check`, 378 testes Bladder e migração em banco de teste passaram.
- [x] Suíte completa executada: 907 testes; 3 falhas e 1 erro em Produção/PCP, reproduzidos ou isolados sem alteração fora do escopo.
- [ ] Validar a concorrência em MySQL isolado e a aparência em celular/tablet antes da liberação operacional.

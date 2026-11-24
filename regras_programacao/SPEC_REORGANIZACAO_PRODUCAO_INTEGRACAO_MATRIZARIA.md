# SPEC — Reorganização da Produção e integração segura com a Matrizaria

## 1. Contexto e diagnóstico

URLs: `/producao/`, `/producao/metas/`, `/producao/pcp/`, abertura e edição de solicitações em `/matrizaria/`. Perfis: liderança de Produção, operadores e Matrizaria.

O banco local contém prensas BOM 01 a 15; o escopo físico desta entrega é 01 a 12. Antes do levantamento, apenas 2 configurações de Produção e 4 cavidades estavam cadastradas; a migration 0027 completou 12 configurações e 32 cavidades. A estrutura `ProductionMachineConfig`/`ProductionCavityConfig` guarda os XIDs; `ProductionShiftAccumulated` guarda os contadores do turno. `ProductionCavityMatrixHistory` é alimentado pelo SCADA. O usuário esclareceu que `SolicitacaoServicoMatrizaria.matriz_fisica` identifica o exemplar que será instalado em uma troca; o técnico pode atualizar esse campo antes da conferência. `meta_producao_manual` é diária, enquanto PCP tem metas próprias por turno.

## 2. Objetivo

Identificar a cavidade na O.S. de troca, permitir ao líder registrar a matriz local com auditoria, apresentar cards simples das prensas e editar a meta do turno, sem alterar o fluxo técnico da Matrizaria ou o histórico consolidado. Incorporar ao banco local os XIDs levantados e permitir preencher os restantes pelo Admin.

## 3. Escopo

- Acrescentar `TipoServicoMatrizaria.exige_cavidade` e `SolicitacaoServicoMatrizaria.cavidade` opcional por migration aditiva. Configurar o tipo existente TROCA DE MATRIZ; não criar outro tipo.
- Validar na abertura e edição: cavidade obrigatória quando o tipo exige, e cavidade sempre pertencente à prensa. Solicitações antigas sem cavidade permanecem válidas e podem ser concluídas.
- Mostrar cavidades filtradas pela prensa no formulário, com validação repetida no backend. Mostrar cavidade em detalhes e relatórios pertinentes.
- Criar fonte local auditável para instalação vigente, com catálogo, exemplar físico quando conhecido, origem, referência da O.S., justificativa, autor, horário e proteção contra atualização do SCADA. Na aprovação da O.S. de troca, aplicar o exemplar final informado na solicitação à cavidade correspondente. Manter os snapshots antigos de ciclos e Bladder.
- Criar meta manual para data, turno e cavidade, com precedência clara sobre meta PCP do card e sem modificar planejamento histórico. Se não houver meta positiva, exibir “Não definida”.
- Simplificar `/producao/` e ocultar links PCP/metas; suas URLs, dados e permissões seguem existentes.
- Incorporar por migration de dados os 84 XIDs levantados na planilha temporária, criando configurações para 12 prensas e 32 cavidades. Preservar valores já cadastrados no Admin e manter os quatro XIDs desconhecidos da prensa 03 vazios. Remover a planilha e ignorar futuras cópias no Git.

## 4. Regras e limites

Somente líderes autorizados podem corrigir matriz e meta, por POST/CSRF e transação. Mudança sem efeito não gera evento. Uma cavidade tem no máximo uma instalação local vigente. Campo vazio do SCADA não implica retirada, e SCADA não fecha correção local. Histórico legado segue preservado. A instalação automática ocorre somente após a conferência aprovada de um tipo que exige cavidade, com cavidade ligada à prensa e matriz física com modelo válido. Solicitações antigas ou incompletas continuam concluíveis sem atualizar a Produção. A transição de estado e o evento de instalação devem ser atômicos; reprocessar a mesma O.S. não duplica evento nem reverte correção posterior. Não criar etapa adicional de aprovação, alterar concorrência, estados, retrabalho ou processo de conferência. Não criar XIDs fictícios, fazer deploy ou escrever no SCADA.

## 5. Plano incremental

1. Migration aditiva e formulário/serviço da Matrizaria; manter compatibilidade de assinaturas existentes.
2. Fonte local, serviço e rotas de correção manual, sem alterar contagem e snapshots históricos SCADA. Acrescentar ao registro local o exemplar físico e à auditoria uma referência única da O.S.; ligar a aprovação existente da Matrizaria ao serviço local.
3. Meta por turno, resolução de precedência no card e interface de edição rápida.
4. Cards de 12 prensas do escopo, com representação informativa das cavidades ainda sem configuração e comunicação indisponível explícita; esconder seções globais da tela inicial e links de navegação. Manter o serviço de estado genérico para usos históricos; filtrar os cards somente na view inicial.
5. Usar Excel apenas no levantamento inicial. Registrar 84 XIDs por migration idempotente, preservar campos não vazios, remover a planilha e manter o Admin para os quatro XIDs pendentes.
6. Atualizar `Instrucoes.txt`; preparar testes relevantes. Por pedido explícito do usuário, não executar testes nem `manage.py check` nesta entrega.

## 6. Critérios de aceitação e validação manual

- Troca exige cavidade da prensa; outros serviços não exigem, mas rejeitam vínculo errado. O.S. legada sem cavidade continua acessível e concluível.
- Conferência aprovada de troca com cavidade e exemplar válidos atualiza somente a cavidade indicada, registra modelo, exemplar, conferente, horário e O.S.; rejeição, outro tipo e registros incompletos não atualizam a Produção.
- Correção manual mostra modelo legível, responsável e motivo; reprocessar a O.S. ou o SCADA não altera indevidamente a matriz local nem duplica evento.
- As 12 prensas e 32 cavidades físicas aparecem conforme mapeamento; pontos sem XID indicam falta de configuração.
- Produção, parada e Bladder continuam coletados; metas de turno e PCP não são apagadas; ausência de meta não mostra 0%.
- Banco local tem 12 configurações de prensa, 32 cavidades e 84 XIDs transcritos. Quatro campos da prensa 03 continuam vazios para cadastro no Admin.
- PCP/metas seguem acessíveis pelas URLs existentes aos perfis autorizados.

## 7. Riscos e pendências

A engenharia ainda precisa fornecer os XIDs de status geral, motivo de parada geral e motivo de parada das cavidades 05/06 da prensa 03. A migration usa a prensa, a ordem e o número final do nome da cavidade para evitar associação incorreta; divergências interrompem a transação. O acumulado de produção usa data civil do coletor; para turnos que cruzam a meia-noite, a soma visual do turno ainda segue esse comportamento legado e requer reconciliação futura.

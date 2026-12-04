# Mini-SPEC — Banda de Rodagem 2: relatório e ocorrências

## Objetivo

- Disponibilizar histórico auditável de produção, qualidade e alertas da Banda de Rodagem 2 na Central de Relatórios, com exportação Excel e investigação.

## Impacto técnico identificado

- `production`: configuração, catálogo BRE, ciclos e eventos locais, leitura histórica SCADA, coletor incremental, relatório, Excel e permissões.
- `whatsapp_service`: fila compartilhada, limitação global no despacho e rastreamento de mensagens; preservar os demais emissores.
- Banco `scada` exclusivamente SELECT; persistência somente em `default`. Migração aditiva e seed idempotente.

## Regras de negócio relevantes

- Rolo completo: reset explícito para zero após última metragem estritamente maior que 100 m; não inferir reset por redução ambígua.
- Produção efetiva é estimativa por velocidade, avanço de metragem e frescor das leituras; rolos validados têm indicador próprio.
- Modelo 28 sem associação. Código 15 = TESTE A; manter snapshot do nome no ciclo.
- Alertas: somente bordas 0→1 registradas no SCADA, com checkpoint e chave de origem únicos. Evento PLC imutável; investigação em registro separado.
- Envio real inicia desabilitado, requer destinatário configurado e homologação. HTTP 202 significa fila, não entrega.
- Somente parada prolongada e possível não conformidade geram WhatsApp. Cada alerta seleciona vários grupos e números ativos no Admin, de forma independente; as escolhas antigas são migradas.

## Riscos e decisões técnicas

- Histórico incompleto e valores mantidos após perda de comunicação podem criar rolos ou alertas falsos: limitar validade temporal e registrar ciclos indeterminados.
- Consultas históricas têm janela máxima e limite explícito de registros; nunca truncar exportação em silêncio.
- Usar `ProductionShift` para o turno, incluindo virada da meia-noite.
- Não adotar faixa de pH, tolerância de espessura, escala do sensor ou destinatário presumidos. Unidade de espessura aguarda validação SCADA.
- Fila Node é o único ponto de despacho do número; idempotência da solicitação e status rastreável são necessários para alertas.
- Reutilizar o cadastro local de destinatários individuais, validar DDD/número antes de habilitar envios e registrar o destino efetivo da ocorrência sem perder o histórico de grupos.

## Ajuste de destinos múltiplos no Admin

- Criar uma rota de alerta para cada um dos dois BITs, com listas de números e grupos no Django Admin; retirar destinatários e habilitação da página de parâmetros SCADA.
- Migrar as escolhas legadas para as rotas e as tentativas legadas para entregas individuais, sem reenviar ocorrências já solicitadas.
- Cada destino recebe um `message_id` próprio, status e tentativas próprios. A ocorrência mostra o resumo; a prévia nunca envia nem persiste.
- Congelar a lista de destinos da ocorrência antes do primeiro envio. Alterações posteriores na rota valem apenas para novas ocorrências; desabilitar a rota impede novos envios e preserva a reconciliação das solicitações já aceitas.
- Validar Admin, destinos múltiplos, deduplicação, falhas parciais, compatibilidade histórica e exclusão dos demais tipos de ocorrência.

## Plano de implementação

1. Criar migração aditiva de catálogo, configuração, checkpoint, ciclo, ocorrência e investigação; semear XIDs e BRE sem sobrescrever personalizações.
2. Construir processamento incremental e leitura histórica com cálculo não amostrado; integrar ao coletor sob bloqueio já existente.
3. Criar telas, filtros, gráficos e exportação, com autorização no backend.
4. Integrar solicitações de alerta à fila global, com dry-run e despacho desabilitado por padrão.
5. Testar regras de borda, rolo, catálogo, permissões e regressões; documentar homologação e rollback.

## Critérios de aceitação e validação

- [x] Rolos e métricas usam os dados completos, respeitando reset explícito e filtros.
- [x] Alertas não duplicam, persistem antes do envio e não tratam HTTP 202 como entregue.
- [x] O código da Banda consulta o SCADA somente para leitura; configuração restrita a superusuário.
- [x] Relatório e Excel mostram ausência de dados e limites não homologados sem aprovação fictícia.
- [x] Testes dirigidos Django e Node, `check` e verificação de migrações executados.
- [ ] Tipos, unidades e histórico reais dos 12 XIDs validados no SCADA do servidor; conexão local recusada (MySQL 1045).

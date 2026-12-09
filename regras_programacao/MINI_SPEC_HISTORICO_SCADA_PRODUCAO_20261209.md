# Mini-SPEC — totais históricos de produção pelo SCADA

## Objetivo

- Usar uma única regra de apuração para turno atual, turno anterior, hoje, ontem, 7 dias e intervalos personalizados, respeitando os horários mostrados.
- Recuperar totais anteriores ao rastreamento local por modelo sem atribuir modelos por suposição.

## Impacto técnico identificado

- Leitura somente leitura de `scada.pointvalues` para os XIDs de produção cadastrados nas cavidades.
- Painel compacto passa a usar totais por cavidade derivados da série histórica; incrementos locais continuam servindo à distribuição por modelo.
- Nenhuma escrita no SCADA ou migração de esquema.

## Regras de negócio relevantes

- Obter valor de referência anterior ao início e percorrer leituras ordenadas por `ts` e `id` até o fim exclusivo.
- Avanço normal soma a diferença; queda do contador soma o novo valor, considerando zeramento/reset. Não basta subtrair primeiro e último valor.
- Leituras nulas, fracionárias, negativas, ausência de referência, XID ausente ou falha de conexão tornam o total indisponível, sem substituição por acumulado diário.
- Períodos antes do rastreamento local ficam em “Modelo não informado”; a matriz atual não classifica produção antiga.

## Riscos e decisões técnicas

- Consultas por ponto e intervalo usam índice `(dataPointId, ts)`, limite de linhas e cache breve para evitar varredura pesada em cada atualização.
- O SCADA pode não ter retenção completa; não se informa total exato quando a série necessária estiver ausente.
- Reset sem leitura intermediária e falhas de aquisição podem ser impossíveis de detectar; comunicar essa limitação na entrega.
- O SCADA só é acessível no ambiente do servidor. Validar as regras localmente sem testes de banco e conferir a série real após a implantação no servidor.

## Plano de implementação

1. Isolar consulta histórica e cálculo dos deltas em serviço de leitura.
2. Integrar os totais ao painel para todos os filtros e reconciliar modelo conhecido com residual sem modelo.
3. Substituir avisos de granularidade antiga por aviso de indisponibilidade quando necessário.
4. Testar reset, múltiplos resets, limites do período, ausência de referência, filtros equivalentes e falha de conexão.

## Critérios de aceitação e validação

- [x] Filtros rápido e personalizado usam o mesmo serviço e o mesmo intervalo.
- [x] Zeramentos intermediários são contabilizados nos testes unitários sem banco.
- [x] Indisponibilidade do histórico não é exibida como zero.
- [x] Consultas usam somente leitura, índice por ponto/tempo, limite de linhas e cache.
- [ ] Validação real com SCADA no servidor após a implantação.

# Mini-SPEC — produção por matriz em cada incremento

## Objetivo

- Preservar a matriz identificada no momento de cada avanço do contador de produção, para separar trocas no mesmo turno.

## Impacto técnico identificado

- Coleta SCADA e banco `default`: novo cursor por cavidade e registro de incrementos com turno, contadores, quantidade, matriz e origem.
- O roteador de migrações precisa incluir explicitamente ambos os modelos como locais gerenciados.
- Painel de produção por modelo passa a somar os incrementos rastreados; o acumulado anterior continua servindo aos demais relatórios e ao histórico.
- A rota mantém o controle `lider_producao_required`.

## Regras de negócio relevantes

- Matriz local vigente prevalece sobre o código SCADA. Código 0 ou não cadastrado sem instalação local fica sem modelo identificado.
- Troca observada junto com avanço do contador: a quantidade entre leituras não é atribuída a nenhum dos dois modelos.
- Instalação posterior não altera incrementos já gravados.

## Riscos e decisões técnicas

- O primeiro contador lido é somente referência; não há como reconstruir sua produção anterior. No primeiro turno parcial, o residual do acumulado fica sem modelo identificado.
- Turnos totalmente acompanhados usam o início real do turno como chave; o acumulado antigo por data e turno não distingue todas as ocorrências noturnas.
- Dados anteriores à migração não contêm matriz por incremento e aparecem sem modelo no painel. Não haverá classificação retrospectiva por suposição.
- Um avanço e uma troca entre leituras, ou um avanço atravessando o limite do turno, não têm instante individual conhecido pelo SCADA; essa limitação será comunicada.

## Plano de implementação

1. Criar migração aditiva para cursor e incrementos.
2. Capturar deltas idempotentes e matriz vigente em transação no coletor.
3. Consolidar o painel por incrementos e marcar resíduos não rastreados.
4. Registrar consulta somente leitura no Admin e orientar a migração.

## Critérios de aceitação e validação

- [x] Incrementos posteriores a trocas não reclassificam incrementos anteriores.
- [x] Produção sem matriz permanece sem modelo após instalação/cadastro.
- [x] Registro novo não altera dados SCADA nem faz envio externo.
- [x] Aplicar migração aditiva no SQLite local de desenvolvimento e confirmar as duas tabelas no esquema.
- [ ] Validar leituras reais no banco local; a validação dos dados foi reservada ao usuário.
- [ ] Validar manualmente troca de matriz, contador zerado e virada de turno.

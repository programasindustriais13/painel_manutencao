# Banda de Rodagem 2 — configuração e homologação

## Instalação e ativação

1. Aplicar `python manage.py migrate` no banco `default`. As migrações `0028` a `0033` são aditivas; a `0029` cadastra 12 XIDs e 31 códigos BRE sem sobrescrever linhas existentes. A `0033` transfere os destinatários e envios anteriores para as novas tabelas. Não migrar o banco `scada`.
2. Reiniciar a aplicação e o coletor `collect_production_scada` com o bloqueio único já existente. Reiniciar o serviço WhatsApp para ativar o limitador global. O arquivo `whatsapp_service/dispatch_state.json` precisa de permissão de escrita e deve ser preservado entre reinícios.
3. Na Central de Configuração SCADA, abrir **Banda de Rodagem 2** e testar individualmente os 12 XIDs. Confirmar nome, tipo, timestamp, escala, unidade e atualização. A espessura começa sem unidade: preencher `mm` somente após confirmar a configuração física.
4. Confirmar se o histórico do contador grava o zero explícito e se os dois BITs registram todas as transições. Sem isso, rolos e pulsos entre coletas podem não ser recuperados. Nenhuma configuração é escrita no SCADA por esta funcionalidade.
5. Conferir o catálogo BRE, principalmente o código 15 (`TESTE A`) e o código 28 (pendente; não cadastrado). Cadastrar nomes ou limites só com documentação aprovada. Os rolos armazenam snapshot de código e nome; edições posteriores não reescrevem o histórico.
6. Validar o limiar técnico de velocidade e a regra de rolo: somente reset explícito para zero após metragem **superior** a 100 m gera rolo completo; 100 m não gera. A metragem é o último valor registrado antes do reset. Ciclos parciais ou reduções positivas ficam indeterminados. Confirmar resolução e frequência de logging do contador em campo.
7. Homologar a faixa de pH com o responsável pelo processo. pH 7 é apenas referência de neutralidade; sem limites aprovados, a tela não exibe conformidade. Confirmar se o instrumento compensa temperatura. Não há correção química ou de tempo de transporte da borracha presumida.
8. No Admin, abrir **Envios de alertas da Banda de Rodagem 2**. Para cada um dos dois alertas, escolher quantos destinatários individuais `WhatsAppAlertRecipient` e grupos `WhatsAppGroup` forem necessários. Cadastrar novos números no Admin de destinatários, com DDD. Conferir a prévia (sem envio) e cada destino. Os demais indicadores do relatório não geram WhatsApp nesta etapa. Confirmar a janela compartilhada de até cinco despachos por minuto e a persistência dela após reinício. Habilitar cada rota apenas após homologar seus destinos.
9. Validar em campo as bordas 0→1, 1→0 e novo 0→1 dos dois BITs sem alterar PLC nem parar a máquina para teste sem autorização. Verificar persistência da ocorrência e status de envio. HTTP 202 significa fila; apenas ACK do WhatsApp vira enviado. Tempo sem resposta vira indeterminado e não causa reenvio automático.
10. Conferir relatórios, filtros, turnos com virada de meia-noite, planilha Excel, permissões e desempenho em janela de até 31 dias. Consultas acima de 100 mil registros retornam erro para que o período seja reduzido; não há truncamento silencioso.

## Desativação e rollback

- Para interromper novos disparos, desmarcar **Habilitar envios reais** nas duas rotas do Admin. Mensagens já aceitas pela fila podem continuar até a confirmação; o histórico permanece consultável. Para parar a coleta da Banda sem afetar outros módulos, desativar os 12 pontos na configuração.
- Voltar o código à versão anterior somente após desativar envios e parar o coletor. Manter as tabelas e as migrações aditivas para preservar ocorrências, investigações e rolos; não apagar registros industriais no rollback operacional.
- O banco SCADA permanece somente leitura em todas as etapas; credenciais de produção devem permitir apenas `SELECT`.

## Limites conhecidos para a validação

- A validação direta dos 12 XIDs neste ambiente local não foi concluída: a conta de leitura SCADA recebeu `Access denied` do MySQL. Confirmar permissões e credenciais no servidor antes de ativar a coleta da Banda.
- Velocidade e avanço do contador fornecem apenas estimativa de produção; não existe sinal confirmado de presença de borracha.
- Os ciclos consolidados começam na primeira janela histórica lida pelo coletor. Um ciclo iniciado antes dela pode ficar indeterminado. Conferir o histórico anterior à ativação antes de usar o total para auditoria retroativa.
- Se o serviço WhatsApp reiniciar com mensagens ainda na fila, essas solicitações podem ficar com resultado indeterminado. Conferir o aplicativo antes de qualquer decisão manual de reenvio.
- As médias de sensores por rolo usam leituras válidas observadas durante a estimativa de produção; intervalos sem telemetria não recebem zero. A compensação de atraso entre sensores e metas por modelo dependem de dados de engenharia ainda não fornecidos.

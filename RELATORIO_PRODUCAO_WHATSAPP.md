# Relatório de produção por WhatsApp

O comando `enviar_relatorio_producao_turno` prepara uma única mensagem para cada
turno encerrado. O total e a produção por cavidade vêm do histórico dos
contadores do SCADA, com tratamento de zeramentos. A distribuição por modelo
usa a mesma reconciliação do dashboard; a parte sem atribuição confiável fica
em `Modelo não informado`.

O texto contém o intervalo, total de pneus, prensas com produção, as 32
cavidades agrupadas por prensa e todos os modelos produzidos. Cavidades ainda
não configuradas aparecem com `—`.

## Ativação no servidor

1. Faça o deploy do Django **e** de `whatsapp_service/server.js`, aplique as
   migrações e reinicie o serviço Node.js do WhatsApp. O contrato de rastreio
   precisa reconhecer a origem `producao_turno`.
2. No administrador, em **Produção → Relatório de produção por WhatsApp**,
   crie a configuração única, selecione números e/ou grupos ativos, ajuste o
   atraso (padrão: 5 minutos) e marque **Envio automático habilitado**.
   A configuração nasce desabilitada.
3. No servidor, execute `INSTALAR_RELATORIO_PRODUCAO_TURNO.bat` na raiz do
   projeto, como no agendamento do Bladder. O instalador solicita permissão
   administrativa quando necessário e valida caminho, ambiente, Django e
   migrações; não envia mensagens.

A tarefa chama o comando a cada minuto. Ele considera o turno anterior apenas
entre o atraso configurado e duas horas após seu encerramento. Se o histórico
do SCADA estiver indisponível, não envia um total estimado e tenta de novo na
próxima execução dentro dessa janela. A mensagem é congelada para todos os
destinatários do mesmo turno. Cada turno e destino tem uma chave única no banco.
Respostas incertas não geram repetição automática; recusas antes da fila
podem ser tentadas novamente até três vezes.

Para conferir o texto sem enviar nem criar histórico, use
`python manage.py enviar_relatorio_producao_turno --dry-run` **no servidor**,
onde o histórico do SCADA está disponível. Os registros de envio ficam em
**Produção → Envios do relatório de produção**; o log da tarefa fica em
`logs/whatsapp_producao_turno_YYYY-MM-DD.log`.

## Exemplo abreviado

```text
*PRODUÇÃO DE PNEUS | TURNO B*
08/12 18:00 a 09/12 06:00
*Total: 888 pneus* · 10/12 prensas com produção

*Por cavidade*
P01: C01 34 · C02 36
P02: C03 40 · C04 40
...

*Por modelo*
PNEU WINGS 100/90-18: 160
Modelo não informado: 728
```

Os números do exemplo são ilustrativos; o envio real usa os valores apurados
para o turno encerrado.

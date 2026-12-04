# Constituição de desenvolvimento — Painel Industrial

## Fonte e alcance

- Este arquivo é a fonte central das regras permanentes do projeto. O pedido do usuário define a demanda funcional; instruções específicas e SPECs históricas só se aplicam quando relacionadas ao trabalho atual.
- Classifique a demanda pelo impacto real antes de implementar. Ajuste análise, documentação e testes ao risco; não use a quantidade de arquivos como critério isolado.
- Mantenha um projeto Django, a base de código existente e o ambiente virtual `.venv`. Crie app, dependência ou estrutura adicional somente com justificativa técnica concreta.
- Não faça deploy nem altere dados de produção sem autorização explícita. Preserve o fluxo de Git adotado pelo projeto.

## Método proporcional

### Nível 1 — simples

- Exemplos: texto, cor, layout, botão, CSS/HTML pontual e correção de baixo impacto.
- Leia apenas o código relacionado, implemente diretamente e valide o resultado na medida do risco.
- Não crie SPEC, não imponha subagentes nem execute a suíte completa por padrão.

### Nível 2 — intermediário

- Exemplos: filtro, indicador, relatório, tela ou regra de negócio localizada.
- Identifique arquivos e dependências afetados; registre plano técnico breve, preferencialmente de 3 a 7 tópicos.
- Reutilize a estrutura existente e rode testes direcionados e regressões relacionadas.
- Crie Mini-SPEC apenas quando trouxer benefício técnico concreto.

### Nível 3 — crítico

- Exemplos: estrutura, migração, estoque, rastreabilidade, concorrência, autenticação, permissões, integração externa, SCADA ou sincronização DR-201.
- Analise dependências e riscos reais. Crie Mini-SPEC objetiva antes de implementar e registre decisões técnicas relevantes.
- Valide integridade, compatibilidade histórica e regressões. Amplie os testes conforme o impacto.
- Rode a suíte completa quando houver impacto transversal, risco relevante de regressão ou preparação de entrega crítica.

## SPEC e agentes

- O prompt do usuário já é a especificação funcional; não crie documento para repeti-lo.
- Quando necessária, a Mini-SPEC contém apenas objetivo, impacto técnico, regras pertinentes, riscos e decisões, plano e critérios de aceitação/validação.
- Use `regras_programacao/SPEC_TEMPLATE.md`; prefira 20 a 60 linhas, ampliando apenas se a complexidade exigir. Não copie esta constituição nem separe planejamento, arquitetura, execução e QA sem necessidade.
- Preserve as SPECs históricas, mas consulte somente as relacionadas à demanda. Índices e prompts de fases anteriores descrevem trabalhos específicos, não impõem seu processo a novas demandas.
- O agente principal conduz análise, implementação e validação em um fluxo ativo. Use subagentes somente se houver benefício concreto e responsabilidades distintas; evite leituras, planos e testes duplicados.

## Economia de contexto

- Busque símbolos, funções, classes, rotas e referências; leia trechos necessários de arquivos extensos.
- Não carregue todo o projeto, `Instrucoes.txt` integral, históricos, dependências, `.venv`, caches, logs extensos ou arquivos gerados sem motivo ligado à demanda.
- Evite releituras sem mudança relevante e não repita o prompt em planos, SPECs ou relatórios.
- Produza apenas documentação útil e explicações proporcionais. Encerre quando os critérios de aceitação estiverem atendidos, sem reduzir a profundidade necessária para evitar regressões.

## Arquitetura e qualidade

- A arquitetura atual é Django MVT com `maintenance` (portal, manutenção e OS), `production` (produção e SCADA), `matrizaria` e `bladder`; `maintenance_project` concentra configuração e URLs.
- Reutilize modelos, forms, serviços e utilitários existentes. Deixe templates sem regras complexas ou SQL; mantenha views focadas em entrada, autorização e resposta.
- Isole responsabilidades de módulos e integrações. Evite duplicação, consultas N+1 e trabalho desnecessário; use paginação e agregação quando o volume exigir.
- Mantenha interface responsiva em português brasileiro, mensagens compreensíveis e proteção de mídia/arquivos opcionais.
- Preserve o comportamento do painel TV quando o alterar, incluindo atualização automática atual de 10 segundos; valide em seu contexto, sem exigir verificação de telas não afetadas.

## Segurança e permissões

- Não confie no frontend: autentique, autorize e valide dados no backend, inclusive IDs, objetos, ações, exportações e APIs. Aplique CSRF a operações mutáveis.
- Não generalize acesso por `is_staff` ou por decorator de outro módulo. Consulte as regras efetivas em `maintenance/views.py`, `production/decorators.py`, `matrizaria/decorators.py` e `bladder/decorators.py`.
- Preserve o isolamento de perfis: técnico comum age apenas no próprio card; produção, Matrizaria e Bladder usam permissões e grupos específicos. Confirme o controle exato da rota afetada antes de alterá-la.
- Proteja credenciais e segredos; use configuração existente, sem registrar tokens ou dados sensíveis em código, logs ou documentação.

## Bancos, integrações e regras críticas

- `default` é o banco próprio do Django: SQLite no desenvolvimento local e MySQL quando configurado no servidor. Use o ORM e migrações seguras, não destrutivas, preservando registros históricos.
- Planeje defaults, nulidade ou migração de dados para novos campos de registros existentes. Verifique comportamento no banco efetivamente usado e compatibilidade SQLite/MySQL onde pertinente.
- `scada` é banco externo de leitura. Modelos SCADA não gerenciados e `production/routers.py` bloqueiam escritas e migrações via roteamento; mantenha também credenciais MySQL restritas a SELECT. Nunca aplique migrações nem grave nesse banco.
- Dados locais derivados do SCADA pertencem ao `default`. Separe coleta, transformação e persistência local; trate falhas e limites de consulta sem comprometer o banco externo.
- Preserve a integridade de estoque e a rastreabilidade Bladder. Movimentações e sincronização com a DR-201 exigem transações, prevenção de duplicidade, idempotência e reconciliação conforme `bladder/services.py`.
- Não escreva em planilhas oficiais, envie WhatsApp real ou altere sistemas externos durante testes. Use mocks ou ambiente isolado conforme o caso.
- Em manutenção, um técnico pode ter no máximo uma alocação `EM_ATENDIMENTO` por vez e pode manter várias `EM_PAUSA`. Iniciar outra OS com atendimento ativo é bloqueado; retomar uma alocação pausada pode pausar automaticamente a ativa, conforme `maintenance/views.py`.
- Preserve `HistoricoPausa` com motivo e data da pausa e data de retorno ao retomar. Técnico ausente não recebe nova OS; mudanças de disponibilidade registram `HistoricoEscala` com responsável. Consulte `maintenance/models.py` e `maintenance/views.py` para estados vigentes.
- Em operações concorrentes ou críticas, use transações e bloqueios adequados ao banco, valide unicidade e evite perda ou duplicação de dados. Não altere dados de produção sem autorização explícita.

## Testes e validação

- Priorize testes existentes do módulo, classe ou método afetado; acrescente casos novos para comportamento ou regra relevante, sem testes redundantes.
- Agrupe alterações relacionadas antes de testar. Após falha, corrija a causa e rode primeiro os testes afetados. Não remova, desabilite nem afrouxe testes ou asserções para obter aprovação.
- Não rode a suíte completa após pequenas edições. Amplie para a suíte completa quando a criticidade ou o impacto transversal justificar.
- Use `--keepdb` somente quando seguro e compatível; prefira `--verbosity 1` e detalhe falhas relevantes. Use mocks para integrações externas.
- Rode `manage.py check` quando pertinente. Verifique migrações apenas se modelos ou esquema forem afetados. Alteração apenas documental não exige testes Django.
- Informe objetivamente validações manuais que não pôde executar. Nunca declare aprovado um teste não executado.

## Registro e entrega

- Mantenha `Instrucoes.txt` como histórico, sem apagar entradas. Para nova alteração, registre data, demanda, mudança, decisão relevante e migração ou procedimento operacional quando houver; normalmente 3 a 10 linhas.
- Não copie SPEC, código ou relatório de testes para esse histórico.
- Na resposta final, informe resumo, arquivos alterados, testes e resultados, comandos ou migrações necessários, pendências/riscos/validações não realizadas e situação do Git quando aplicável.
- Não liste arquivos apenas lidos nem reproduza logs completos por padrão.

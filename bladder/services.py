import datetime
import logging
import os
import threading
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.conf import settings
from django.db import transaction
from django.db.models import Case, When, Value, IntegerField, Q, Sum, Count, F
from django.utils import timezone
from .models import (
    ProcessoBladder,
    ConfiguracaoEscalaBladder,
    AjusteEscalaExcepcionalBladder,
    FuncionarioApoioBladder,
    ProdutoBladder,
    OrdemProducaoBladder,
    SaldoPendenteBladder,
    ApontamentoTurnoBladder,
    FechamentoTurnoBladder,
    ItemFechamentoTurnoBladder,
    CategoriaDesvioBladder,
    HistoricoApontamentoBladder,
    HistoricoProgramacaoBladder,
    MensagemPassagemTurnoBladder,
    AcaoMensagemTurnoBladder,
    TipoAtividadeBladder,
    AtividadeTurnoBladder,
    MovimentacaoEstoqueBladder,
    HistoricoEdicaoMensagemTurnoBladder,
    TransferenciaManuseioBladder,
    SessaoNoturnaBladder,
    BoasVindasTurnoBladder,
)

logger = logging.getLogger("bladder.services")

from .producao import repetir_concorrencia


def obter_configuracao_escala_ativa():
    """
    Retorna a configuração ativa de escala 12x36 (06:00 às 18:00).
    Caso nenhuma esteja ativa, cria uma configuração padrão com Turma A
    na data atual.
    """
    config = ConfiguracaoEscalaBladder.objects.filter(ativo=True).order_by('-updated_at').first()
    if not config:
        config = ConfiguracaoEscalaBladder.objects.create(
            data_referencia=timezone.localdate(),
            turma_referencia='TURMA_A',
            hora_inicio=datetime.time(6, 0),
            hora_fim=datetime.time(18, 0),
            ativo=True,
            observacoes="Configuração padrão gerada automaticamente pelo sistema."
        )
    return config


def calcular_turma_do_dia(data=None):
    """
    Calcula determinística e dinamicamente qual turma trabalha em determinada data.
    Retorna tupla: (codigo_turma, is_ajuste_excepcional, motivo_ou_obs)
    Ex: ('TURMA_A', False, None) ou ('TURMA_B', True, 'Troca excepcional')
    """
    if data is None:
        data = timezone.localdate()

    # 1. Verifica se há ajuste excepcional cadastrado para o dia
    ajuste = AjusteEscalaExcepcionalBladder.objects.filter(data=data).first()
    if ajuste:
        return ajuste.turma_designada, True, ajuste.motivo

    # 2. Alternância padrão 12x36 baseada na data de referência configurada
    config = obter_configuracao_escala_ativa()
    delta_dias = (data - config.data_referencia).days

    if delta_dias % 2 == 0:
        turma = config.turma_referencia
    else:
        turma = 'TURMA_B' if config.turma_referencia == 'TURMA_A' else 'TURMA_A'

    return turma, False, None


def ocorrencia_turno_atual(momento=None):
    """Identifica a ocorrência pela data de início, inclusive escala que vira o dia."""
    agora = timezone.localtime(momento or timezone.now())
    config = obter_configuracao_escala_ativa()
    data = agora.date()
    if config.hora_fim <= config.hora_inicio and agora.time() < config.hora_fim:
        data -= datetime.timedelta(days=1)
    turma, _, _ = calcular_turma_do_dia(data)
    return data, turma


def boas_vindas_pendentes(usuario, momento=None):
    data, turma = ocorrencia_turno_atual(momento)
    return not BoasVindasTurnoBladder.objects.filter(
        usuario=usuario, data_operacional=data, turma=turma
    ).exists()


@repetir_concorrencia
@transaction.atomic(using='default')
def registrar_primeira_boas_vindas(usuario, momento=None):
    """A restrição única resolve a disputa entre navegadores e servidores."""
    # Em MySQL, obtenha o lock antes de qualquer leitura que abra snapshot REPEATABLE READ.
    get_user_model().objects.using('default').select_for_update().get(pk=usuario.pk)
    data, turma = ocorrencia_turno_atual(momento)
    _, criada = BoasVindasTurnoBladder.objects.using('default').get_or_create(
        usuario=usuario, data_operacional=data, turma=turma
    )
    return criada


def verificar_usuario_apoio_no_dia(user, data=None):
    """
    Verifica se o usuário possui registro ativo de Apoio Operacional para a data informada.
    Retorna tupla: (is_apoio, funcionario_apoio_obj)
    """
    if not user or not user.is_authenticated:
        return False, None

    if data is None:
        data = timezone.localdate()

    apoios = FuncionarioApoioBladder.objects.filter(usuario=user, ativo=True)
    weekday_str = str(data.weekday())  # 0=Monday, 6=Sunday
    data_iso = data.strftime('%Y-%m-%d')

    for apoio in apoios:
        if apoio.tipo_escala == 'DIAS_SEMANA':
            if apoio.dias_semana:
                dias_permitidos = [d.strip() for d in apoio.dias_semana.split(',')]
                if weekday_str in dias_permitidos:
                    return True, apoio
        elif apoio.tipo_escala == 'DATAS_ESPECIFICAS':
            if apoio.datas_especificas:
                datas = [d.strip() for d in apoio.datas_especificas.replace('\n', ',').split(',') if d.strip()]
                if data_iso in datas:
                    return True, apoio

    return False, None


def gerar_proximo_numero_op(data=None):
    """
    Gera um número sequencial e único para a Ordem de Produção no formato:
    OP-BLA-YYYYMMDD-0001
    """
    if data is None:
        data = timezone.localdate()

    prefixo = f"OP-BLA-{data.strftime('%Y%m%d')}"
    ultima_op = OrdemProducaoBladder.objects.filter(
        numero_ordem__startswith=prefixo
    ).order_by('-numero_ordem').first()

    if not ultima_op:
        return f"{prefixo}-0001"

    try:
        ultimo_seq = int(ultima_op.numero_ordem.split('-')[-1])
        return f"{prefixo}-{str(ultimo_seq + 1).zfill(4)}"
    except (ValueError, IndexError):
        total = OrdemProducaoBladder.objects.filter(numero_ordem__startswith=prefixo).count()
        return f"{prefixo}-{str(total + 1).zfill(4)}"


def obter_saldos_pendentes_produto(produto_id):
    """
    Retorna o queryset de saldos pendentes disponíveis para um produto,
    em ordem cronológica (FIFO).
    """
    return SaldoPendenteBladder.objects.filter(
        produto_id=produto_id,
        status='PENDENTE'
    ).order_by('created_at')


@transaction.atomic(using='default')
def criar_ordem_producao_com_saldos(
    processo,
    produto=None,
    data_programada=None,
    quantidade_nova=0,
    prioridade='NORMAL',
    saldos_selecionados_ids=None,
    recursos_alocados=None,
    recursos_observacoes="",
    observacoes="",
    usuario=None
):
    """
    Cria uma nova Ordem de Produção (OP).
    REGRA CRÍTICA DO FLUXO CANÔNICO:
    A pendência NÃO é mais incorporada automaticamente.
    Apenas incorpora saldos anteriores se o líder decidir explicitamente
    passando os IDs em saldos_selecionados_ids.
    Caso contrário, os saldos anteriores permanecem PENDENTES no Ledger.
    Previne concorrência e consumo duplo via select_for_update().
    """
    if processo.codigo == '06':
        raise ValueError("O manuseio é uma etapa da extrusão salva; não crie uma nova OP para registrá-lo.")
    if data_programada is None:
        data_programada = timezone.localdate()
    turma_prevista, _, _ = calcular_turma_do_dia(data_programada)
    numero_ordem = gerar_proximo_numero_op(data_programada)

    # 1. Trava apenas os saldos explicitamente selecionados pelo líder para este produto
    saldos_a_incorporar = []
    if saldos_selecionados_ids and produto:
        saldos_a_incorporar = list(
            SaldoPendenteBladder.objects.select_for_update()
            .filter(id__in=saldos_selecionados_ids, produto=produto, status='PENDENTE')
            .order_by('created_at')
        )

    total_saldo = sum(s.quantidade for s in saldos_a_incorporar)
    qtd_nova = int(quantidade_nova or 0)
    quantidade_planejada = qtd_nova + total_saldo

    # 2. Cria a Ordem de Produção
    op = OrdemProducaoBladder.objects.create(
        numero_ordem=numero_ordem,
        processo=processo,
        exige_execucoes=processo.codigo in ('01', '02', '03', '04', '05'),
        produto=produto,
        data_programada=data_programada,
        turma_prevista=turma_prevista,
        prioridade=prioridade,
        quantidade_nova=qtd_nova,
        saldo_anterior_incorporado=total_saldo,
        quantidade_planejada=quantidade_planejada,
        status='PENDENTE',
        recursos_observacoes=recursos_observacoes,
        observacoes=observacoes,
        criado_por=usuario
    )

    if recursos_alocados:
        op.recursos_alocados.set(recursos_alocados)

    # 3. Atualiza os saldos no Ledger como INCORPORADO vinculando à nova OP destino
    agora = timezone.now()
    for s in saldos_a_incorporar:
        s.status = 'INCORPORADO'
        s.op_destino = op
        s.data_incorporacao = agora
        s.save(update_fields=['status', 'op_destino', 'data_incorporacao'])

    # 4. Registra histórico imutável de criação
    motivo_criacao = f"Criação da programação. Demanda nova: {quantidade_nova} un."
    if total_saldo > 0:
        motivo_criacao += f" Saldo anterior incorporado por decisão do líder: {total_saldo} un (Total a produzir: {quantidade_planejada} un)."
    else:
        motivo_criacao += f" Total a produzir: {quantidade_planejada} un."

    HistoricoProgramacaoBladder.objects.create(
        ordem=op,
        tipo_evento='CRIACAO',
        data_nova=data_programada,
        quantidade_nova=quantidade_planejada,
        motivo=motivo_criacao,
        usuario=usuario
    )

    return op


@transaction.atomic(using='default')
def encerrar_op_parcial_ou_total(op_id, usuario, motivo_encerramento=""):
    """
    Encerra a OP ao final do turno ou da operação.
    Se quantidade_realizada < quantidade_planejada:
      - Gera registro auditável no Ledger SaldoPendenteBladder com o saldo pendente.
      - Status da OP torna-se 'PARCIAL'.
    Se quantidade_realizada >= quantidade_planejada:
      - Status da OP torna-se 'CONCLUIDA'.
    """
    op = OrdemProducaoBladder.objects.select_for_update().get(pk=op_id)
    if op.exige_execucoes or op.apontamentos.exclude(origem='LEGADO').exists():
        raise ValueError("Esta OP possui registros por processo. Utilize o fechamento único do turno.")

    saldo = op.quantidade_planejada - op.quantidade_realizada

    if saldo > 0:
        op.status = 'PARCIAL'
        op.atualizado_por = usuario
        op.save(update_fields=['status', 'atualizado_por', 'updated_at'])

        # Registra o saldo no Ledger para o modelo/produto
        SaldoPendenteBladder.objects.create(
            op_origem=op,
            produto=op.produto,
            quantidade=saldo,
            status='PENDENTE'
        )

        HistoricoProgramacaoBladder.objects.create(
            ordem=op,
            tipo_evento='ENCERRAMENTO_PARCIAL',
            quantidade_anterior=op.quantidade_planejada,
            quantidade_nova=op.quantidade_realizada,
            motivo=f"Encerramento parcial do turno. Saldo gerado: {saldo} un. {motivo_encerramento}".strip(),
            usuario=usuario
        )
    else:
        op.status = 'CONCLUIDA'
        op.atualizado_por = usuario
        op.save(update_fields=['status', 'atualizado_por', 'updated_at'])

        HistoricoProgramacaoBladder.objects.create(
            ordem=op,
            tipo_evento='CONCLUSAO',
            quantidade_nova=op.quantidade_realizada,
            motivo=f"Conclusão integral da meta programada. {motivo_encerramento}".strip(),
            usuario=usuario
        )

    return op


@transaction.atomic(using='default')
def reprogramar_ordem_producao(op_id, nova_data, motivo, usuario):
    """
    Reprograma a data de uma OP mantendo a MESMA entidade (sem clonar).
    Registra data anterior, nova data, motivo obrigatório e usuário no histórico.
    """
    if not motivo or not str(motivo).strip():
        raise ValueError("O motivo da reprogramação é obrigatório.")

    op = OrdemProducaoBladder.objects.select_for_update().get(pk=op_id)
    if op.apontamentos.exclude(origem='LEGADO').exists():
        raise ValueError("Esta OP já possui execução registrada; sua data de origem deve ser preservada.")
    data_anterior = op.data_programada

    turma_prevista, _, _ = calcular_turma_do_dia(nova_data)
    op.data_programada = nova_data
    op.turma_prevista = turma_prevista
    op.atualizado_por = usuario
    op.save(update_fields=['data_programada', 'turma_prevista', 'atualizado_por', 'updated_at'])

    HistoricoProgramacaoBladder.objects.create(
        ordem=op,
        tipo_evento='REPROGRAMACAO',
        data_anterior=data_anterior,
        data_nova=nova_data,
        quantidade_nova=op.quantidade_planejada,
        motivo=motivo.strip(),
        usuario=usuario
    )

    return op


@transaction.atomic(using='default')
def cancelar_ordem_producao(op_id, motivo, usuario):
    """
    Cancela logicamente uma OP (somente Líder/Admin).
    Se a OP havia incorporado saldos anteriores de outras OPs que ainda não foram
    produzidos, reabre esses saldos para status 'PENDENTE' para que não sejam perdidos.
    """
    if not motivo or not str(motivo).strip():
        raise ValueError("O motivo do cancelamento é obrigatório.")

    op = OrdemProducaoBladder.objects.select_for_update().get(pk=op_id)
    if op.apontamentos.exclude(origem='LEGADO').exists():
        raise ValueError("Esta OP já possui execução registrada e não pode ser cancelada; use a correção auditada dos registros.")

    # Reabrir saldos incorporados que estavam vinculados a esta OP
    saldos_incorporados = SaldoPendenteBladder.objects.filter(op_destino=op, status='INCORPORADO')
    for s in saldos_incorporados:
        s.status = 'PENDENTE'
        s.op_destino = None
        s.data_incorporacao = None
        s.save(update_fields=['status', 'op_destino', 'data_incorporacao'])

    op.status = 'CANCELADA'
    op.motivo_cancelamento = motivo.strip()
    op.cancelado_por = usuario
    op.data_cancelamento = timezone.now()
    op.atualizado_por = usuario
    op.save(update_fields=['status', 'motivo_cancelamento', 'cancelado_por', 'data_cancelamento', 'atualizado_por', 'updated_at'])

    HistoricoProgramacaoBladder.objects.create(
        ordem=op,
        tipo_evento='CANCELAMENTO',
        motivo=f"Cancelamento justificado: {motivo.strip()}",
        usuario=usuario
    )

    return op


@transaction.atomic(using='default')
def registrar_ou_atualizar_apontamento(
    ordem_id,
    operador,
    quantidade,
    situacao='CONCLUIDA',
    motivo_desvio="",
    observacoes="",
    apontamento_id=None
):
    """
    Registra um novo apontamento ou conclui apontamento em andamento.
    Atualiza atomicamente a quantidade_realizada na Ordem de Produção.
    """
    op = OrdemProducaoBladder.objects.select_for_update().get(pk=ordem_id)
    if op.processo.codigo == '06':
        raise ValueError("Novos manuseios exigem uma execução salva de extrusão; utilize o formulário da etapa correspondente.")
    if op.exige_execucoes and int(quantidade) > 0:
        raise ValueError("Esta OP exige apontamentos individuais pelo formulário do processo.")
    if op.apontamentos.exclude(origem='LEGADO').exists():
        raise ValueError("Use o formulário específico do processo para registrar ou corrigir esta OP.")
    turma_dia, _, _ = calcular_turma_do_dia(timezone.localdate())

    is_apoio, _ = verificar_usuario_apoio_no_dia(operador)
    turma_apontamento = 'APOIO' if is_apoio else turma_dia

    if apontamento_id:
        apontamento = ApontamentoTurnoBladder.objects.select_for_update().get(pk=apontamento_id)
        qtd_antiga = apontamento.quantidade_realizada
        apontamento.quantidade_realizada = quantidade
        apontamento.situacao = situacao
        apontamento.motivo_desvio = motivo_desvio
        apontamento.observacoes = observacoes
        apontamento.data_hora_fim = timezone.now()
        apontamento.save()

        # Recalcula total realizado da OP
        op.quantidade_realizada = (op.quantidade_realizada - qtd_antiga) + quantidade
    else:
        apontamento = ApontamentoTurnoBladder.objects.create(
            ordem=op,
            operador=operador,
            turma=turma_apontamento,
            data_turno=timezone.localdate(),
            data_hora_inicio=timezone.now(),
            data_hora_fim=timezone.now() if situacao != 'EM_ANDAMENTO' else None,
            quantidade_realizada=quantidade,
            situacao=situacao,
            motivo_desvio=motivo_desvio,
            observacoes=observacoes
        )
        op.quantidade_realizada += quantidade

    # Atualiza status da OP se necessário
    if op.quantidade_realizada >= op.quantidade_planejada:
        op.status = 'CONCLUIDA'
    elif situacao == 'EM_ANDAMENTO' and op.status == 'PENDENTE':
        op.status = 'EM_EXECUCAO'
    elif situacao in ('CONCLUIDA', 'PARCIAL') and op.status in ('PENDENTE', 'EM_EXECUCAO'):
        if op.quantidade_realizada < op.quantidade_planejada:
            op.status = 'EM_EXECUCAO'  # permanece em execução até fechamento ou atingimento

    op.save(update_fields=['quantidade_realizada', 'status', 'updated_at'])
    return apontamento


@transaction.atomic(using='default')
def corrigir_apontamento_operador_ou_lider(
    apontamento_id,
    nova_quantidade,
    motivo_correcao,
    usuario
):
    """
    Permite corrigir apontamento:
    - O operador pode corrigir no mesmo turno aberto.
    - O líder/admin pode corrigir a qualquer tempo.
    Gera registro imutável em HistoricoApontamentoBladder.
    """
    if not motivo_correcao or not str(motivo_correcao).strip():
        raise ValueError("O motivo da correção é obrigatório.")

    apontamento = ApontamentoTurnoBladder.objects.select_for_update().get(pk=apontamento_id)
    if apontamento.origem != 'LEGADO':
        raise ValueError("Use a correção de produção por processo para preservar parâmetros e auditoria.")
    op = OrdemProducaoBladder.objects.select_for_update().get(pk=apontamento.ordem_id)

    if op.processo.codigo == '06' and int(nova_quantidade) > apontamento.quantidade_realizada:
        raise ValueError("O histórico de manuseio não pode gerar execução adicional sem extrusão de origem.")
    if op.exige_execucoes and int(nova_quantidade) > 0:
        raise ValueError("Esta OP exige apontamentos pelo formulário do processo; o início legado não pode gerar produção.")

    qtd_anterior = apontamento.quantidade_realizada
    diff = int(nova_quantidade) - qtd_anterior

    # Grava auditoria
    HistoricoApontamentoBladder.objects.create(
        apontamento=apontamento,
        quantidade_anterior=qtd_anterior,
        quantidade_nova=nova_quantidade,
        situacao_anterior=apontamento.situacao,
        situacao_nova=apontamento.situacao,
        motivo_correcao=motivo_correcao.strip(),
        usuario=usuario
    )

    apontamento.quantidade_realizada = nova_quantidade
    apontamento.save(update_fields=['quantidade_realizada', 'updated_at'])

    op.quantidade_realizada += diff
    if op.quantidade_realizada >= op.quantidade_planejada:
        op.status = 'CONCLUIDA'
    op.save(update_fields=['quantidade_realizada', 'status', 'updated_at'])

    return apontamento


@repetir_concorrencia
@transaction.atomic(using='default')
def executar_fechamento_turno(data_turno, operador, itens_dados, observacoes="", manuseios_transferir_ids=None):
    """
    Executa o Fechamento Único de Turno para o setor de Bladder.
    Realizado exclusivamente por operador autorizado do turno.
    Valida:
    - Autorização do operador e correspondência com a escala daquele dia.
    - Idempotência (não permite duplo fechamento para o mesmo turno/data).
    - Presença de OPs programadas ou manuseios efetivamente executados no turno.
    - Quantidade realizada >= 0, admitindo sobreprodução.
    - Categorias e descrição obrigatórias para déficit quantitativo.
    - Manuseios incompletos do turno (exige encaminhamento formal para o próximo turno).
    Efetua:
    - Gravação atômica do FechamentoTurnoBladder.
    - Registro de transferências em TransferenciaManuseioBladder para o próximo turno.
    - Atualização do status de cada OP (CONCLUIDA ou PARCIAL).
    - Criação de ItemFechamentoTurnoBladder com snapshot auditável.
    - Vínculo dos detalhes existentes, sem novo consolidado; fallback legado sem detalhes.
    - Vínculo dos manuseios, inclusive de extrusão anterior, sem produção adicional.
    - Geração de SaldoPendenteBladder para cada saldo > 0 vinculado ao fechamento.
    - Registro no HistoricoProgramacaoBladder.
    """
    from .producao import serializar_turno, execucoes_op, total_executado, autorizar_turno
    serializar_turno()
    if not operador or not operador.is_authenticated:
        raise PermissionError("Usuário não autenticado.")

    # 1. Determina escala do turno
    turma_hoje, _, _ = calcular_turma_do_dia(data_turno)
    is_apoio, _ = verificar_usuario_apoio_no_dia(operador, data_turno)
    perfil = getattr(operador, 'perfil_operacional_bladder', None)

    # Líder não realiza fechamento operacional normal
    from .decorators import user_is_lider_bladder, user_is_operador_regular_bladder
    if user_is_lider_bladder(operador) and not user_is_operador_regular_bladder(operador) and not is_apoio:
        raise PermissionError("O fechamento de turno operacional deve ser realizado pelo operador de máquina responsável pelo turno.")

    # Se for operador regular com turma, valida se pertence à turma do dia
    if perfil and not is_apoio:
        if perfil.turma != turma_hoje:
            turma_nome = "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje)
            raise PermissionError(f"Operador {operador.get_full_name() or operador.username} pertence à {perfil.get_turma_display()}, mas a escala de hoje é {turma_nome}.")

    # Complementa as guardas históricas sem perder sua mensagem da turma divergente.
    autorizar_turno(operador, data_turno, permitir_fechado=True)

    # 2. Idempotência / Trava de concorrência
    fechamento_existente = FechamentoTurnoBladder.objects.select_for_update().filter(
        data_turno=data_turno,
        turma=turma_hoje,
        status='CONCLUIDO'
    ).first()
    if fechamento_existente:
        raise ValueError(f"O turno de {data_turno.strftime('%d/%m/%Y')} ({turma_hoje}) já foi encerrado por {fechamento_existente.operador.get_full_name() or fechamento_existente.operador.username} às {fechamento_existente.data_hora_fechamento.strftime('%H:%M')}.")

    # 3. Localiza OPs programadas para o turno
    ordens = list(OrdemProducaoBladder.objects.select_for_update().filter(
        data_programada=data_turno
    ).exclude(status='CANCELADA').order_by('numero_ordem'))

    manuseios_executados = ApontamentoTurnoBladder.objects.filter(
        origem='MANUSEIO', data_turno=data_turno, fechamento__isnull=True
    )
    if not ordens and not manuseios_executados.exists():
        raise ValueError("Não existem ordens de produção programadas para fechamento neste turno.")

    # 3.1 Validação de Manuseios Incompletos do Turno
    extrusoes_turno = ApontamentoTurnoBladder.objects.filter(
        origem='PROCESSO', codigo_processo='03', quantidade_apurada=True,
        quantidade_realizada__gt=0, data_turno=data_turno
    ).exclude(ordem__status='CANCELADA').select_related('manuseio')

    extrusoes_incompletas = [
        ext for ext in extrusoes_turno
        if not hasattr(ext, 'manuseio') or ext.manuseio is None or ext.manuseio.status_manuseio != 'CONCLUIDO'
    ]

    if manuseios_transferir_ids is None:
        transferir_set = {ext.id for ext in extrusoes_incompletas}
    else:
        transferir_set = {int(x) for x in manuseios_transferir_ids if str(x).isdigit()}
        incompletas_nao_selecionadas = [ext for ext in extrusoes_incompletas if ext.id not in transferir_set]
        if incompletas_nao_selecionadas:
            raise ValueError("Existem manuseios incompletos neste turno. Selecione o encaminhamento para o próximo turno antes de confirmar o fechamento.")

    # 4. Mapeia dados enviados e valida todas as OPs
    itens_map = {item['ordem_id']: item for item in itens_dados}

    # Verifica duplicidade na submissão
    op_ids_submetidos = [item['ordem_id'] for item in itens_dados]
    if len(op_ids_submetidos) != len(set(op_ids_submetidos)):
        raise ValueError("Uma mesma OP não pode ser contabilizada mais de uma vez no mesmo fechamento.")

    itens_validados = []
    for op in ordens:
        if op.id not in itens_map:
            raise ValueError(f"A OP {op.numero_ordem} está programada para este turno mas não foi informada no fechamento.")

        dados_op = itens_map[op.id]
        try:
            realizada = int(dados_op.get('quantidade_realizada', 0))
        except (ValueError, TypeError):
            raise ValueError(f"Quantidade realizada inválida na OP {op.numero_ordem}.")

        if realizada < 0:
            raise ValueError(f"A quantidade realizada na OP {op.numero_ordem} não pode ser negativa.")

        detalhes = execucoes_op(op)
        tem_detalhes = detalhes.exists()
        if op.processo.codigo == '06':
            # Consolida somente o que já existe no histórico; não comprova nova etapa.
            tem_historico = op.apontamentos.filter(origem='LEGADO', quantidade_realizada__gt=0).exists()
            quantidade_historica = op.quantidade_realizada if tem_historico else 0
            if realizada != quantidade_historica:
                raise ValueError(f"A OP {op.numero_ordem} de manuseio exige extrusão de origem; o fechamento não pode registrar nova execução. Use a etapa vinculada à extrusão.")
        if (op.exige_execucoes or tem_detalhes) and realizada != total_executado(op):
            raise ValueError(f"A OP {op.numero_ordem} deve usar a quantidade apurada nos registros de produção. Atualize a tela de fechamento.")
        quantidade_apurada = op.quantidade_apurada if tem_detalhes else True

        # Saldo e Excedente
        saldo = max(0, op.quantidade_planejada - realizada) if quantidade_apurada else 0
        excedente = max(0, realizada - op.quantidade_planejada)

        cat_objs = []
        descricao_desvio = ""

        if saldo == 0:
            situacao = 'CONCLUIDA'
            motivo = None
            motivo_outro = None
        else:
            situacao = 'PARCIAL' if realizada > 0 else 'NAO_REALIZADA'

            # Resolução das categorias (suporta IDs, códigos, instâncias ou campo motivo)
            cats_raw = dados_op.get('categorias') or dados_op.get('categorias_ids') or []
            if isinstance(cats_raw, (int, str)):
                cats_raw = [cats_raw]
            elif not isinstance(cats_raw, list):
                cats_raw = list(cats_raw)

            if not cats_raw and dados_op.get('motivo'):
                cats_raw = [dados_op.get('motivo')]

            for c in cats_raw:
                if isinstance(c, CategoriaDesvioBladder):
                    cat_objs.append(c)
                elif str(c).isdigit():
                    obj = CategoriaDesvioBladder.objects.filter(id=int(c)).first()
                    if obj:
                        cat_objs.append(obj)
                elif isinstance(c, str) and c.strip():
                    c_str = c.strip().upper()
                    obj = CategoriaDesvioBladder.objects.filter(codigo=c_str).first()
                    if not obj:
                        obj = CategoriaDesvioBladder.objects.filter(nome__iexact=c.strip()).first()
                    if not obj:
                        obj, _ = CategoriaDesvioBladder.objects.get_or_create(
                            codigo=c_str,
                            defaults={'nome': c.strip(), 'ativo': True}
                        )
                    cat_objs.append(obj)

            descricao_desvio = (
                dados_op.get('descricao_desvio', '') or
                dados_op.get('motivo_outro', '') or
                dados_op.get('observacao', '') or
                ""
            ).strip()

            if not cat_objs:
                raise ValueError(f"Para a OP {op.numero_ordem} com saldo pendente de {saldo} un, o motivo do não cumprimento integral é obrigatório.")

            if not descricao_desvio:
                if 'categorias' in dados_op or any(c.codigo == 'OUTRO' for c in cat_objs) or dados_op.get('motivo') == 'OUTRO':
                    raise ValueError(f"Para a OP {op.numero_ordem}, a descrição do ocorrido ('O que aconteceu?') é obrigatória.")
                else:
                    descricao_desvio = cat_objs[0].nome if cat_objs else "Desvio operacional registrado"

            motivo = cat_objs[0].codigo if cat_objs else None
            motivo_outro = descricao_desvio if (motivo == 'OUTRO' or any(c.codigo == 'OUTRO' for c in cat_objs)) else None

        itens_validados.append({
            'op': op,
            'tem_detalhes': tem_detalhes,
            'quantidade_apurada': quantidade_apurada,
            'realizada': realizada,
            'saldo': saldo,
            'excedente': excedente,
            'situacao': situacao,
            'cat_objs': cat_objs,
            'descricao_desvio': descricao_desvio,
            'motivo': motivo,
            'motivo_outro': motivo_outro,
            'observacao': dados_op.get('observacao', '').strip()
        })

    # 5. Criação do evento auditável de Fechamento de Turno
    fechamento = FechamentoTurnoBladder.objects.create(
        data_turno=data_turno,
        turma=turma_hoje,
        operador=operador,
        data_hora_fechamento=timezone.now(),
        status='CONCLUIDO',
        observacoes=observacoes.strip()
    )

    # 6. Grava cada item, atualiza OPs, gera ledger de saldo e históricos
    for item in itens_validados:
        op = item['op']
        realizada = item['realizada']
        saldo = item['saldo']
        excedente = item['excedente']
        situacao = item['situacao']
        cat_objs = item['cat_objs']
        descricao_desvio = item['descricao_desvio']
        motivo = item['motivo']
        motivo_outro = item['motivo_outro']
        obs = item['observacao']

        # Atualiza a OP
        op.quantidade_realizada = realizada
        op.status = 'CONCLUIDA' if saldo == 0 else 'PARCIAL'
        op.save(update_fields=['quantidade_realizada', 'status', 'updated_at'])

        # Cria ItemFechamentoTurnoBladder
        item_fech = ItemFechamentoTurnoBladder.objects.create(
            fechamento=fechamento,
            ordem=op,
            quantidade_apurada=item['quantidade_apurada'],
            quantidade_programada=op.quantidade_planejada,
            quantidade_realizada=realizada,
            saldo_gerado=saldo,
            situacao=situacao,
            descricao_desvio=descricao_desvio if saldo > 0 else None,
            motivo=motivo if saldo > 0 else None,
            motivo_outro=motivo_outro if (saldo > 0 and motivo == 'OUTRO') else None,
            observacao=obs
        )

        if cat_objs:
            item_fech.categorias.set(cat_objs)

        if saldo == 0:
            if excedente > 0:
                motivo_final = f"Meta cumprida com excedente (+{excedente} un)"
            else:
                motivo_final = "Meta cumprida integralmente"
        else:
            motivo_final = item_fech.motivo_completo

        # Vincula os detalhes; o snapshot do fechamento não é uma segunda produção.
        if item['tem_detalhes']:
            execucoes_op(op).update(fechamento=fechamento)
        else:
            ApontamentoTurnoBladder.objects.create(
                fechamento=fechamento,
                ordem=op,
                operador=operador,
                turma=turma_hoje,
                data_turno=data_turno,
                data_hora_inicio=fechamento.data_hora_fechamento,
                data_hora_fim=fechamento.data_hora_fechamento,
                quantidade_realizada=realizada,
                situacao=situacao,
                motivo_desvio=motivo_final if saldo > 0 else "",
                observacoes=obs
            )

        # Se houver saldo > 0, cria registro no Ledger SaldoPendenteBladder
        if saldo > 0 and (op.produto_id or op.processo.codigo != '05'):
            SaldoPendenteBladder.objects.create(
                op_origem=op,
                produto=op.produto,
                quantidade=saldo,
                status='PENDENTE',
                fechamento=fechamento
            )
        elif saldo > 0 and op.processo.codigo == '05':
            item_fech.observacao = ((item_fech.observacao or '') +
                ' Saldo de anéis registrado na OP sem produto vinculado; não há incorporação automática em outra OP.').strip()
            item_fech.save(update_fields=['observacao'])

        # Histórico da OP
        if saldo == 0:
            tipo_ev = 'CONCLUSAO'
            if excedente > 0:
                motivo_hist = f"Fechamento do Turno ({turma_hoje}). Meta {op.quantidade_planejada} un concluída com excedente de {realizada} un (+{excedente} un acima da meta)."
            else:
                motivo_hist = f"Fechamento do Turno ({turma_hoje}). Meta {op.quantidade_planejada} un concluída integralmente ({realizada} un)."
        else:
            tipo_ev = 'ENCERRAMENTO_PARCIAL'
            motivo_hist = f"Fechamento do Turno ({turma_hoje}). Produzido: {realizada}/{op.quantidade_planejada} un. Saldo pendente: {saldo} un. Situação: {situacao}. {motivo_final}"

        if not item['quantidade_apurada']:
            motivo_hist = f"Fechamento do Turno ({turma_hoje}). Parâmetros e qualidade registrados; quantidade não apurada para Anéis de Vedação."
            item_fech.observacao = (item_fech.observacao or '') + ' Quantidade não apurada; granularidade dos anéis pendente de definição.'
            item_fech.save(update_fields=['observacao'])
        HistoricoProgramacaoBladder.objects.create(
            ordem=op,
            tipo_evento=tipo_ev,
            quantidade_anterior=0,
            quantidade_nova=realizada,
            motivo=motivo_hist,
            usuario=operador
        )

    # 7. Gravação formal de transferências de manuseio para o próximo turno
    if transferir_set:
        data_destino, turma_destino, _, _ = calcular_proximo_turno_operacional(
            momento=fechamento.data_hora_fechamento, data_referencia=data_turno
        )
        for ext_id in transferir_set:
            ext = ApontamentoTurnoBladder.objects.filter(pk=ext_id).first()
            if ext:
                man = getattr(ext, 'manuseio', None)
                qtd_acumulada = man.quantidade_manuseada if man else 0
                qtd_restante = max(0, ext.quantidade_realizada - qtd_acumulada)
                TransferenciaManuseioBladder.objects.create(
                    extrusao=ext,
                    apontamento_manuseio=man,
                    fechamento_origem=fechamento,
                    turma_origem=turma_hoje,
                    turma_destino=turma_destino,
                    data_turno_origem=data_turno,
                    data_turno_destino=data_destino,
                    operador_transferiu=operador,
                    quantidade_extrusada=ext.quantidade_realizada,
                    quantidade_acumulada_manuseada=qtd_acumulada,
                    quantidade_restante=qtd_restante,
                    status='ENCAMINHADO',
                    observacoes=f"Transferência gerada no Fechamento do Turno ({turma_hoje})."
                )

    # Etapas de manuseio realizadas neste turno podem ter extrusão de outro dia.
    ApontamentoTurnoBladder.objects.filter(origem='MANUSEIO', data_turno=data_turno, fechamento__isnull=True).update(fechamento=fechamento)
    return fechamento


def garantir_usuario_noturno():
    """
    Provisionamento idempotente da conta dedicada do Turno Noturno Bladder.
    Cria ou atualiza usuário 'noturno_bladder' sem privilégios de staff/superuser
    e vinculado ao grupo restrito.
    """
    from django.contrib.auth.models import Group, User
    user, created = User.objects.get_or_create(
        username='noturno_bladder',
        defaults={
            'first_name': 'Turno Noturno',
            'last_name': 'Bladder',
            'is_active': True,
            'is_staff': False,
            'is_superuser': False,
        }
    )
    if not created:
        atualizar = False
        if user.first_name != 'Turno Noturno' or user.last_name != 'Bladder':
            user.first_name = 'Turno Noturno'
            user.last_name = 'Bladder'
            atualizar = True
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            atualizar = True
        if not user.is_active:
            user.is_active = True
            atualizar = True
        if atualizar:
            user.save()

    grupo, _ = Group.objects.get_or_create(name='Turno Noturno Bladder')
    if not user.groups.filter(id=grupo.id).exists():
        user.groups.add(grupo)

    return user


def ativar_estacao_noturna(usuario_ativou, request):
    """
    Ativa formalmente a Estação Noturna de Retiradas:
    - Valida permissão do operador que está ativando;
    - Cria SessaoNoturnaBladder com status ATIVA;
    - Encerra a sessão humana do operador diurno;
    - Autentica a identidade 'noturno_bladder';
    - Configura as chaves de sessão ('is_night_shift_session', 'night_shift_start_ts', 'sessao_noturna_id').
    """
    import time
    from django.contrib.auth import login as auth_login
    from .models import SessaoNoturnaBladder
    from .decorators import user_is_operador_bladder

    if not usuario_ativou or not usuario_ativou.is_authenticated or not user_is_operador_bladder(usuario_ativou):
        raise PermissionError("Apenas operadores autorizados do Bladder podem ativar a Estação Noturna.")

    # Encerra qualquer sessão noturna anterior ativa
    SessaoNoturnaBladder.objects.filter(status='ATIVA').update(
        status='ENCERRADA',
        data_hora_fim=timezone.now(),
        observacoes="Encerrada por nova ativação."
    )

    sessao = SessaoNoturnaBladder.objects.create(
        operador_ativou=usuario_ativou,
        data_hora_inicio=timezone.now(),
        status='ATIVA'
    )

    user_noturno = garantir_usuario_noturno()

    # Login da conta noturna
    auth_login(request, user_noturno)

    # Configuração de sessão
    request.session['is_night_shift_session'] = True
    request.session['night_shift_start_ts'] = time.time()
    request.session['sessao_noturna_id'] = sessao.id
    request.session['_last_human_activity'] = time.time()
    request.session.pop('_session_expired', None)
    request.session['bladder_welcome_seen'] = False

    return sessao


@transaction.atomic(using='default')
def saida_estoque_noturna(produto_id, lote, volume, request, sessao_noturna=None, idempotency_key=None):
    """
    Executa saída atômica de Bladders na Estação Noturna:
    - Valida saldo em estoque;
    - Preserva zeros à esquerda do Lote (string pura);
    - Volume > 0 e <= saldo;
    - Idempotência estrita;
    - Enfileira 1 linha na DR-201 (1 movimento = 1 lote + N volumes).
    """
    import uuid
    from .models import ProdutoBladder, MovimentacaoEstoqueBladder, SessaoNoturnaBladder
    from .decorators import user_is_noturno_bladder, user_is_operador_bladder

    user = request.user
    if not user or not user.is_authenticated:
        raise PermissionError("Usuário não autenticado.")
    if not user_is_noturno_bladder(user) and not user_is_operador_bladder(user):
        raise PermissionError("Apenas o Turno Noturno ou operadores autorizados podem registrar saídas noturnas.")

    try:
        qtd_vol = int(volume)
    except (ValueError, TypeError):
        raise ValueError("O volume deve ser um número inteiro positivo.")
    if qtd_vol <= 0:
        raise ValueError("O volume deve ser maior que zero.")

    lote_limpo = str(lote or "").strip()
    if not lote_limpo:
        raise ValueError("O lote é obrigatório.")

    if not idempotency_key:
        idempotency_key = f"noturno-{uuid.uuid4()}"

    existente = MovimentacaoEstoqueBladder.objects.filter(idempotency_key=idempotency_key).first()
    if existente:
        return existente

    p = ProdutoBladder.objects.select_for_update().get(pk=produto_id)
    if not p.ativo:
        raise ValueError(f"Produto {p.codigo} está inativo e não permite retiradas de estoque.")
    saldo_anterior = p.estoque_atual

    if saldo_anterior - qtd_vol < 0:
        raise ValueError(
            f"Saldo insuficiente para retirada. Estoque atual: {saldo_anterior} un, solicitado: {qtd_vol} un."
        )

    saldo_posterior = saldo_anterior - qtd_vol
    p.estoque_atual = saldo_posterior
    p.save(update_fields=['estoque_atual', 'updated_at'])

    hoje = timezone.localdate()
    sessao_id = sessao_noturna.id if sessao_noturna else (getattr(request, 'session', {}).get('sessao_noturna_id') if hasattr(request, 'session') and request.session else None)
    justificativa = f"Retirada noturna — Sessão #{sessao_id}" if sessao_id else "Retirada noturna"

    mov = MovimentacaoEstoqueBladder.objects.create(
        produto=p,
        tipo='SAIDA',
        quantidade=qtd_vol,
        saldo_anterior=saldo_anterior,
        saldo_posterior=saldo_posterior,
        usuario=user,
        turma='TURMA_A',
        data_turno=hoje,
        destino="Vulcanização — Consumo Noturno",
        lote_etiqueta=lote_limpo,
        justificativa=justificativa,
        idempotency_key=idempotency_key,
    )

    data_str = hoje.strftime('%d/%m/%Y')
    transaction.on_commit(lambda: disparar_sincronizacao_lote_dr201_async([mov.id], data_str, 'NOITE'))

    return mov


def encerrar_estacao_noturna(usuario_diurno, request):
    """
    Encerra a Estação Noturna e realiza a transição segura para o operador diurno:
    - Atualiza SessaoNoturnaBladder;
    - Loga o operador diurno;
    - Limpa chaves noturnas da sessão;
    - Marca 'bladder_welcome_seen' = False para direcionar a Boas-Vindas.
    """
    import time
    from django.contrib.auth import login as auth_login
    from .models import SessaoNoturnaBladder
    from .decorators import user_is_operador_bladder

    if not usuario_diurno or not usuario_diurno.is_authenticated or not user_is_operador_bladder(usuario_diurno):
        raise PermissionError("Usuário informado não possui autorização operacional no Setor de Bladder.")

    sessao_id = request.session.get('sessao_noturna_id')
    sessao = None
    if sessao_id:
        sessao = SessaoNoturnaBladder.objects.filter(id=sessao_id).first()
    if not sessao:
        sessao = SessaoNoturnaBladder.objects.filter(status='ATIVA').order_by('-data_hora_inicio').first()

    if sessao:
        sessao.status = 'ENCERRADA'
        sessao.data_hora_fim = timezone.now()
        sessao.operador_encerrou = usuario_diurno
        sessao.save(update_fields=['status', 'data_hora_fim', 'operador_encerrou'])

    # Login do operador diurno
    auth_login(request, usuario_diurno)

    # Limpeza de chaves
    request.session.pop('is_night_shift_session', None)
    request.session.pop('night_shift_start_ts', None)
    request.session.pop('sessao_noturna_id', None)
    request.session['_last_human_activity'] = time.time()
    request.session['bladder_welcome_seen'] = False

    return sessao


def calcular_proximo_turno_operacional(momento=None, data_referencia=None):
    """
    Calcula determinística e dinamicamente a próxima data e turma operacional.
    Leva em consideração:
    - timestamp real e timezone da fábrica;
    - horário configurado de término da escala (ConfiguracaoEscalaBladder.hora_fim);
    - horário configurado de início da escala (ConfiguracaoEscalaBladder.hora_inicio);
    - alternância 12x36 e eventuais ajustes excepcionais (AjusteEscalaExcepcionalBladder).

    Regra Crítica para Envios pós-18h e pré-06h:
    - Se o recado for criado antes de hora_inicio (ex: 05:30): o turno destinatário é o que começa HOJE às 06:00!
    - Se o recado for criado durante o turno ou após hora_fim (ex: 18:30): o turno destinatário é o próximo dia operacional!
    Retorna tupla: (data_proximo_turno, turma_proximo_turno, is_ajuste, motivo)
    """
    agora = momento or timezone.localtime(timezone.now())
    config = obter_configuracao_escala_ativa()
    hora_inicio = config.hora_inicio if config and config.hora_inicio else datetime.time(6, 0)
    hora_fim = config.hora_fim if config and config.hora_fim else datetime.time(18, 0)

    if data_referencia is None:
        if isinstance(agora, datetime.datetime):
            # Se for antes do início do expediente de hoje (ex: madrugada até 05:59):
            if agora.time() < hora_inicio:
                # O turno de destino é o expediente que se inicia HOJE
                turma_hoje, is_ajuste, motivo = calcular_turma_do_dia(agora.date())
                if turma_hoje in ['TURMA_A', 'TURMA_B']:
                    return agora.date(), turma_hoje, is_ajuste, motivo
            data_referencia = agora.date()
        else:
            data_referencia = agora

    dia_candidato = data_referencia + datetime.timedelta(days=1)
    limite_dias = 60  # Proteção contra loop infinito

    for _ in range(limite_dias):
        turma, is_ajuste, motivo = calcular_turma_do_dia(dia_candidato)
        if turma in ['TURMA_A', 'TURMA_B']:
            return dia_candidato, turma, is_ajuste, motivo
        dia_candidato += datetime.timedelta(days=1)

    turma_ref, _, _ = calcular_turma_do_dia(data_referencia)
    prox_turma = 'TURMA_B' if turma_ref == 'TURMA_A' else 'TURMA_A'
    return data_referencia + datetime.timedelta(days=1), prox_turma, False, None


@transaction.atomic(using='default')
def criar_mensagem_passagem_turno(
    autor,
    mensagem,
    tipo='INFORMATIVO',
    categoria='PRODUCAO',
    prioridade='NORMAL',
    data_turno_origem=None,
    ordem_producao=None,
    processo=None,
    maquina=None,
    produto=None,
    mensagem_origem=None
):
    """
    Cria uma mensagem de passagem de turno formal do Bladder.
    A turma de origem é calculada a partir da data de origem.
    A data e turma de destino são calculadas automaticamente para o próximo turno operacional
    respeitando horários após hora_fim e madrugada antes de hora_inicio.
    O operador não escolhe destinatário manual.
    """
    from .decorators import user_is_operador_bladder
    if not autor or not autor.is_authenticated or not user_is_operador_bladder(autor):
        raise PermissionError("Usuário não possui autorização para registrar recados no Setor de Bladder.")

    msg_texto = (mensagem or "").strip()
    if not msg_texto:
        raise ValueError("O conteúdo da mensagem é obrigatório.")

    if tipo not in ['INFORMATIVO', 'ACOMPANHAMENTO']:
        raise ValueError(f"Tipo de mensagem inválido: {tipo}")

    categorias_validas = ['PRODUCAO', 'EQUIPAMENTO', 'QUALIDADE', 'MATERIAL', 'SEGURANCA', 'OUTRO']
    if categoria not in categorias_validas:
        raise ValueError(f"Categoria inválida: {categoria}")

    prioridades_validas = ['NORMAL', 'IMPORTANTE', 'URGENTE']
    if prioridade not in prioridades_validas:
        raise ValueError(f"Prioridade inválida: {prioridade}")

    agora = timezone.localtime(timezone.now())
    config = obter_configuracao_escala_ativa()
    hora_inicio = config.hora_inicio if config and config.hora_inicio else datetime.time(6, 0)

    if data_turno_origem is None:
        if agora.time() < hora_inicio:
            # Se foi criado na madrugada antes das 06:00, o turno de origem foi o dia anterior
            data_turno_origem = agora.date() - datetime.timedelta(days=1)
        else:
            data_turno_origem = agora.date()

    turma_origem, _, _ = calcular_turma_do_dia(data_turno_origem)
    data_turno_destino, turma_destino, _, _ = calcular_proximo_turno_operacional(momento=agora, data_referencia=data_turno_origem)

    # Derivação de contexto da OP se fornecida
    if ordem_producao:
        if not processo:
            processo = ordem_producao.processo
        if not produto:
            produto = ordem_producao.produto
        if not maquina and processo and processo.maquina:
            maquina = processo.maquina
    elif processo and not maquina and processo.maquina:
        maquina = processo.maquina

    msg = MensagemPassagemTurnoBladder.objects.create(
        autor=autor,
        data_turno_origem=data_turno_origem,
        turma_origem=turma_origem,
        data_turno_destino=data_turno_destino,
        turma_destino=turma_destino,
        tipo=tipo,
        categoria=categoria,
        prioridade=prioridade,
        mensagem=msg_texto,
        ordem_producao=ordem_producao,
        processo=processo,
        maquina=maquina,
        produto=produto,
        status='ABERTA',
        mensagem_origem=mensagem_origem,
    )
    return msg


@transaction.atomic(using='default')
def editar_mensagem_passagem_turno(
    mensagem_id,
    usuario,
    novo_texto,
    novo_tipo=None,
    nova_categoria=None,
    nova_prioridade=None
):
    """
    Edita uma mensagem de passagem de turno existente mantendo o MESMO ID ativo.
    Grava o histórico imutável da versão anterior em HistoricoEdicaoMensagemTurnoBladder.
    Impede que a versão antiga continue aparecendo como um recado ativo separado.
    """
    from .decorators import user_is_lider_bladder, user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para editar recados no Setor de Bladder.")

    msg = MensagemPassagemTurnoBladder.objects.select_for_update().get(pk=mensagem_id)

    # Apenas o autor ou líder pode editar recados abertos
    if msg.autor != usuario and not user_is_lider_bladder(usuario):
        raise PermissionError("Apenas o autor ou a liderança podem editar este recado.")

    if msg.status != 'ABERTA':
        raise ValueError("Apenas recados abertos podem ser editados.")

    texto_antigo = msg.mensagem
    novo_texto = (novo_texto or "").strip()
    if not novo_texto:
        raise ValueError("O conteúdo da mensagem não pode ser vazio.")

    # Se o texto mudou, registra auditoria
    if texto_antigo != novo_texto:
        HistoricoEdicaoMensagemTurnoBladder.objects.create(
            mensagem=msg,
            texto_anterior=texto_antigo,
            texto_novo=novo_texto,
            usuario=usuario
        )

    msg.mensagem = novo_texto
    if novo_tipo:
        msg.tipo = novo_tipo
    if nova_categoria:
        msg.categoria = nova_categoria
    if nova_prioridade:
        msg.prioridade = nova_prioridade

    msg.editado_por = usuario
    msg.editado_em = timezone.now()
    msg.save(update_fields=['mensagem', 'tipo', 'categoria', 'prioridade', 'editado_por', 'editado_em', 'updated_at'])

    return msg


def registrar_ciencia_mensagem_turno(mensagem, usuario):
    """
    Registra ciência individual do usuário na mensagem de turno.
    Idempotente: o mesmo usuário não duplica registro de CIENTE.
    Não marca ciência para outros usuários.
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não autorizado a registrar ciência no Setor de Bladder.")

    acao_obj, created = AcaoMensagemTurnoBladder.objects.get_or_create(
        mensagem=mensagem,
        usuario=usuario,
        acao='CIENTE'
    )
    return acao_obj, created


@transaction.atomic(using='default')
def resolver_mensagem_acompanhamento(mensagem, usuario, observacao=""):
    """
    Marca uma mensagem do tipo ACOMPANHAMENTO como RESOLVIDA.
    Preserva histórico completo e registra a ação de resolução.
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não autorizado a resolver acompanhamentos no Setor de Bladder.")

    if mensagem.tipo != 'ACOMPANHAMENTO':
        raise ValueError("Apenas mensagens do tipo Acompanhamento podem ser resolvidas.")

    if mensagem.status != 'ABERTA':
        raise ValueError("Esta mensagem não está aberta para resolução.")

    obs = (observacao or "").strip()
    agora = timezone.now()

    mensagem.status = 'RESOLVIDA'
    mensagem.resolvido_por = usuario
    mensagem.resolvido_em = agora
    mensagem.observacao_resolucao = obs
    mensagem.save(update_fields=['status', 'resolvido_por', 'resolvido_em', 'observacao_resolucao', 'updated_at'])

    AcaoMensagemTurnoBladder.objects.create(
        mensagem=mensagem,
        usuario=usuario,
        acao='RESOLVIDO',
        observacao=obs
    )
    # Garante também registro de ciência
    AcaoMensagemTurnoBladder.objects.get_or_create(
        mensagem=mensagem,
        usuario=usuario,
        acao='CIENTE'
    )
    return mensagem


@transaction.atomic(using='default')
def repassar_mensagem_acompanhamento(mensagem, usuario, observacao=""):
    """
    Repassa um acompanhamento não resolvido para o próximo turno operacional.
    A mensagem original é marcada como REPASSADA e uma nova mensagem é criada
    com destino para o próximo turno da escala, vinculada através de mensagem_origem
    (preservando a cadeia A -> B -> A...).
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não autorizado a repassar recados no Setor de Bladder.")

    if mensagem.tipo != 'ACOMPANHAMENTO':
        raise ValueError("Apenas mensagens do tipo Acompanhamento podem ser repassadas.")

    if mensagem.status != 'ABERTA':
        raise ValueError("Esta mensagem não está aberta para repasse.")

    obs = (observacao or "").strip()
    agora = timezone.now()

    # 1. Encerra a mensagem atual como REPASSADA
    mensagem.status = 'REPASSADA'
    mensagem.repassado_por = usuario
    mensagem.repassado_em = agora
    mensagem.observacao_repasse = obs
    mensagem.save(update_fields=['status', 'repassado_por', 'repassado_em', 'observacao_repasse', 'updated_at'])

    AcaoMensagemTurnoBladder.objects.create(
        mensagem=mensagem,
        usuario=usuario,
        acao='REPASSADO',
        observacao=obs
    )
    AcaoMensagemTurnoBladder.objects.get_or_create(
        mensagem=mensagem,
        usuario=usuario,
        acao='CIENTE'
    )

    # 2. Calcula próximo turno operacional de destino a partir da data de recebimento
    data_origem_repasse = mensagem.data_turno_destino
    turma_origem_repasse = mensagem.turma_destino
    prox_data_destino, prox_turma_destino, _, _ = calcular_proximo_turno_operacional(momento=agora, data_referencia=data_origem_repasse)

    texto_repassado = mensagem.mensagem
    if obs:
        autor_repasse = usuario.get_full_name() or usuario.username
        texto_repassado = f"{mensagem.mensagem}\n\n[Repasse por {autor_repasse}]: {obs}"

    nova_mensagem = MensagemPassagemTurnoBladder.objects.create(
        autor=usuario,
        data_turno_origem=data_origem_repasse,
        turma_origem=turma_origem_repasse,
        data_turno_destino=prox_data_destino,
        turma_destino=prox_turma_destino,
        tipo='ACOMPANHAMENTO',
        categoria=mensagem.categoria,
        prioridade=mensagem.prioridade,
        mensagem=texto_repassado,
        ordem_producao=mensagem.ordem_producao,
        processo=mensagem.processo,
        maquina=mensagem.maquina,
        produto=mensagem.produto,
        status='ABERTA',
        mensagem_origem=mensagem,
    )
    return nova_mensagem


def obter_mensagens_recebidas_turno(data_turno=None, turma=None, usuario=None, apenas_ativas=True):
    """
    Retorna a lista de mensagens recebidas para a data/turma informada.
    Ordenação canônica:
    1. Urgentes primeiro
    2. Importantes em seguida
    3. Normais por último
    4. Mais recentes (-created_at)

    Se apenas_ativas=True:
    - Oculta recados informativos expirados visualmente (> 48h);
    - Oculta recados com status 'REPASSADA' (estes pertencem ao histórico/cadeia).
    Cada mensagem recebe o atributo `usuario_ciente` se usuario for informado.
    """
    if data_turno is None:
        agora = timezone.localtime(timezone.now())
        data_turno = agora.date()

    if turma is None:
        turma, _, _ = calcular_turma_do_dia(data_turno)

    qs = MensagemPassagemTurnoBladder.objects.filter(
        Q(data_turno_destino=data_turno, turma_destino=turma) |
        Q(data_turno_destino__lt=data_turno, turma_destino=turma, status='ABERTA')
    ).select_related(
        'autor', 'ordem_producao', 'processo', 'maquina', 'produto',
        'resolvido_por', 'repassado_por', 'editado_por', 'mensagem_origem'
    ).prefetch_related(
        'acoes__usuario', 'historico_edicoes'
    ).annotate(
        peso_prioridade=Case(
            When(prioridade='URGENTE', then=Value(1)),
            When(prioridade='IMPORTANTE', then=Value(2)),
            default=Value(3),
            output_field=IntegerField()
        )
    ).order_by('peso_prioridade', '-created_at')

    if apenas_ativas:
        qs = qs.exclude(status='REPASSADA')

    mensagens_lista = []
    agora = timezone.now()
    limite_expiracao_informativo = agora - datetime.timedelta(hours=48)

    for m in qs:
        if apenas_ativas and m.tipo == 'INFORMATIVO' and m.created_at < limite_expiracao_informativo:
            continue
        mensagens_lista.append(m)

    if usuario and usuario.is_authenticated:
        for m in mensagens_lista:
            m.usuario_ciente = any(a.usuario_id == usuario.id and a.acao == 'CIENTE' for a in m.acoes.all())
    else:
        for m in mensagens_lista:
            m.usuario_ciente = False

    return mensagens_lista


# ==============================================================================
# MOTOR DO ESTOQUE DE BLADDERS ACABADOS (LEDGER, SEMÁFORO E DR-201)
# ==============================================================================

def validar_quantidade_volumes(quantidade):
    """Não trunca frações nem assume uma unidade para entradas inválidas."""
    if isinstance(quantidade, bool) or not isinstance(quantidade, (int, str)):
        raise ValueError("Informe uma quantidade inteira de volumes maior que zero.")
    if isinstance(quantidade, str):
        quantidade = quantidade.strip()
        if not quantidade.isdecimal():
            raise ValueError("Informe uma quantidade inteira de volumes maior que zero.")
    qtd = int(quantidade)
    if qtd <= 0:
        raise ValueError("Informe uma quantidade inteira de volumes maior que zero.")
    return qtd


def normalizar_lote_movimentacao(lote_etiqueta=None, lotes=None):
    """Aceita o campo único ou o alias legado, sem descartar lotes extras."""
    if isinstance(lotes, str):
        lotes = [lotes]
    if lotes is not None and (not isinstance(lotes, (list, tuple)) or len(lotes) > 1):
        raise ValueError("Informe somente um lote por movimentação.")
    lote_alias = lotes[0] if lotes else None
    if lote_etiqueta is not None and lote_alias is not None:
        if str(lote_etiqueta).strip() != str(lote_alias).strip():
            raise ValueError("Informe somente um lote por movimentação.")
    lote = lote_etiqueta if lote_etiqueta is not None else lote_alias
    if not isinstance(lote, str) or not lote.strip():
        raise ValueError("Informe o número do lote da produção.")
    lote = lote.strip()
    if len(lote) > 60:
        raise ValueError("O número do lote deve conter no máximo 60 caracteres.")
    return lote


@repetir_concorrencia
@transaction.atomic(using='default')
def registrar_entrada_estoque(
    produto,
    quantidade,
    usuario,
    turma='TURMA_A',
    destino=None,
    op=None,
    lote_etiqueta=None,
    data_turno=None,
    justificativa="",
    idempotency_key=None,
    disparar_sync=True
):
    """
    Registra entrada física conferida de Bladders Acabados no estoque.
    A entrada só acontece quando as peças estiverem fisicamente verificadas e armazenadas.
    Conclusão da OP não gera entrada automática.
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para movimentar estoque no Setor de Bladder.")

    qtd = validar_quantidade_volumes(quantidade)
    lote_etiqueta = normalizar_lote_movimentacao(lote_etiqueta)

    # UPDATE obtém lock de escrita também no SQLite; no MySQL serializa a linha.
    ProdutoBladder.objects.using('default').filter(pk=produto.pk).update(updated_at=F('updated_at'))
    p = ProdutoBladder.objects.using('default').select_for_update().get(pk=produto.pk)
    destino_efetivo = destino or "Estoque Central Bladder"
    if idempotency_key:
        existente = MovimentacaoEstoqueBladder.objects.using('default').select_for_update().filter(idempotency_key=str(idempotency_key)).first()
        if existente:
            if (existente.tipo, existente.produto_id, existente.quantidade, existente.lote_etiqueta, existente.destino) != (
                'ENTRADA', p.pk, qtd, lote_etiqueta, destino_efetivo
            ):
                raise ValueError('Esta chave de envio já pertence a outra movimentação.')
            existente._idempotent_replay = True
            return existente

    janela = max(0, int(getattr(settings, 'BLADDER_DUPLICATE_ENTRY_WINDOW_SECONDS', 60)))
    agora = timezone.now()
    # Em entradas, destino contém origem/entregador; o estoque físico é único.
    anterior = MovimentacaoEstoqueBladder.objects.using('default').filter(
        produto=p, tipo='ENTRADA', quantidade=qtd, lote_etiqueta=lote_etiqueta,
        data_hora__gte=agora - datetime.timedelta(seconds=janela), data_hora__lte=agora,
    ).select_for_update().select_related('usuario').order_by('-data_hora', '-pk').first() if janela else None
    if anterior:
        horario = timezone.localtime(anterior.data_hora).strftime('%H:%M:%S')
        responsavel = anterior.usuario.get_full_name() or anterior.usuario.username
        raise ValueError(
            f'Possível lançamento duplicado. Uma entrada com os mesmos dados foi registrada recentemente. '
            f'Modelo: {p.codigo}. Lote: {lote_etiqueta}. Quantidade: {qtd} volumes. '
            f'Horário anterior: {horario}. Responsável: {responsavel}. '
            'Esta movimentação não foi registrada. Confira o histórico de movimentações.'
        )
    saldo_anterior = p.estoque_atual
    saldo_posterior = saldo_anterior + qtd
    p.estoque_atual = saldo_posterior
    p.save(update_fields=['estoque_atual', 'updated_at'])

    hoje = data_turno if data_turno else timezone.localdate()
    mov = MovimentacaoEstoqueBladder.objects.create(
        produto=p,
        tipo='ENTRADA',
        quantidade=qtd,
        saldo_anterior=saldo_anterior,
        saldo_posterior=saldo_posterior,
        usuario=usuario,
        turma=turma,
        data_turno=hoje,
        destino=destino_efetivo,
        ordem_producao=op,
        lote_etiqueta=lote_etiqueta,
        justificativa=justificativa,
        idempotency_key=idempotency_key,
    )
    if disparar_sync:
        transaction.on_commit(lambda: disparar_sincronizacao_dr201_async(mov.id))
    return mov


@transaction.atomic(using='default')
def registrar_saida_estoque(
    produto,
    quantidade,
    usuario,
    turma='TURMA_A',
    destino="",
    lote_etiqueta=None,
    data_turno=None,
    justificativa="",
    idempotency_key=None,
    disparar_sync=True
):
    """
    Registra saída de Bladders Acabados do estoque para consumo (ex: Vulcanização).
    Bloqueia estritamente estoque negativo.
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para movimentar estoque no Setor de Bladder.")

    qtd = validar_quantidade_volumes(quantidade)
    lote_etiqueta = normalizar_lote_movimentacao(lote_etiqueta)

    dest = (destino or "").strip()

    if idempotency_key:
        existente = MovimentacaoEstoqueBladder.objects.filter(idempotency_key=idempotency_key).first()
        if existente:
            return existente

    p = ProdutoBladder.objects.select_for_update().get(pk=produto.pk)
    saldo_anterior = p.estoque_atual

    if saldo_anterior - qtd < 0:
        raise ValueError(
            f"Saldo insuficiente para retirada. Estoque atual: {saldo_anterior} un, solicitado: {qtd} un. "
            "Não é permitido saldo negativo no estoque."
        )

    saldo_posterior = saldo_anterior - qtd
    p.estoque_atual = saldo_posterior
    p.save(update_fields=['estoque_atual', 'updated_at'])

    hoje = data_turno if data_turno else timezone.localdate()
    mov = MovimentacaoEstoqueBladder.objects.create(
        produto=p,
        tipo='SAIDA',
        quantidade=qtd,
        saldo_anterior=saldo_anterior,
        saldo_posterior=saldo_posterior,
        usuario=usuario,
        turma=turma,
        data_turno=hoje,
        destino=dest,
        lote_etiqueta=lote_etiqueta,
        justificativa=justificativa,
        idempotency_key=idempotency_key,
    )
    if disparar_sync:
        transaction.on_commit(lambda: disparar_sincronizacao_dr201_async(mov.id))
    return mov


@transaction.atomic(using='default')
def registrar_ajuste_estoque(
    produto,
    novo_saldo,
    usuario,
    turma='LIDERANCA',
    justificativa=""
):
    """
    Ajuste formal e auditado de inventário de Bladders Acabados.
    Ação exclusiva da liderança.
    Registra saldo anterior, novo saldo, diferença e justificativa obrigatória.
    """
    from .decorators import user_is_lider_bladder
    if not usuario or not usuario.is_authenticated or not user_is_lider_bladder(usuario):
        raise PermissionError("Ajustes de inventário são de acesso exclusivo da Liderança do Setor de Bladder.")

    just = (justificativa or "").strip()
    if len(just) < 5:
        raise ValueError("A justificativa do ajuste de inventário é obrigatória (mínimo de 5 caracteres).")

    saldo_ajustado = int(novo_saldo)
    if saldo_ajustado < 0:
        raise ValueError("O novo saldo de estoque não pode ser negativo.")

    p = ProdutoBladder.objects.select_for_update().get(pk=produto.pk)
    saldo_anterior = p.estoque_atual
    diferenca = saldo_ajustado - saldo_anterior

    if diferenca == 0:
        raise ValueError("O novo saldo informado é idêntico ao saldo atual. Nenhum ajuste necessário.")

    p.estoque_atual = saldo_ajustado
    p.save(update_fields=['estoque_atual', 'updated_at'])

    hoje = timezone.localdate()
    mov = MovimentacaoEstoqueBladder.objects.create(
        produto=p,
        tipo='AJUSTE',
        quantidade=abs(diferenca),
        saldo_anterior=saldo_anterior,
        saldo_posterior=saldo_ajustado,
        usuario=usuario,
        turma=turma,
        data_turno=hoje,
        justificativa=f"{just} (Diferença: {'+' if diferenca > 0 else ''}{diferenca} un)",
    )
    return mov


@repetir_concorrencia
@transaction.atomic(using='default')
def registrar_movimentacao_multipla_estoque(
    produto,
    tipo,
    quantidade,
    usuario,
    lotes=None,
    destino="",
    justificativa="",
    data_turno=None,
    turno_str=None,
    turma='TURMA_A',
    disparar_sync=True,
    lote_etiqueta=None,
    idempotency_key=None,
):
    """
    Registra um lote com N volumes em uma única movimentação e uma linha DR-201.
    Mantém o retorno legado ([movimentação], saldo) e o alias de lote único.
    Os serviços de entrada/saída preservam autorização, atomicidade e saldo não negativo.
    """
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para movimentar estoque no Setor de Bladder.")

    qtd = validar_quantidade_volumes(quantidade)
    lote = normalizar_lote_movimentacao(lote_etiqueta, lotes)

    tipo_upper = str(tipo).strip().upper()
    if tipo_upper not in ('ENTRADA', 'SAIDA'):
        raise ValueError(f"Tipo de movimentação inválido: {tipo}")

    hoje = data_turno if data_turno else timezone.localdate()
    registrar = registrar_entrada_estoque if tipo_upper == 'ENTRADA' else registrar_saida_estoque
    mov = registrar(
        produto=produto,
        quantidade=qtd,
        usuario=usuario,
        turma=turma,
        destino=(destino or "").strip(),
        lote_etiqueta=lote,
        justificativa=(justificativa or "").strip(),
        data_turno=hoje,
        disparar_sync=False,
        **({'idempotency_key': idempotency_key} if tipo_upper == 'ENTRADA' else {}),
    )

    if disparar_sync and not getattr(mov, '_idempotent_replay', False):
        data_str = hoje.strftime('%d/%m/%Y')
        t_str = turno_str if turno_str else ('MANHÃ' if 6 <= timezone.localtime().hour < 18 else 'NOITE')
        mov_ids = [mov.id]
        transaction.on_commit(lambda: disparar_sincronizacao_lote_dr201_async(mov_ids, data_str, t_str))

    return [mov], mov.saldo_posterior


def obter_resumo_estoque_bladders():
    """
    Retorna o catálogo completo de ProdutoBladder enriquecido com dados de estoque:
    - Estoque atual
    - Estoque mínimo
    - Situação semafórica (Crítico, Atenção, Normal, Não configurado)
    - Cobertura em dias
    - Sugestão de OP
    """
    produtos = ProdutoBladder.objects.filter(ativo=True, codigo__startswith='BLA').order_by('codigo')
    resumo = []
    total_estoque = 0
    total_criticos = 0
    total_atencao = 0
    total_normais = 0

    for p in produtos:
        sit = p.situacao_estoque
        if sit == 'CRITICO':
            total_criticos += 1
        elif sit == 'ATENCAO':
            total_atencao += 1
        elif sit == 'NORMAL':
            total_normais += 1

        total_estoque += p.estoque_atual
        resumo.append({
            'produto': p,
            'codigo': p.codigo,
            'medida': p.medida,
            'descricao': p.descricao,
            'estoque_atual': p.estoque_atual,
            'estoque_minimo': p.estoque_minimo,
            'situacao': sit,
            'situacao_display': p.situacao_estoque_display,
            'situacao_cor': p.situacao_estoque_cor,
            'cobertura_dias': p.cobertura_dias(dias=30),
            'sugestao_op': p.sugestao_op,
        })

    return {
        'itens': resumo,
        'total_produtos': len(resumo),
        'total_estoque': total_estoque,
        'total_pecas': total_estoque,
        'total_criticos': total_criticos,
        'criticos': total_criticos,
        'total_atencao': total_atencao,
        'atencao': total_atencao,
        'total_normais': total_normais,
        'normais': total_normais,
    }


# ==============================================================================
# AUDITORIA E RECONCILIAÇÃO DA PLANILHA DR-201 (GOOGLE SHEETS API)
# ==============================================================================

def auditar_planilha_dr201():
    """
    Realiza leitura somente-leitura da planilha DR-201 via Google Sheets API.
    Reconcilia modelos com ProdutoBladder e calcula estatísticas de movimentação.
    Não grava nem modifica nada no Google Sheets.
    """
    cred_path = os.path.join(settings.BASE_DIR, 'credentials.json')
    if not os.path.exists(cred_path):
        return {
            'sucesso': False,
            'erro': "Arquivo credentials.json não encontrado na raiz do projeto.",
        }

    try:
        import gspread
        gc = gspread.service_account(filename=cred_path)
        sh = gc.open_by_key('1lMXlQIpxTIkTYC0kCQir029Vrvb2M1l4hWvbxvDv0YM')
        ws = sh.worksheet('DR201')
        all_values = ws.get_all_values()
    except Exception as e:
        logger.warning(f"Falha ao conectar à API Google Sheets para DR-201: {e}")
        return {
            'sucesso': False,
            'erro': f"Erro ao acessar Google Sheets: {str(e)}",
        }

    if not all_values:
        return {'sucesso': False, 'erro': "A planilha DR-201 está vazia."}

    header = all_values[0]
    rows = all_values[1:]

    modelos_catalogo = {p.codigo: p for p in ProdutoBladder.objects.all()}
    stats_por_modelo = {}
    for cod in sorted(modelos_catalogo.keys()):
        stats_por_modelo[cod] = {
            'codigo': cod,
            'produto': modelos_catalogo[cod],
            'entradas': 0,
            'saidas': 0,
            'saldo_calculado': 0,
            'lotes_distintos': set(),
        }

    total_entradas = 0
    total_saidas = 0
    total_linhas_validas = 0
    linhas_vazias = 0
    modelos_desconhecidos = {}

    for r in rows:
        if not r or not any(r):
            linhas_vazias += 1
            continue

        total_linhas_validas += 1
        dest = r[4].strip() if len(r) > 4 else ""
        lote = r[6].strip() if len(r) > 6 else ""
        mod = r[7].strip() if len(r) > 7 else ""
        # Registros antigos eram unitários e tinham texto livre/vazio em I.
        volumes = r[8].strip() if len(r) > 8 else ""
        quantidade = int(volumes) if volumes.isdecimal() and int(volumes) > 0 else 1

        if mod not in stats_por_modelo:
            if mod not in modelos_desconhecidos:
                modelos_desconhecidos[mod] = {'entradas': 0, 'saidas': 0}
            if 'Entrada' in dest:
                modelos_desconhecidos[mod]['entradas'] += quantidade
            else:
                modelos_desconhecidos[mod]['saidas'] += quantidade
            continue

        item = stats_por_modelo[mod]
        if lote:
            item['lotes_distintos'].add(lote)

        if 'Entrada' in dest:
            item['entradas'] += quantidade
            total_entradas += quantidade
        elif 'Saída' in dest:
            item['saidas'] += quantidade
            total_saidas += quantidade

    tabela_reconciliacao = []
    for cod, st in sorted(stats_por_modelo.items()):
        saldo = st['entradas'] - st['saidas']
        st['saldo_calculado'] = saldo
        st['total_lotes'] = len(st['lotes_distintos'])
        tabela_reconciliacao.append({
            'codigo': cod,
            'produto_nome': st['produto'].codigo_com_medida,
            'entradas': st['entradas'],
            'saidas': st['saidas'],
            'saldo_calculado': saldo,
            'estoque_atual_django': st['produto'].estoque_atual,
            'estoque_minimo_django': st['produto'].estoque_minimo,
            'situacao': "Correspondência confirmada",
        })

    return {
        'sucesso': True,
        'total_linhas': len(all_values),
        'linhas_validas': total_linhas_validas,
        'linhas_vazias': linhas_vazias,
        'total_entradas': total_entradas,
        'total_saidas': total_saidas,
        'saldo_geral_calculado': total_entradas - total_saidas,
        'modelos_desconhecidos': modelos_desconhecidos,
        'tabela_reconciliacao': tabela_reconciliacao,
        'alerta_consistencia': "Atenção: A planilha DR-201 consiste em um formulário de registros de leitura de etiquetas. Alguns modelos (ex: BLA003) apresentam mais saídas que entradas devido a movimentações anteriores ao formulário. O saldo de referência deve ser validado pela liderança.",
    }


_dr201_sync_lock = threading.Lock()


def sincronizar_lote_movimentacoes_dr201(movimentacoes_ids, data_turno_str=None, turno_str=None):
    """
    Sincroniza uma lista de movimentações físicas de estoque com a planilha DR-201 (Google Sheets).
    Utiliza append server-side (insert_data_option='INSERT_ROWS') para delegar a escolha da próxima
    linha ao Google Sheets de forma atômica no servidor, eliminando condições de corrida com
    threads paralelas ou com submissões concorrentes do Google Forms.
    Utiliza _dr201_sync_lock para serialização e proteção de idempotência intra-processo.
    """
    from django.db import close_old_connections
    close_old_connections()

    with _dr201_sync_lock:
        close_old_connections()
        from .models import MovimentacaoEstoqueBladder

        movs = list(MovimentacaoEstoqueBladder.objects.filter(
            id__in=movimentacoes_ids,
            sincronizado_dr201=False,
            tipo__in=['ENTRADA', 'SAIDA']
        ).select_related('produto', 'usuario').order_by('id'))

        if not movs:
            logger.info(f"DR201 sync ignorado | mov_ids={movimentacoes_ids} já sincronizados ou inexistentes.")
            return True, "Nenhuma movimentação pendente para sincronizar."

        cred_path = os.path.join(settings.BASE_DIR, 'credentials.json')
        if not os.path.exists(cred_path):
            erro = "Arquivo credentials.json não encontrado na raiz do projeto."
            logger.error(f"DR201 sync FALHA | mov_ids={[m.id for m in movs]} | erro={erro}")
            for m in movs:
                m.erro_sincronizacao_dr201 = erro
                m.save(update_fields=['erro_sincronizacao_dr201'])
            return False, erro

        try:
            import gspread
            gc = gspread.service_account(filename=cred_path)
            sh = gc.open_by_key('1lMXlQIpxTIkTYC0kCQir029Vrvb2M1l4hWvbxvDv0YM')
            ws = sh.worksheet('DR201')

            novas_linhas = []
            agora_str = timezone.localtime().strftime('%d/%m/%Y %H:%M:%S')

            for m in movs:
                # Data
                if data_turno_str:
                    d_str = data_turno_str
                else:
                    d_str = m.data_turno.strftime('%d/%m/%Y')

                # Turno
                if turno_str:
                    t_str = turno_str
                else:
                    hora_local = timezone.localtime(m.data_hora).hour
                    t_str = 'MANHÃ' if 6 <= hora_local < 18 else 'NOITE'

                # Responsável Bladder (operador do sistema)
                nome_completo = m.usuario.get_full_name().strip()
                responsavel_nome = (nome_completo or m.usuario.first_name or m.usuario.username).strip().upper()

                # Destino & Responsável Retirada
                if m.tipo == 'ENTRADA':
                    destino_texto = 'Entrada de bladder para estoque'
                    responsavel_retirada = ""
                else:  # SAIDA
                    destino_texto = 'Saída de bladder para produção'
                    responsavel_retirada = (m.destino or "").strip().upper()

                lote_val = (m.lote_etiqueta or "").strip()
                modelo_val = m.produto.codigo

                novas_linhas.append([
                    agora_str,            # Col A: Carimbo de data/hora
                    d_str,                # Col B: Data
                    t_str,                # Col C: Turno
                    responsavel_nome,     # Col D: Responsável Bladder
                    destino_texto,        # Col E: Destino
                    responsavel_retirada, # Col F: Responsável pela retirada
                    lote_val,             # Col G: Lote do Bladder Vulcanizado
                    modelo_val,           # Col H: Modelo Bladder
                    m.quantidade,         # Col I: Volumes (antiga coluna Observações)
                    "",                   # Col J: Foto da etiqueta
                ])

            # Inserção server-side atômica no Google Sheets (NÃO calcula próxima linha no Python)
            response = ws.append_rows(
                novas_linhas,
                value_input_option='USER_ENTERED',
                insert_data_option='INSERT_ROWS',
                table_range='A:J',
                include_values_in_response=True,
            )

            # Rastreabilidade e log do range atualizado retornado pela API
            updates = response.get('updates', {}) if isinstance(response, dict) else {}
            updated_range = updates.get('updatedRange') or (response.get('tableRange') if isinstance(response, dict) else '') or f"{len(novas_linhas)} linha(s)"

            agora = timezone.now()
            with transaction.atomic():
                for m in movs:
                    m.sincronizado_dr201 = True
                    m.data_sincronizacao_dr201 = agora
                    m.erro_sincronizacao_dr201 = None
                    m.save(update_fields=['sincronizado_dr201', 'data_sincronizacao_dr201', 'erro_sincronizacao_dr201'])

            mov_ids = [m.id for m in movs]
            logger.info(f"DR201 sync OK | mov_ids={mov_ids} | rows={len(novas_linhas)} | range={updated_range}")
            return True, f"{len(novas_linhas)} linha(s) adicionada(s) à DR-201 com sucesso no range {updated_range}."

        except Exception as e:
            mov_ids = [m.id for m in movs]
            logger.error(f"DR201 sync FALHA | mov_ids={mov_ids} | rows={len(movs)} | erro={e}")
            with transaction.atomic():
                for m in movs:
                    m.sincronizado_dr201 = False
                    m.erro_sincronizacao_dr201 = str(e)[:500]
                    m.save(update_fields=['sincronizado_dr201', 'erro_sincronizacao_dr201'])
            return False, str(e)
        finally:
            close_old_connections()


def disparar_sincronizacao_lote_dr201_async(movimentacoes_ids, data_turno_str=None, turno_str=None):
    """
    Dispara a sincronização de um lote de movimentações em segundo plano (background thread).
    Garante que a resposta HTTP do operador seja instantânea (<50ms) sem travar a interface.
    """
    thread = threading.Thread(
        target=sincronizar_lote_movimentacoes_dr201,
        args=(movimentacoes_ids, data_turno_str, turno_str),
        daemon=True
    )
    thread.start()
    return thread


def sincronizar_movimentacao_dr201(movimentacao):
    """Sincroniza uma única movimentação (retrocompatibilidade)."""
    if isinstance(movimentacao, (int, str)):
        mov_id = int(movimentacao)
    else:
        mov_id = movimentacao.id
    return sincronizar_lote_movimentacoes_dr201([mov_id])


def disparar_sincronizacao_dr201_async(movimentacao_id):
    """Dispara sincronização individual em segundo plano."""
    disparar_sincronizacao_lote_dr201_async([movimentacao_id])


def sincronizar_movimentacoes_pendentes_dr201():
    """
    Sincroniza em lote todas as movimentações de ENTRADA ou SAIDA pendentes de replicação na DR-201.
    Utilizado para contingência ou reprocessamento caso ocorra instabilidade temporária de rede.
    """
    from .models import MovimentacaoEstoqueBladder

    pendentes_ids = list(MovimentacaoEstoqueBladder.objects.filter(
        tipo__in=['ENTRADA', 'SAIDA'],
        sincronizado_dr201=False
    ).values_list('id', flat=True))

    total = len(pendentes_ids)
    if total == 0:
        return {'total': 0, 'sucessos': 0, 'falhas': 0}

    sucesso, msg = sincronizar_lote_movimentacoes_dr201(pendentes_ids)
    if sucesso:
        return {'total': total, 'sucessos': total, 'falhas': 0}
    else:
        return {'total': total, 'sucessos': 0, 'falhas': total}


# ==============================================================================
# ATIVIDADES OPERACIONAIS FLEXÍVEIS DO TURNO
# ==============================================================================

def obter_atividades_operacionais_turno(data_turno=None, turma=None):
    """Retorna as atividades operacionais registradas para a escala do turno."""
    if data_turno is None:
        data_turno = timezone.localdate()
    if turma is None:
        turma, _, _ = calcular_turma_do_dia(data_turno)

    return AtividadeTurnoBladder.objects.filter(
        data_turno=data_turno,
        turma=turma
    ).select_related(
        'tipo_atividade', 'processo', 'maquina', 'produto', 'criado_por', 'concluido_por'
    ).order_by('status', 'tipo_atividade__ordem_exibicao')


@transaction.atomic(using='default')
def criar_atividade_operacional_turno(
    tipo_atividade,
    usuario,
    data_turno=None,
    turma=None,
    processo=None,
    maquina=None,
    produto=None,
    quantidade=None,
    observacao=None
):
    """Cria uma atividade operacional no turno respeitando os campos configurados."""
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para criar atividades no Setor de Bladder.")

    if data_turno is None:
        data_turno = timezone.localdate()
    if turma is None:
        turma, _, _ = calcular_turma_do_dia(data_turno)

    if tipo_atividade.exige_quantidade and (quantidade is None or int(quantidade) <= 0):
        raise ValueError("A quantidade é obrigatória para este tipo de atividade.")

    if tipo_atividade.exige_modelo and not produto:
        raise ValueError("O modelo de Bladder é obrigatório para este tipo de atividade.")

    if tipo_atividade.exige_observacao and not (observacao or "").strip():
        raise ValueError("A observação/relato é obrigatória para este tipo de atividade.")

    atv = AtividadeTurnoBladder.objects.create(
        tipo_atividade=tipo_atividade,
        data_turno=data_turno,
        turma=turma,
        processo=processo,
        maquina=maquina,
        produto=produto,
        quantidade=quantidade,
        observacao=(observacao or "").strip(),
        criado_por=usuario,
        status='PENDENTE'
    )
    return atv


@transaction.atomic(using='default')
def concluir_atividade_operacional_turno(atividade_id, usuario, observacao=None):
    """Marca uma atividade operacional como CONCLUÍDA com timestamp e usuário."""
    from .decorators import user_is_operador_bladder
    if not usuario or not usuario.is_authenticated or not user_is_operador_bladder(usuario):
        raise PermissionError("Usuário não possui autorização para concluir atividades no Setor de Bladder.")

    atv = AtividadeTurnoBladder.objects.select_for_update().get(pk=atividade_id)
    if atv.status == 'CONCLUIDA':
        return atv

    atv.status = 'CONCLUIDA'
    atv.concluido_por = usuario
    atv.concluido_em = timezone.now()
    if observacao and observacao.strip():
        obs_limpa = observacao.strip()
        if atv.observacao:
            atv.observacao = f"{atv.observacao}\n[Conclusão]: {obs_limpa}"
        else:
            atv.observacao = obs_limpa
    atv.save(update_fields=['status', 'concluido_por', 'concluido_em', 'observacao', 'updated_at'])
    return atv


# ==============================================================================
# RESUMO MATINAL DE ESTOQUE VIA WHATSAPP (REUTILIZAÇÃO DE BAILEYS NODE.JS)
# ==============================================================================

def gerar_texto_resumo_estoque_whatsapp():
    """
    Compõe a mensagem textual formatada para WhatsApp contendo:
    - Modelos em situação crítica
    - Modelos em atenção
    - Estoque atual e estoque mínimo
    - Cobertura estimada em dias
    """
    resumo = obter_resumo_estoque_bladders()
    hoje = timezone.localdate().strftime('%d/%m/%Y')

    linhas = [
        "🏭 *SETOR DE FABRICAÇÃO DE BLADDERS*",
        f"📊 *RESUMO MATINAL DE ESTOQUE — {hoje}*",
        "----------------------------------------",
    ]

    criticos = [i for i in resumo['itens'] if i['situacao'] == 'CRITICO']
    atencao = [i for i in resumo['itens'] if i['situacao'] == 'ATENCAO']
    normais = [i for i in resumo['itens'] if i['situacao'] == 'NORMAL']

    if criticos:
        linhas.append("\n🚨 *MODELOS EM SITUAÇÃO CRÍTICA:*")
        for c in criticos:
            cob_str = f"{c['cobertura_dias']} dias" if c['cobertura_dias'] is not None else "Histórico insuficiente"
            linhas.append(f"• *{c['codigo']}* ({c['medida']}): *{c['estoque_atual']} un* (Mín: {c['estoque_minimo']}) | Cob: {cob_str}")
    else:
        linhas.append("\n✅ Nenhum modelo em situação crítica hoje.")

    if atencao:
        linhas.append("\n⚠️ *MODELOS EM ATENÇÃO:*")
        for a in atencao:
            cob_str = f"{a['cobertura_dias']} dias" if a['cobertura_dias'] is not None else "Histórico insuficiente"
            linhas.append(f"• *{a['codigo']}* ({a['medida']}): *{a['estoque_atual']} un* (Mín: {a['estoque_minimo']}) | Cob: {cob_str}")

    linhas.append("\n📈 *ESTATÍSTICAS GERAIS:*")
    linhas.append(f"• Total de Bladders Acabados em Estoque: *{resumo['total_estoque']} un*")
    linhas.append(f"• Modelos Seguros: *{len(normais)}* / {resumo['total_produtos']}")
    linhas.append("\n_Mensagem automática gerada pelo Painel de Manutenção & PCP Bladder._")

    return "\n".join(linhas)


def enviar_resumo_whatsapp_estoque(dry_run=False):
    """Entrada compatível com o comando existente; regras em bladder.whatsapp."""
    from .whatsapp import enviar_resumo
    return enviar_resumo(dry_run=dry_run)

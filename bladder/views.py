import calendar
import datetime
from django.db import transaction
from django.core.paginator import Paginator
from django.db.models import Sum, Count, Q, Case, When, Value, IntegerField, Exists, OuterRef
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone

from .models import (
    ProcessoBladder,
    ConfiguracaoEscalaBladder,
    AjusteEscalaExcepcionalBladder,
    FuncionarioApoioBladder,
    ProdutoBladder,
    RecursoBladder,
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
    ConfiguracaoWhatsAppBladder,
    TransferenciaManuseioBladder,
    SessaoNoturnaBladder,
)
from .forms import (
    OrdemProducaoBladderForm,
    ReprogramarOrdemForm,
    CancelarOrdemForm,
    ApontamentoTurnoForm,
    CorrecaoApontamentoForm,
    MensagemPassagemTurnoForm,
    EditarMensagemPassagemTurnoForm,
    MovimentacaoEstoqueForm,
    AjusteEstoqueForm,
    ConfigurarMinimoEstoqueForm,
    AtividadeOperacionalForm,
)
from .decorators import (
    lider_bladder_required,
    operador_ou_lider_bladder_required,
    user_is_lider_bladder,
    user_is_operador_bladder,
)
from .acompanhamento import preparar_consulta, exportar_excel
from .services import (
    obter_configuracao_escala_ativa,
    calcular_turma_do_dia,
    registrar_primeira_boas_vindas,
    verificar_usuario_apoio_no_dia,
    criar_ordem_producao_com_saldos,
    encerrar_op_parcial_ou_total,
    reprogramar_ordem_producao,
    cancelar_ordem_producao,
    registrar_ou_atualizar_apontamento,
    corrigir_apontamento_operador_ou_lider,
    obter_saldos_pendentes_produto,
    executar_fechamento_turno,
    calcular_proximo_turno_operacional,
    criar_mensagem_passagem_turno,
    editar_mensagem_passagem_turno,
    registrar_ciencia_mensagem_turno,
    resolver_mensagem_acompanhamento,
    repassar_mensagem_acompanhamento,
    obter_mensagens_recebidas_turno,
    registrar_entrada_estoque,
    registrar_saida_estoque,
    registrar_movimentacao_multipla_estoque,
    registrar_ajuste_estoque,
    obter_resumo_estoque_bladders,
    auditar_planilha_dr201,
    sincronizar_movimentacoes_pendentes_dr201,
    obter_atividades_operacionais_turno,
    criar_atividade_operacional_turno,
    concluir_atividade_operacional_turno,
    gerar_texto_resumo_estoque_whatsapp,
    enviar_resumo_whatsapp_estoque,
    garantir_usuario_noturno,
    ativar_estacao_noturna,
    saida_estoque_noturna,
    encerrar_estacao_noturna,
)


@login_required
@lider_bladder_required
def dashboard(request):
    """
    Painel Geral e Dashboard Operacional do Setor de Bladder.
    Exibe indicadores do dia, status das ordens, escala e saldos pendentes.
    """
    hoje = timezone.localdate()
    filtro_producao, registros_producao = preparar_consulta(request.GET, hoje)
    pagina_registros = Paginator(registros_producao, 20).get_page(request.GET.get('pagina'))
    parametros_pagina = request.GET.copy()
    parametros_pagina.pop('pagina', None)
    def atalho_periodo(inicio):
        parametros = parametros_pagina.copy()
        parametros.pop('periodo', None)
        parametros['data_inicial'] = inicio.isoformat()
        parametros['data_final'] = hoje.isoformat()
        return parametros.urlencode()
    from .producao import manuseios_pendentes
    pendencias_manuseio = manuseios_pendentes().count()
    turma_hoje, is_ajuste, motivo_ajuste = calcular_turma_do_dia(hoje)
    config_escala = obter_configuracao_escala_ativa()

    # Ordens do dia
    ordens_dia = OrdemProducaoBladder.objects.filter(
        data_programada=hoje
    ).select_related('processo', 'produto').prefetch_related('recursos_alocados')

    total_ops_dia = ordens_dia.count()
    planejado_dia = ordens_dia.filter(quantidade_apurada=True).aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    realizado_dia = ordens_dia.filter(quantidade_apurada=True).aggregate(s=Sum('quantidade_realizada'))['s'] or 0

    pendentes_dia = ordens_dia.filter(status='PENDENTE').count()
    em_execucao_dia = ordens_dia.filter(status='EM_EXECUCAO').count()
    concluidas_dia = ordens_dia.filter(status='CONCLUIDA').count()
    parciais_dia = ordens_dia.filter(status='PARCIAL').count()
    canceladas_dia = ordens_dia.filter(status='CANCELADA').count()

    # Horário de encerramento da escala ativa
    hora_fim_config = config_escala.hora_fim if (config_escala and config_escala.hora_fim) else datetime.time(18, 0)
    agora = timezone.localtime(timezone.now())
    dt_limite_hoje = timezone.make_aware(
        datetime.datetime.combine(hoje, hora_fim_config),
        timezone.get_current_timezone()
    )
    turno_hoje_encerrado = agora > dt_limite_hoje

    # Cálculo dinâmico de ordens atrasadas
    if turno_hoje_encerrado:
        atrasadas_qs = OrdemProducaoBladder.objects.filter(
            status__in=['PENDENTE', 'EM_EXECUCAO'],
            data_programada__lte=hoje
        )
    else:
        atrasadas_qs = OrdemProducaoBladder.objects.filter(
            status__in=['PENDENTE', 'EM_EXECUCAO'],
            data_programada__lt=hoje
        )
    total_atrasadas = atrasadas_qs.count()

    # Saldos pendentes consolidados por produto
    saldos_pendentes = SaldoPendenteBladder.objects.filter(
        status='PENDENTE'
    ).values('produto__codigo', 'produto__descricao').annotate(
        total_saldo=Sum('quantidade'),
        qtd_ops=Count('id')
    ).order_by('-total_saldo')

    total_saldos_pendentes_un = SaldoPendenteBladder.objects.filter(
        status='PENDENTE'
    ).aggregate(s=Sum('quantidade'))['s'] or 0
    total_saldos_pendentes_ops = SaldoPendenteBladder.objects.filter(
        status='PENDENTE'
    ).count()

    excedente_dia = sum(op.excedente for op in ordens_dia)
    pendencia_dia = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ordens_dia if op.quantidade_apurada and op.status in ['CONCLUIDA', 'PARCIAL'])
    diferenca_dia = realizado_dia - planejado_dia

    # Motivos das pendências (para todos os saldos PENDENTES no Ledger)
    motivos_map = {
        'PROBLEMA_EQUIPAMENTO': {
            'codigo': 'PROBLEMA_EQUIPAMENTO',
            'nome': 'Problema de equipamento',
            'icone': 'bi-gear-wide-connected',
            'cor': 'danger',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'FALTA_MATERIA_PRIMA': {
            'codigo': 'FALTA_MATERIA_PRIMA',
            'nome': 'Falta de matéria-prima',
            'icone': 'bi-boxes',
            'cor': 'warning',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'PROBLEMA_QUALIDADE': {
            'codigo': 'PROBLEMA_QUALIDADE',
            'nome': 'Problema de qualidade',
            'icone': 'bi-shield-x',
            'cor': 'danger',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'MANUTENCAO': {
            'codigo': 'MANUTENCAO',
            'nome': 'Manutenção',
            'icone': 'bi-tools',
            'cor': 'info',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'FALTA_OPERADOR': {
            'codigo': 'FALTA_OPERADOR',
            'nome': 'Falta de operador',
            'icone': 'bi-person-dash',
            'cor': 'primary',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'FALTA_COMPONENTE': {
            'codigo': 'FALTA_COMPONENTE',
            'nome': 'Falta de componente',
            'icone': 'bi-cpu',
            'cor': 'info',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'PROBLEMA_OPERACIONAL': {
            'codigo': 'PROBLEMA_OPERACIONAL',
            'nome': 'Problema operacional',
            'icone': 'bi-person-exclamation',
            'cor': 'primary',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'ALTERACAO_PROGRAMACAO': {
            'codigo': 'ALTERACAO_PROGRAMACAO',
            'nome': 'Alteração de programação',
            'icone': 'bi-calendar-event',
            'cor': 'secondary',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
        'OUTRO': {
            'codigo': 'OUTRO',
            'nome': 'Outro',
            'icone': 'bi-three-dots',
            'cor': 'secondary',
            'quantidade_pecas': 0,
            'quantidade_ops': 0,
        },
    }

    saldos_abertos = SaldoPendenteBladder.objects.filter(
        status='PENDENTE'
    ).select_related('op_origem', 'produto', 'fechamento').prefetch_related(
        'op_origem__itens_fechamento',
        'op_origem__itens_fechamento__categorias',
        'fechamento__itens',
        'fechamento__itens__categorias'
    )

    total_pecas_pendentes_motivos = 0
    for s in saldos_abertos:
        total_pecas_pendentes_motivos += s.quantidade
        item_fech = None
        if s.fechamento:
            for it in s.fechamento.itens.all():
                if it.ordem_id == s.op_origem_id:
                    item_fech = it
                    break
        if not item_fech:
            item_fech = s.op_origem.itens_fechamento.order_by('-id').first()

        cats_encontradas = []
        if item_fech:
            m2m_cats = list(item_fech.categorias.all())
            if m2m_cats:
                for c in m2m_cats:
                    cats_encontradas.append(c.codigo)
            elif item_fech.motivo:
                cats_encontradas.append(item_fech.motivo)

        if not cats_encontradas:
            motivo_txt = (s.op_origem.motivo_pendencia or "").upper()
            if 'EQUIPAMENTO' in motivo_txt or 'MÁQUINA' in motivo_txt or 'MAQUINA' in motivo_txt:
                cats_encontradas.append('PROBLEMA_EQUIPAMENTO')
            elif 'MATÉRIA' in motivo_txt or 'MATERIA' in motivo_txt or 'MP' in motivo_txt:
                cats_encontradas.append('FALTA_MATERIA_PRIMA')
            elif 'COMPONENTE' in motivo_txt:
                cats_encontradas.append('FALTA_COMPONENTE')
            elif 'OPERACIONAL' in motivo_txt:
                cats_encontradas.append('PROBLEMA_OPERACIONAL')
            elif 'PROGRAMAÇÃO' in motivo_txt or 'PROGRAMACAO' in motivo_txt:
                cats_encontradas.append('ALTERACAO_PROGRAMACAO')
            elif 'QUALIDADE' in motivo_txt:
                cats_encontradas.append('PROBLEMA_QUALIDADE')
            elif 'MANUTENÇÃO' in motivo_txt or 'MANUTENCAO' in motivo_txt:
                cats_encontradas.append('MANUTENCAO')
            elif 'OPERADOR' in motivo_txt:
                cats_encontradas.append('FALTA_OPERADOR')
            else:
                cats_encontradas.append('OUTRO')

        for cat in cats_encontradas:
            if cat not in motivos_map:
                motivos_map[cat] = {
                    'codigo': cat,
                    'nome': cat.replace('_', ' ').capitalize(),
                    'icone': 'bi-tag',
                    'cor': 'secondary',
                    'quantidade_pecas': 0,
                    'quantidade_ops': 0,
                }
            motivos_map[cat]['quantidade_pecas'] += s.quantidade
            motivos_map[cat]['quantidade_ops'] += 1

    motivos_pendencias_lista = []
    for k, v in motivos_map.items():
        v['percentual'] = round((v['quantidade_pecas'] / total_pecas_pendentes_motivos * 100), 1) if total_pecas_pendentes_motivos > 0 else 0
        motivos_pendencias_lista.append(v)

    # Consumo teórico do dia (kg)
    peso_teorico_planejado = sum(
        (op.consumo_teorico_planejado_kg or 0) for op in ordens_dia
    )
    peso_teorico_realizado = sum(
        (op.consumo_teorico_realizado_kg or 0) for op in ordens_dia
    )

    percentual_cumprimento_dia = round((realizado_dia / planejado_dia) * 100, 1) if planejado_dia > 0 else 0

    # Resumo do estoque de bladders acabados para o dashboard do líder
    resumo_estoque = obter_resumo_estoque_bladders()

    context = {
        'filtro_producao': filtro_producao,
        'pagina_registros': pagina_registros,
        'total_registros_producao': pagina_registros.paginator.count,
        'total_ops_com_registros': registros_producao.order_by().values('ordem_id').distinct().count(),
        'ultimo_registro_producao': registros_producao.first(),
        'pendencias_manuseio': pendencias_manuseio,
        'query_filtros': parametros_pagina.urlencode(),
        'atalho_hoje': atalho_periodo(hoje),
        'atalho_sete_dias': atalho_periodo(hoje - datetime.timedelta(days=6)),
        'atalho_mes': atalho_periodo(hoje.replace(day=1)),
        'hoje': hoje,
        'turma_hoje': turma_hoje,
        'turma_hoje_display': "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje),
        'is_ajuste': is_ajuste,
        'motivo_ajuste': motivo_ajuste,
        'config_escala': config_escala,
        'hora_fim_config': hora_fim_config,
        'turno_encerrado': turno_hoje_encerrado,
        'ordens_dia': ordens_dia,
        'total_ops_dia': total_ops_dia,
        'planejado_dia': planejado_dia,
        'realizado_dia': realizado_dia,
        'excedente_dia': excedente_dia,
        'pendencia_dia': pendencia_dia,
        'diferenca_dia': diferenca_dia,
        'percentual_cumprimento_dia': percentual_cumprimento_dia,
        'pendentes_dia': pendentes_dia,
        'em_execucao_dia': em_execucao_dia,
        'concluidas_dia': concluidas_dia,
        'parciais_dia': parciais_dia,
        'canceladas_dia': canceladas_dia,
        'total_atrasadas': total_atrasadas,
        'saldos_pendentes': saldos_pendentes,
        'total_saldos_pendentes_un': total_saldos_pendentes_un,
        'total_saldos_pendentes_ops': total_saldos_pendentes_ops,
        'motivos_pendencias': motivos_pendencias_lista,
        'total_pecas_pendentes_motivos': total_pecas_pendentes_motivos,
        'peso_teorico_planejado': round(peso_teorico_planejado, 3),
        'peso_teorico_realizado': round(peso_teorico_realizado, 3),
        'total_estoque': resumo_estoque['total_estoque'],
        'total_criticos': resumo_estoque['total_criticos'],
        'total_atencao': resumo_estoque['total_atencao'],
        'total_normais': resumo_estoque['total_normais'],
        'resumo_estoque': resumo_estoque['itens'],
        'theme_class': 'theme-light',
        'is_lider_view': True,
        'is_lider': user_is_lider_bladder(request.user),
    }
    return render(request, 'bladder/dashboard.html', context)


@login_required
@lider_bladder_required
def acompanhamento_exportar_excel(request):
    """Excel dos mesmos registros filtrados na página inicial do líder."""
    filtro, registros = preparar_consulta(request.GET)
    if not filtro.is_valid():
        return HttpResponseBadRequest('Filtros inválidos. Corrija as datas e os campos na tela inicial.')
    return exportar_excel(registros, filtro.cleaned_data)


@login_required
@operador_ou_lider_bladder_required
def operador_turno(request):
    """
    Ambiente Principal do Operador / Chão de Fábrica (Tablet Industrial).
    Experiência simplificada, em tema claro (branco/cinza claro, botões grandes, contraste semafórico).
    Organizado em 3 Abas Principais:
    1. Recados Recebidos (Passagem de turno com CIENTE, RESOLVIDO, REPASSAR)
    2. Atividades do Turno (OPs de produção + Atividades operacionais simples)
    3. Histórico (Concluídas e resolvidas)
    """
    data_param = request.GET.get('data')
    if data_param:
        try:
            hoje = datetime.datetime.strptime(data_param, '%Y-%m-%d').date()
        except ValueError:
            hoje = timezone.localdate()
    else:
        hoje = timezone.localdate()
    turma_hoje, is_ajuste, motivo_ajuste = calcular_turma_do_dia(hoje)
    is_apoio, apoio_obj = verificar_usuario_apoio_no_dia(request.user, hoje)

    # Ordens programadas para o turno do dia
    ordens = OrdemProducaoBladder.objects.filter(
        data_programada=hoje
    ).exclude(
        status='CANCELADA'
    ).select_related(
        'processo', 'processo__maquina', 'produto'
    ).prefetch_related(
        'recursos_alocados'
    ).order_by(
        '-prioridade', 'numero_ordem'
    )

    ordens = ordens.annotate(tem_execucoes=Exists(ApontamentoTurnoBladder.objects.filter(ordem_id=OuterRef('pk'), origem='PROCESSO')))
    from .producao import manuseios_pendentes
    etapas_pendentes = manuseios_pendentes()
    registros_producao = ApontamentoTurnoBladder.objects.exclude(origem='LEGADO').filter(data_turno=hoje).select_related('ordem', 'operador').order_by('-created_at')[:50]

    perfil_operacional = getattr(request.user, 'perfil_operacional_bladder', None)
    if perfil_operacional is None and not request.user.is_anonymous:
        from .models import PerfilOperacionalBladder
        perfil_operacional = PerfilOperacionalBladder.objects.filter(usuario=request.user).first()

    # Verifica se já houve fechamento do turno hoje
    fechamento_hoje = FechamentoTurnoBladder.objects.filter(
        data_turno=hoje,
        turma=turma_hoje,
        status='CONCLUIDO'
    ).select_related('operador').first()

    # Mensagens de passagem de turno recebidas para o turno de hoje (ativas, não repassadas)
    recados_recebidos = obter_mensagens_recebidas_turno(
        data_turno=hoje,
        turma=turma_hoje,
        usuario=request.user,
        apenas_ativas=True
    )
    total_recados = len(recados_recebidos)
    recados_pendentes_ciencia = sum(1 for r in recados_recebidos if not getattr(r, 'usuario_ciente', False))
    recados_urgentes = sum(1 for r in recados_recebidos if r.prioridade == 'URGENTE')

    # Atividades operacionais do dia
    atividades_operacionais = obter_atividades_operacionais_turno(hoje, turma_hoje)
    atividades_pendentes = [a for a in atividades_operacionais if a.status == 'PENDENTE']
    atividades_concluidas = [a for a in atividades_operacionais if a.status == 'CONCLUIDA']

    # Manuseios recebidos do turno anterior
    manuseios_recebidos = TransferenciaManuseioBladder.objects.filter(
        data_turno_destino=hoje,
        turma_destino=turma_hoje,
        status__in=['ENCAMINHADO', 'RETOMADO']
    ).select_related(
        'extrusao__ordem__produto', 'extrusao__ordem__processo',
        'operador_transferiu', 'apontamento_manuseio'
    ).order_by('-created_at')

    # Histórico de recados resolvidos e passados
    recados_historico = MensagemPassagemTurnoBladder.objects.filter(
        Q(data_turno_destino=hoje, turma_destino=turma_hoje) |
        Q(data_turno_origem=hoje, turma_origem=turma_hoje)
    ).select_related('autor', 'resolvido_por', 'repassado_por', 'produto').order_by('-created_at')[:30]

    # Estoque atual para consulta rápida do operador
    resumo_estoque = obter_resumo_estoque_bladders()
    movimentacoes_turno = MovimentacaoEstoqueBladder.objects.filter(data_hora__date=hoje).select_related('produto', 'usuario').order_by('-data_hora')[:20]

    form_recado = MensagemPassagemTurnoForm()
    form_atividade = AtividadeOperacionalForm()
    form_mov_estoque = MovimentacaoEstoqueForm()

    context = {
        'hoje': hoje,
        'turma_hoje': turma_hoje,
        'turma_hoje_display': "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje),
        'perfil_operacional': perfil_operacional,
        'is_apoio': is_apoio,
        'apoio_obj': apoio_obj,
        'ordens': ordens,
        'fechamento_hoje': fechamento_hoje,
        'recados_recebidos': recados_recebidos,
        'total_recados': total_recados,
        'recados_pendentes_ciencia': recados_pendentes_ciencia,
        'recados_urgentes': recados_urgentes,
        'atividades_operacionais': atividades_operacionais,
        'atividades_pendentes': atividades_pendentes,
        'atividades_concluidas': atividades_concluidas,
        'recados_historico': recados_historico,
        'resumo_estoque': resumo_estoque['itens'],
        'produtos': [i['produto'] for i in resumo_estoque['itens']],
        'movimentacoes_turno': movimentacoes_turno,
        'form_recado': form_recado,
        'form_atividade': form_atividade,
        'form_mov_estoque': form_mov_estoque,
        'mov_error': request.session.pop('bladder_mov_error', False),
        'mov_error_message': request.session.pop('bladder_mov_error_message', ''),
        'manuseios_pendentes': etapas_pendentes,
        'manuseios_recebidos': manuseios_recebidos,
        'registros_producao': registros_producao,
        'theme_class': 'theme-light',
        'is_operador_view': True,
        'is_lider': user_is_lider_bladder(request.user),
    }
    return render(request, 'bladder/operador_turno.html', context)


@login_required
@operador_ou_lider_bladder_required
def fechamento_turno(request):
    """
    Tela de Fechamento do Turno operacional pelo Operador.
    Solicita para cada OP programada no dia:
    - Quantidade realizada
    - Motivo se não cumpriu a meta (obrigatório se saldo > 0)
    - Descrição se motivo for Outro
    - Observação opcional
    Inclui seção informativa de Passagem para o Próximo Turno.
    """
    hoje = timezone.localdate()
    data_str = request.GET.get('data') or request.POST.get('data')
    if data_str:
        try:
            hoje = datetime.datetime.strptime(data_str, '%Y-%m-%d').date()
        except ValueError:
            pass
    turma_hoje, _, _ = calcular_turma_do_dia(hoje)
    turma_hoje_display = "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje)

    # Verifica se o turno já foi encerrado
    fechamento_existente = FechamentoTurnoBladder.objects.filter(
        data_turno=hoje,
        turma=turma_hoje,
        status='CONCLUIDO'
    ).select_related('operador').prefetch_related('itens__ordem__produto', 'itens__ordem__processo').first()

    ordens = OrdemProducaoBladder.objects.filter(
        data_programada=hoje
    ).exclude(
        status='CANCELADA'
    ).select_related(
        'processo', 'processo__maquina', 'produto'
    ).order_by('numero_ordem')

    if not ordens.exists():
        post_op_ids = [k.replace('qtd_realizada_', '') for k in request.POST.keys() if k.startswith('qtd_realizada_') and k.replace('qtd_realizada_', '').isdigit()]
        if post_op_ids:
            ordens = OrdemProducaoBladder.objects.filter(id__in=post_op_ids).select_related('processo', 'processo__maquina', 'produto')
            if ordens.exists():
                hoje = ordens.first().data_programada
                turma_hoje, _, _ = calcular_turma_do_dia(hoje)
                turma_hoje_display = "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje)
        elif OrdemProducaoBladder.objects.filter(status='PENDENTE').exists():
            primeira_pendente = OrdemProducaoBladder.objects.filter(status='PENDENTE').order_by('-data_programada').first()
            if primeira_pendente and primeira_pendente.data_programada != hoje:
                hoje = primeira_pendente.data_programada
                turma_hoje, _, _ = calcular_turma_do_dia(hoje)
                turma_hoje_display = "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje)
                ordens = OrdemProducaoBladder.objects.filter(data_programada=hoje).exclude(status='CANCELADA').select_related('processo', 'processo__maquina', 'produto').order_by('numero_ordem')

    ordens = ordens.annotate(tem_execucoes=Exists(ApontamentoTurnoBladder.objects.filter(ordem_id=OuterRef('pk'), origem='PROCESSO')))

    # Extrusões do dia com manuseio incompleto ou pendente de encaminhamento
    extrusoes_turno = ApontamentoTurnoBladder.objects.filter(
        origem='PROCESSO', codigo_processo='03', quantidade_apurada=True,
        quantidade_realizada__gt=0, data_turno=hoje
    ).exclude(ordem__status='CANCELADA').select_related('ordem__produto', 'ordem__processo', 'operador', 'manuseio')

    manuseios_incompletos = []
    for ext in extrusoes_turno:
        man = getattr(ext, 'manuseio', None)
        if not man or man.status_manuseio != 'CONCLUIDO':
            qtd_man = man.quantidade_manuseada if man else 0
            qtd_rest = max(0, ext.quantidade_realizada - qtd_man)
            ext.manuseio_obj = man
            ext.quantidade_manuseada_calc = qtd_man
            ext.quantidade_restante_calc = qtd_rest
            ext.status_manuseio_calc = man.status_manuseio if man else 'PENDENTE'
            manuseios_incompletos.append(ext)

    if request.method == 'POST':
        if fechamento_existente:
            messages.error(request, f"O turno de hoje já foi encerrado por {fechamento_existente.operador.get_full_name() or fechamento_existente.operador.username}.")
            return redirect('bladder:operador')

        itens_dados = []
        for op in ordens:
            qtd_str = request.POST.get(f'qtd_realizada_{op.id}', '0').strip()
            categorias_list = request.POST.getlist(f'categorias_{op.id}')
            descricao_desvio = (
                request.POST.get(f'descricao_desvio_{op.id}', '') or
                request.POST.get(f'motivo_outro_{op.id}', '') or
                request.POST.get(f'obs_{op.id}', '') or
                ""
            ).strip()
            motivo = request.POST.get(f'motivo_{op.id}', '').strip()
            motivo_outro = request.POST.get(f'motivo_outro_{op.id}', '').strip()
            obs = request.POST.get(f'obs_{op.id}', '').strip()

            try:
                qtd_int = int(qtd_str)
            except ValueError:
                qtd_int = -1

            itens_dados.append({
                'ordem_id': op.id,
                'quantidade_realizada': qtd_int,
                'categorias': categorias_list,
                'descricao_desvio': descricao_desvio,
                'motivo': motivo,
                'motivo_outro': motivo_outro,
                'observacao': obs
            })

        observacoes_gerais = request.POST.get('observacoes_gerais', '').strip()
        manuseios_transferir_ids = request.POST.getlist('manuseios_transferir')

        try:
            fechamento = executar_fechamento_turno(
                data_turno=hoje,
                operador=request.user,
                itens_dados=itens_dados,
                observacoes=observacoes_gerais,
                manuseios_transferir_ids=manuseios_transferir_ids
            )
            # Vincula atividades operacionais concluídas no turno a este fechamento
            AtividadeTurnoBladder.objects.filter(
                data_turno=hoje,
                turma=turma_hoje,
                fechamento__isnull=True
            ).update(fechamento=fechamento)

            messages.success(request, f"Fechamento do turno ({turma_hoje_display}) realizado com sucesso! Todas as {len(ordens)} OPs foram auditadas.")
            return redirect('bladder:operador')
        except (ValueError, PermissionError) as e:
            messages.error(request, f"Erro no fechamento: {str(e)}")

    categorias_desvio = CategoriaDesvioBladder.objects.filter(ativo=True).order_by('ordem', 'nome')

    # Atividades operacionais do turno
    atividades_operacionais = obter_atividades_operacionais_turno(hoje, turma_hoje)

    # Movimentações de estoque do turno (físico acabado)
    movimentacoes_estoque = MovimentacaoEstoqueBladder.objects.filter(
        data_turno=hoje,
        turma=turma_hoje
    ).select_related('produto', 'usuario').order_by('-data_hora')
    total_entradas_estoque = movimentacoes_estoque.filter(tipo='ENTRADA').aggregate(s=Sum('quantidade'))['s'] or 0
    total_saidas_estoque = movimentacoes_estoque.filter(tipo='SAIDA').aggregate(s=Sum('quantidade'))['s'] or 0

    # Passagem para o próximo turno (seção informativa e acompanhamentos pendentes)
    recados_criados_turno = MensagemPassagemTurnoBladder.objects.filter(
        data_turno_origem=hoje,
        turma_origem=turma_hoje
    ).select_related('autor', 'ordem_producao', 'processo', 'maquina', 'produto').order_by('-created_at')

    acompanhamentos_abertos = MensagemPassagemTurnoBladder.objects.filter(
        Q(data_turno_destino=hoje, turma_destino=turma_hoje) |
        Q(data_turno_destino__lt=hoje, turma_destino=turma_hoje),
        tipo='ACOMPANHAMENTO',
        status='ABERTA'
    ).select_related('autor', 'ordem_producao', 'processo', 'maquina', 'produto').order_by('-prioridade', '-created_at')

    context = {
        'hoje': hoje,
        'turma_hoje': turma_hoje,
        'turma_hoje_display': turma_hoje_display,
        'ordens': ordens,
        'fechamento_existente': fechamento_existente,
        'motivo_choices': ItemFechamentoTurnoBladder.MOTIVO_CHOICES,
        'categorias_desvio': categorias_desvio,
        'atividades_operacionais': atividades_operacionais,
        'movimentacoes_estoque': movimentacoes_estoque,
        'manuseios_turno': ApontamentoTurnoBladder.objects.filter(
            origem='MANUSEIO', data_turno=hoje
        ).select_related('ordem', 'extrusao_origem', 'operador'),
        'manuseios_incompletos': manuseios_incompletos,
        'total_entradas_estoque': total_entradas_estoque,
        'total_saidas_estoque': total_saidas_estoque,
        'recados_criados_turno': recados_criados_turno,
        'acompanhamentos_abertos': acompanhamentos_abertos,
        'form_recado': MensagemPassagemTurnoForm(),
        'theme_class': 'theme-light',
        'is_operador_view': True,
    }
    return render(request, 'bladder/fechamento_turno.html', context)


@login_required
@lider_bladder_required
def cronograma_calendario(request):
    """
    Visão de Calendário Mensal para planejamento e controle pelo Líder.
    Exibe a alternância Turma A / Turma B e as programações por dia.
    """
    hoje = timezone.localdate()
    ano = int(request.GET.get('ano', hoje.year))
    mes = int(request.GET.get('mes', hoje.month))

    # Garante ano e mês válidos
    if mes < 1:
        mes = 12
        ano -= 1
    elif mes > 12:
        mes = 1
        ano += 1

    cal = calendar.Calendar(firstweekday=6)  # Domingo primeiro
    dias_matriz = cal.monthdatescalendar(ano, mes)

    # Carrega OPs do mês
    primeiro_dia = datetime.date(ano, mes, 1)
    ultimo_dia = datetime.date(ano, mes, calendar.monthrange(ano, mes)[1])

    ops_mes = OrdemProducaoBladder.objects.filter(
        data_programada__gte=dias_matriz[0][0],
        data_programada__lte=dias_matriz[-1][-1]
    ).select_related('processo', 'produto')

    ops_por_data = {}
    for op in ops_mes:
        dt_str = op.data_programada.strftime('%Y-%m-%d')
        if dt_str not in ops_por_data:
            ops_por_data[dt_str] = []
        ops_por_data[dt_str].append(op)

    # Monta matriz com informações de escala por dia
    calendario_mes = []
    for semana in dias_matriz:
        semana_dados = []
        for dia in semana:
            turma, is_ajuste, _ = calcular_turma_do_dia(dia)
            dt_str = dia.strftime('%Y-%m-%d')
            ops_dia = ops_por_data.get(dt_str, [])
            total_plan = sum(op.quantidade_planejada for op in ops_dia)
            total_real = sum(op.quantidade_realizada for op in ops_dia)

            semana_dados.append({
                'data': dia,
                'no_mes': dia.month == mes,
                'is_hoje': dia == hoje,
                'turma': turma,
                'is_ajuste': is_ajuste,
                'ops': ops_dia,
                'total_plan': total_plan,
                'total_real': total_real,
            })
        calendario_mes.append(semana_dados)

    context = {
        'ano': ano,
        'mes': mes,
        'mes_nome': calendar.month_name[mes],
        'ano_ant': ano if mes > 1 else ano - 1,
        'mes_ant': mes - 1 if mes > 1 else 12,
        'ano_prox': ano if mes < 12 else ano + 1,
        'mes_prox': mes + 1 if mes < 12 else 1,
        'calendario_mes': calendario_mes,
        'hoje': hoje,
    }
    return render(request, 'bladder/cronograma_calendario.html', context)


@login_required
@lider_bladder_required
def ordens_lista(request):
    """Listagem geral de Ordens de Produção com filtros avançados."""
    qs = OrdemProducaoBladder.objects.select_related(
        'processo', 'processo__maquina', 'produto', 'criado_por'
    ).prefetch_related(
        'saldos_gerados', 'apontamentos', 'historicos_programacao'
    ).order_by(
        '-data_programada', '-id'
    )

    # Filtros
    status = request.GET.get('status')
    filtro_rapido = request.GET.get('filtro')
    processo_id = request.GET.get('processo')
    produto_id = request.GET.get('produto')
    turma = request.GET.get('turma')
    data_ini = request.GET.get('data_ini')
    data_fim = request.GET.get('data_fim')

    hoje = timezone.localdate()
    agora = timezone.localtime(timezone.now())
    config_escala = obter_configuracao_escala_ativa()
    hora_fim_config = config_escala.hora_fim if (config_escala and config_escala.hora_fim) else datetime.time(18, 0)
    dt_limite_hoje = timezone.make_aware(datetime.datetime.combine(hoje, hora_fim_config), timezone.get_current_timezone())
    turno_encerrado_hoje = agora > dt_limite_hoje

    if filtro_rapido == 'atrasadas':
        if turno_encerrado_hoje:
            qs = qs.filter(status__in=['PENDENTE', 'EM_EXECUCAO'], data_programada__lte=hoje)
        else:
            qs = qs.filter(status__in=['PENDENTE', 'EM_EXECUCAO'], data_programada__lt=hoje)
    elif status:
        qs = qs.filter(status=status)

    if processo_id:
        qs = qs.filter(processo_id=processo_id)
    if produto_id:
        qs = qs.filter(produto_id=produto_id)
    if turma:
        qs = qs.filter(turma_prevista=turma)
    if data_ini:
        qs = qs.filter(data_programada__gte=data_ini)
    if data_fim:
        qs = qs.filter(data_programada__lte=data_fim)

    processos = ProcessoBladder.objects.filter(ativo=True)
    produtos = ProdutoBladder.objects.filter(ativo=True)

    if turno_encerrado_hoje:
        total_atrasadas = OrdemProducaoBladder.objects.filter(status__in=['PENDENTE', 'EM_EXECUCAO'], data_programada__lte=hoje).count()
    else:
        total_atrasadas = OrdemProducaoBladder.objects.filter(status__in=['PENDENTE', 'EM_EXECUCAO'], data_programada__lt=hoje).count()

    context = {
        'ordens': qs[:100],
        'total_registros': qs.count(),
        'total_atrasadas': total_atrasadas,
        'filtro_rapido': filtro_rapido,
        'processos': processos,
        'produtos': produtos,
        'status_selecionado': status,
        'processo_selecionado': int(processo_id) if processo_id else None,
        'produto_selecionado': int(produto_id) if produto_id else None,
        'turma_selecionada': turma,
        'data_ini': data_ini,
        'data_fim': data_fim,
        'theme_class': 'theme-light',
        'is_lider_view': True,
        'is_lider': user_is_lider_bladder(request.user),
    }
    return render(request, 'bladder/ordens_lista.html', context)


@login_required
@lider_bladder_required
def ordem_nova(request):
    """Criação de nova Ordem de Produção pelo Líder com decisão explícita sobre pendências."""
    if request.method == 'POST':
        form = OrdemProducaoBladderForm(request.POST)
        if form.is_valid():
            try:
                decisao = request.POST.get('decisao_pendencias', request.POST.get('decisao_pendencia', 'IGNORAR')).strip().upper()
                saldos_selecionados_ids = []
                if decisao == 'INCORPORAR':
                    saldos_ids_raw = request.POST.getlist('saldos_selecionados')
                    if saldos_ids_raw:
                        saldos_selecionados_ids = [int(sid) for sid in saldos_ids_raw if str(sid).isdigit()]
                    elif form.cleaned_data.get('produto'):
                        # Se o líder escolheu incorporar pendências mas não filtrou IDs individuais (incorporar todas do produto)
                        saldos_selecionados_ids = list(
                            obter_saldos_pendentes_produto(form.cleaned_data['produto'].id).values_list('id', flat=True)
                        )

                op = criar_ordem_producao_com_saldos(
                    processo=form.cleaned_data['processo'],
                    produto=form.cleaned_data['produto'],
                    data_programada=form.cleaned_data['data_programada'],
                    quantidade_nova=form.cleaned_data['quantidade_nova'],
                    prioridade=form.cleaned_data['prioridade'],
                    saldos_selecionados_ids=saldos_selecionados_ids if decisao == 'INCORPORAR' else None,
                    recursos_alocados=form.cleaned_data.get('recursos_alocados'),
                    recursos_observacoes=form.cleaned_data.get('recursos_observacoes', ''),
                    observacoes=form.cleaned_data.get('observacoes', ''),
                    usuario=request.user
                )
                msg = f"Ordem de Produção {op.numero_ordem} programada com sucesso! Total a produzir: {op.quantidade_planejada} un."
                if op.saldo_anterior_incorporado > 0:
                    msg += f" (Incluindo {op.saldo_anterior_incorporado} un de saldo pendente anterior incorporado)."
                messages.success(request, msg)
                return redirect('bladder:ordem_detalhe', pk=op.pk)
            except Exception as e:
                messages.error(request, f"Erro ao criar Ordem de Produção: {str(e)}")
    else:
        initial = {'data_programada': timezone.localdate()}
        data_param = request.GET.get('data')
        if data_param:
            try:
                initial['data_programada'] = datetime.datetime.strptime(data_param, '%Y-%m-%d').date()
            except ValueError:
                pass
        produto_param = request.GET.get('produto') or request.GET.get('produto_id')
        if produto_param and produto_param.isdigit():
            initial['produto'] = int(produto_param)
        qtd_param = request.GET.get('qtd') or request.GET.get('quantidade')
        if qtd_param and qtd_param.isdigit():
            initial['quantidade_nova'] = int(qtd_param)

        form = OrdemProducaoBladderForm(initial=initial)

    data_ref = form.initial.get('data_programada') or timezone.localdate()
    turma_calculada, _, _ = calcular_turma_do_dia(data_ref)
    turma_calculada_display = "Turma A" if turma_calculada == 'TURMA_A' else ("Turma B" if turma_calculada == 'TURMA_B' else turma_calculada)

    context = {
        'form': form,
        'titulo': "Nova Programação de Bladder",
        'turma_calculada_display': turma_calculada_display,
        'data_ref': data_ref,
        'theme_class': 'theme-light',
        'is_lider_view': True,
    }
    return render(request, 'bladder/ordem_form.html', context)


@login_required
@lider_bladder_required
def ordem_detalhe(request, pk):
    """Ficha completa da Ordem de Produção com saldo, apontamentos e histórico."""
    op = get_object_or_404(
        OrdemProducaoBladder.objects.select_related(
            'processo', 'produto', 'criado_por', 'atualizado_por', 'cancelado_por'
        ).prefetch_related('recursos_alocados'),
        pk=pk
    )

    apontamentos = op.apontamentos.select_related('operador').order_by('-data_hora_inicio')
    historicos = op.historicos_programacao.select_related('usuario').order_by('-created_at')
    saldos_gerados = op.saldos_gerados.all()
    saldos_incorporados = op.saldos_incorporados.select_related('op_origem')

    reprogramar_form = ReprogramarOrdemForm(initial={'nova_data': op.data_programada})
    cancelar_form = CancelarOrdemForm()
    apontar_form = ApontamentoTurnoForm()

    context = {
        'op': op,
        'apontamentos': apontamentos,
        'historicos': historicos,
        'saldos_gerados': saldos_gerados,
        'saldos_incorporados': saldos_incorporados,
        'reprogramar_form': reprogramar_form,
        'cancelar_form': cancelar_form,
        'apontar_form': apontar_form,
        'is_lider': user_is_lider_bladder(request.user),
    }
    return render(request, 'bladder/ordem_detalhe.html', context)


@login_required
@lider_bladder_required
def ordem_reprogramar(request, pk):
    """Reprogramação de data da OP pelo líder com motivo obrigatório."""
    if request.method == 'POST':
        form = ReprogramarOrdemForm(request.POST)
        if form.is_valid():
            try:
                nova_data = form.cleaned_data['nova_data']
                motivo = form.cleaned_data['motivo']
                op = reprogramar_ordem_producao(pk, nova_data, motivo, request.user)
                messages.success(request, f"Ordem {op.numero_ordem} reprogramada para {nova_data.strftime('%d/%m/%Y')}!")
            except Exception as e:
                messages.error(request, f"Falha na reprogramação: {str(e)}")
        else:
            messages.error(request, "Dados inválidos para reprogramação.")
    return redirect('bladder:ordem_detalhe', pk=pk)


@login_required
@lider_bladder_required
def ordem_cancelar(request, pk):
    """Cancelamento lógico da OP pelo líder com motivo obrigatório."""
    if request.method == 'POST':
        form = CancelarOrdemForm(request.POST)
        if form.is_valid():
            try:
                motivo = form.cleaned_data['motivo']
                op = cancelar_ordem_producao(pk, motivo, request.user)
                messages.warning(request, f"Ordem {op.numero_ordem} cancelada com sucesso.")
            except Exception as e:
                messages.error(request, f"Falha ao cancelar: {str(e)}")
        else:
            messages.error(request, "Dados inválidos para cancelamento.")
    return redirect('bladder:ordem_detalhe', pk=pk)


@login_required
@lider_bladder_required
def encerrar_parcial_view(request, pk):
    """Encerramento manual ou de fim de turno pelo líder gerando saldo no Ledger."""
    if request.method == 'POST':
        motivo = request.POST.get('motivo_encerramento', '').strip()
        try:
            op = encerrar_op_parcial_ou_total(pk, request.user, motivo)
            if op.status == 'PARCIAL':
                saldo = op.quantidade_planejada - op.quantidade_realizada
                messages.info(request, f"Ordem {op.numero_ordem} encerrada como PARCIAL. Saldo de {saldo} un registrado no Ledger!")
            else:
                messages.success(request, f"Ordem {op.numero_ordem} concluída com sucesso!")
        except Exception as e:
            messages.error(request, f"Erro ao encerrar: {str(e)}")
    return redirect('bladder:ordem_detalhe', pk=pk)


@login_required
@operador_ou_lider_bladder_required
def operador_iniciar(request, pk):
    """Início de atividade pelo operador no chão de fábrica."""
    if request.method == 'POST':
        op = get_object_or_404(OrdemProducaoBladder, pk=pk)
        if op.status == 'PENDENTE':
            registrar_ou_atualizar_apontamento(
                ordem_id=op.pk,
                operador=request.user,
                quantidade=0,
                situacao='EM_ANDAMENTO',
                observacoes="Início de atividade apontado no chão de fábrica."
            )
            messages.success(request, f"Produção da OP {op.numero_ordem} INICIADA com sucesso!")
        elif op.status == 'EM_EXECUCAO':
            messages.info(request, f"A OP {op.numero_ordem} já está em execução.")
    return redirect('bladder:operador')


@login_required
@operador_ou_lider_bladder_required
def operador_apontar(request, pk):
    """Apontamento de quantidade produzida pelo operador."""
    op_contextual = get_object_or_404(OrdemProducaoBladder, pk=pk)
    if op_contextual.processo.codigo in ('01', '02', '03', '04', '05', '06'):
        return redirect('bladder:producao_registrar', pk=pk)
    if request.method == 'POST':
        form = ApontamentoTurnoForm(request.POST)
        if form.is_valid():
            try:
                op = get_object_or_404(OrdemProducaoBladder, pk=pk)
                qtd = form.cleaned_data['quantidade_realizada']
                situacao = form.cleaned_data['situacao']
                motivo = form.cleaned_data.get('motivo_desvio', '')
                obs = form.cleaned_data.get('observacoes', '')

                registrar_ou_atualizar_apontamento(
                    ordem_id=op.pk,
                    operador=request.user,
                    quantidade=qtd,
                    situacao=situacao,
                    motivo_desvio=motivo,
                    observacoes=obs
                )

                messages.success(request, f"Apontamento de {qtd} un registrado para a OP {op.numero_ordem}!")
            except Exception as e:
                messages.error(request, f"Erro ao registrar apontamento: {str(e)}")
        else:
            for erro in form.errors.values():
                messages.error(request, erro[0])

    if request.GET.get('origem') == 'detalhe':
        return redirect('bladder:ordem_detalhe', pk=pk)
    return redirect('bladder:operador')


@login_required
@operador_ou_lider_bladder_required
def corrigir_apontamento(request, pk):
    """Correção auditável de apontamento pelo operador ou líder."""
    apontamento = get_object_or_404(ApontamentoTurnoBladder, pk=pk)
    if apontamento.origem != 'LEGADO':
        return redirect('bladder:producao_corrigir', pk=pk)
    hoje = timezone.localdate()

    # Validação de permissão: operador só corrige apontamento próprio no mesmo turno do dia
    is_lider = user_is_lider_bladder(request.user)
    if not is_lider:
        if apontamento.operador != request.user:
            messages.error(request, "Você só pode corrigir os seus próprios apontamentos.")
            return redirect('bladder:operador')
        if apontamento.data_turno != hoje:
            messages.error(request, "O turno deste apontamento já encerrou. Correção permitida apenas pela Liderança.")
            return redirect('bladder:operador')

    if request.method == 'POST':
        form = CorrecaoApontamentoForm(request.POST)
        if form.is_valid():
            try:
                nova_qtd = form.cleaned_data['quantidade_realizada']
                motivo = form.cleaned_data['motivo_correcao']
                corrigir_apontamento_operador_ou_lider(
                    apontamento_id=apontamento.pk,
                    nova_quantidade=nova_qtd,
                    motivo_correcao=motivo,
                    usuario=request.user
                )
                messages.success(request, f"Apontamento corrigido com sucesso para {nova_qtd} un.")
                return redirect('bladder:ordem_detalhe', pk=apontamento.ordem_id)
            except Exception as e:
                messages.error(request, f"Erro ao corrigir apontamento: {str(e)}")
    else:
        form = CorrecaoApontamentoForm(initial={'quantidade_realizada': apontamento.quantidade_realizada})

    context = {
        'apontamento': apontamento,
        'form': form,
    }
    return render(request, 'bladder/corrigir_apontamento.html', context)


@login_required
@operador_ou_lider_bladder_required
def api_saldo_produto(request, produto_id):
    """API para consultar saldo pendente disponível no Ledger para um produto com detalhes para decisão do Líder."""
    saldos = obter_saldos_pendentes_produto(produto_id).select_related(
        'op_origem', 'op_origem__processo', 'op_origem__processo__maquina', 'produto'
    )
    total_saldo = sum(s.quantidade for s in saldos)
    pendencias = []
    for s in saldos:
        op = s.op_origem
        pendencias.append({
            'id': s.id,
            'op_origem_numero': op.numero_ordem,
            'data': op.data_programada.strftime('%d/%m/%Y'),
            'modelo': s.produto.codigo,
            'processo_equipamento': str(op.processo),
            'quantidade_programada': op.quantidade_planejada,
            'quantidade_realizada': op.quantidade_realizada,
            'saldo': s.quantidade,
            'turma_origem': op.turma_responsavel_fechamento,
            'motivo': op.motivo_pendencia,
        })
    return JsonResponse({
        'produto_id': produto_id,
        'total_saldo_pendente': total_saldo,
        'quantidade_registros': len(pendencias),
        'pendencias': pendencias
    })


@login_required
@operador_ou_lider_bladder_required
def api_escala_dia(request):
    """API para consultar a escala e a turma prevista para uma determinada data."""
    data_param = request.GET.get('data')
    if data_param:
        try:
            data = datetime.datetime.strptime(data_param, '%Y-%m-%d').date()
        except ValueError:
            data = timezone.localdate()
    else:
        data = timezone.localdate()

    turma, is_ajuste, motivo = calcular_turma_do_dia(data)
    turma_display = "Turma A" if turma == 'TURMA_A' else ("Turma B" if turma == 'TURMA_B' else turma)
    return JsonResponse({
        'data': data.strftime('%Y-%m-%d'),
        'turma': turma,
        'turma_display': turma_display,
        'is_ajuste': is_ajuste,
        'motivo': motivo,
    })


def formatar_percentual(valor):
    """
    Formata percentual de cumprimento conforme regra obrigatória da SPEC:
    percentual_cumprimento = realizado / programado * 100
    - 40 / 40 -> 100%
    - 27 / 30 -> 90%
    - 59 / 113 -> 52,21%
    """
    if valor is None:
        return "-"
    if round(valor, 2) == int(round(valor, 2)):
        return f"{int(round(valor, 2))}%"
    return f"{valor:.2f}%".replace('.', ',')


@login_required
@lider_bladder_required
def relatorios(request):
    """
    Relatório mensal e indicadores consolidados de produção por fechamento de turno.
    Permite filtros por Mês, Ano, Turno (Todos, Turma A, Turma B) e Modelo de Bladder.
    Fonte de dados realizada: Fechamentos de Turno (auditados).
    """
    hoje = timezone.localdate()
    try:
        mes = int(request.GET.get('mes', hoje.month))
    except (ValueError, TypeError):
        mes = hoje.month
    try:
        ano = int(request.GET.get('ano', hoje.year))
    except (ValueError, TypeError):
        ano = hoje.year

    turno_filtro = request.GET.get('turno', 'TODOS').strip().upper()
    if turno_filtro not in ('TURMA_A', 'TURMA_B'):
        turno_filtro = 'TODOS'

    modelo_filtro = request.GET.get('modelo', 'TODOS').strip()

    primeiro_dia = datetime.date(ano, mes, 1)
    ultimo_dia = datetime.date(ano, mes, calendar.monthrange(ano, mes)[1])

    modelos_disponiveis = ProdutoBladder.objects.filter(ativo=True).order_by('codigo')

    ordens = OrdemProducaoBladder.objects.filter(
        data_programada__range=[primeiro_dia, ultimo_dia]
    ).exclude(status='CANCELADA').select_related('processo', 'produto', 'criado_por')

    if turno_filtro in ('TURMA_A', 'TURMA_B'):
        ordens = ordens.filter(turma_prevista=turno_filtro)

    if modelo_filtro and modelo_filtro != 'TODOS':
        if modelo_filtro.isdigit():
            ordens = ordens.filter(produto_id=int(modelo_filtro))
        else:
            ordens = ordens.filter(produto__codigo=modelo_filtro)

    ordens_nao_apuradas = ordens.filter(quantidade_apurada=False)
    ordens = ordens.filter(quantidade_apurada=True)
    total_ops = ordens.count()
    total_demanda_nova = ordens.aggregate(s=Sum('quantidade_nova'))['s'] or 0
    total_saldo_incorporado = ordens.aggregate(s=Sum('saldo_anterior_incorporado'))['s'] or 0
    total_programado = ordens.aggregate(s=Sum('quantidade_planejada'))['s'] or 0

    # Fechamentos de turno no período
    fechamentos_mes = FechamentoTurnoBladder.objects.filter(
        data_turno__range=[primeiro_dia, ultimo_dia],
        status='CONCLUIDO'
    )
    if turno_filtro in ('TURMA_A', 'TURMA_B'):
        fechamentos_mes = fechamentos_mes.filter(turma=turno_filtro)

    itens_fech_mes = ItemFechamentoTurnoBladder.objects.filter(
        fechamento__in=fechamentos_mes, quantidade_apurada=True
    ).select_related('fechamento', 'ordem', 'ordem__produto', 'fechamento__operador')

    if modelo_filtro and modelo_filtro != 'TODOS':
        if modelo_filtro.isdigit():
            itens_fech_mes = itens_fech_mes.filter(ordem__produto_id=int(modelo_filtro))
        else:
            itens_fech_mes = itens_fech_mes.filter(ordem__produto__codigo=modelo_filtro)

    # 2.2 RESUMO DO MÊS
    if itens_fech_mes.exists():
        total_realizado = itens_fech_mes.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_total = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_fech_mes)
        pendencia_total = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_fech_mes)
    else:
        total_realizado = ordens.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_total = sum(op.excedente for op in ordens)
        pendencia_total = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ordens if op.status in ['CONCLUIDA', 'PARCIAL'])

    saldo_pendente_total = pendencia_total
    diferenca_liquida = total_realizado - total_programado
    percentual_geral = (total_realizado / total_programado * 100) if total_programado > 0 else None
    percentual_geral_display = formatar_percentual(percentual_geral)

    # 2.3 PRODUÇÃO POR TURNO
    # Turma A
    prog_turma_a = ordens.filter(turma_prevista='TURMA_A').aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    if itens_fech_mes.filter(fechamento__turma='TURMA_A').exists():
        itens_a = itens_fech_mes.filter(fechamento__turma='TURMA_A')
        prod_turma_a = itens_a.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_turma_a = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_a)
        pendencia_turma_a = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_a)
    else:
        ops_a = ordens.filter(turma_prevista='TURMA_A')
        prod_turma_a = ops_a.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_turma_a = sum(op.excedente for op in ops_a)
        pendencia_turma_a = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_a if op.status in ['CONCLUIDA', 'PARCIAL'])
    saldo_turma_a = pendencia_turma_a
    diferenca_turma_a = prod_turma_a - prog_turma_a
    pct_turma_a = (prod_turma_a / prog_turma_a * 100) if prog_turma_a > 0 else None
    pct_turma_a_display = formatar_percentual(pct_turma_a)

    # Turma B
    prog_turma_b = ordens.filter(turma_prevista='TURMA_B').aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    if itens_fech_mes.filter(fechamento__turma='TURMA_B').exists():
        itens_b = itens_fech_mes.filter(fechamento__turma='TURMA_B')
        prod_turma_b = itens_b.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_turma_b = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_b)
        pendencia_turma_b = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_b)
    else:
        ops_b = ordens.filter(turma_prevista='TURMA_B')
        prod_turma_b = ops_b.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_turma_b = sum(op.excedente for op in ops_b)
        pendencia_turma_b = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_b if op.status in ['CONCLUIDA', 'PARCIAL'])
    saldo_turma_b = pendencia_turma_b
    diferenca_turma_b = prod_turma_b - prog_turma_b
    pct_turma_b = (prod_turma_b / prog_turma_b * 100) if prog_turma_b > 0 else None
    pct_turma_b_display = formatar_percentual(pct_turma_b)

    # Total Consolidado das Turmas
    prog_total_turmas = prog_turma_a + prog_turma_b
    prod_total_turmas = prod_turma_a + prod_turma_b
    excedente_total_turmas = excedente_turma_a + excedente_turma_b
    pendencia_total_turmas = pendencia_turma_a + pendencia_turma_b
    saldo_total_turmas = pendencia_total_turmas
    diferenca_total_turmas = prod_total_turmas - prog_total_turmas
    pct_total_turmas = (prod_total_turmas / prog_total_turmas * 100) if prog_total_turmas > 0 else None
    pct_total_turmas_display = formatar_percentual(pct_total_turmas)

    # 2.4 PRODUÇÃO POR DIA
    dias_prod = {}
    if itens_fech_mes.exists():
        for item in itens_fech_mes:
            dt = item.fechamento.data_turno
            turma = item.fechamento.turma
            qtd = item.quantidade_realizada
            if dt not in dias_prod:
                dias_prod[dt] = {'data': dt, 'turma_a': 0, 'turma_b': 0, 'total': 0}
            if turma == 'TURMA_A':
                dias_prod[dt]['turma_a'] += qtd
            elif turma == 'TURMA_B':
                dias_prod[dt]['turma_b'] += qtd
            dias_prod[dt]['total'] += qtd
    else:
        for op in ordens:
            if op.quantidade_realizada > 0:
                dt = op.data_programada
                turma = op.turma_prevista
                qtd = op.quantidade_realizada
                if dt not in dias_prod:
                    dias_prod[dt] = {'data': dt, 'turma_a': 0, 'turma_b': 0, 'total': 0}
                if turma == 'TURMA_A':
                    dias_prod[dt]['turma_a'] += qtd
                elif turma == 'TURMA_B':
                    dias_prod[dt]['turma_b'] += qtd
                dias_prod[dt]['total'] += qtd

    producao_diaria = sorted(dias_prod.values(), key=lambda x: x['data'])
    acumulado_periodo = sum(d['total'] for d in producao_diaria)

    # 2.5 PRODUÇÃO POR MODELO
    produtos_agrupados = ordens.values(
        'produto__id', 'produto__codigo', 'produto__descricao'
    ).annotate(
        qtd_ops=Count('id'),
        programado=Sum('quantidade_planejada'),
        demanda_nova=Sum('quantidade_nova'),
        saldo_inc=Sum('saldo_anterior_incorporado'),
    ).order_by('produto__codigo')

    prod_por_produto = []
    for p in produtos_agrupados:
        p_id = p['produto__id']
        prog = p['programado'] or 0
        ops_p = ordens.filter(produto_id=p_id)
        itens_p = itens_fech_mes.filter(ordem__produto_id=p_id) if itens_fech_mes.exists() else None

        if itens_p and itens_p.exists():
            real = itens_p.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
            excedente = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_p)
            pendencia = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_p)
        else:
            real = ops_p.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
            excedente = sum(op.excedente for op in ops_p)
            pendencia = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_p if op.status in ['CONCLUIDA', 'PARCIAL'])

        saldo = pendencia
        diferenca = real - prog
        pct = (real / prog * 100) if prog > 0 else None

        prod_obj = ProdutoBladder.objects.filter(id=p_id).first()
        medida = prod_obj.medida if prod_obj else ""

        prod_por_produto.append({
            'codigo': p['produto__codigo'],
            'medida': medida,
            'codigo_com_medida': f"{p['produto__codigo']} — {medida}" if medida else p['produto__codigo'],
            'descricao': p['produto__descricao'],
            'quantidade_ops': p['qtd_ops'],
            'programado': prog,
            'demanda_nova': p['demanda_nova'] or 0,
            'saldo_incorporado': p['saldo_inc'] or 0,
            'realizado': real,
            'excedente': excedente,
            'pendencia': pendencia,
            'saldo': saldo,
            'diferenca': diferenca,
            'percentual': round(pct, 2) if pct is not None else 0.0,
            'percentual_display': formatar_percentual(pct),
        })
    prod_por_produto.sort(key=lambda x: x['realizado'], reverse=True)

    # 2.6 PENDÊNCIAS DO PERÍODO
    pendencias_periodo = []
    if itens_fech_mes.exists():
        for item in itens_fech_mes.filter(saldo_gerado__gt=0).select_related(
            'fechamento', 'ordem', 'ordem__produto', 'ordem__processo', 'ordem__processo__maquina', 'fechamento__operador'
        ).prefetch_related('categorias').order_by('-fechamento__data_turno', 'ordem__numero_ordem'):
            pendencias_periodo.append({
                'data_fechamento': item.fechamento.data_turno,
                'data_hora_fechamento': item.fechamento.data_hora_fechamento,
                'turno': item.fechamento.get_turma_display(),
                'turma': item.fechamento.get_turma_display(),
                'operador': item.fechamento.operador.get_full_name() or item.fechamento.operador.username,
                'operador_fechamento': item.fechamento.operador.get_full_name() or item.fechamento.operador.username,
                'numero_ordem': item.ordem.numero_ordem,
                'modelo': item.ordem.produto.codigo,
                'medida': item.ordem.produto.medida,
                'codigo_com_medida': item.ordem.produto.codigo_com_medida,
                'modelo_descricao': item.ordem.produto.descricao,
                'processo': item.ordem.processo.nome if item.ordem.processo else "-",
                'maquina': item.ordem.processo.maquina.nome if (item.ordem.processo and item.ordem.processo.maquina) else "-",
                'quantidade_programada': item.quantidade_programada,
                'quantidade_realizada': item.quantidade_realizada,
                'saldo': item.saldo_gerado,
                'pendencia': item.saldo_gerado,
                'excedente': item.excedente,
                'diferenca': item.diferenca,
                'categorias': item.categorias_display,
                'descricao_desvio': item.descricao_desvio or item.motivo_outro or "",
                'motivo': item.motivo_completo or "Sem justificativa informada",
            })
    else:
        saldos_fallback = SaldoPendenteBladder.objects.filter(
            op_origem__in=ordens,
            quantidade__gt=0
        ).select_related('op_origem', 'produto', 'fechamento', 'fechamento__operador', 'op_origem__processo', 'op_origem__processo__maquina')
        for s in saldos_fallback:
            pendencias_periodo.append({
                'data_fechamento': s.fechamento.data_turno if s.fechamento else s.op_origem.data_programada,
                'data_hora_fechamento': s.fechamento.data_hora_fechamento if s.fechamento else s.created_at,
                'turno': s.fechamento.get_turma_display() if s.fechamento else s.op_origem.turma_responsavel_fechamento,
                'turma': s.fechamento.get_turma_display() if s.fechamento else s.op_origem.turma_responsavel_fechamento,
                'operador': (s.fechamento.operador.get_full_name() or s.fechamento.operador.username) if (s.fechamento and s.fechamento.operador) else "-",
                'operador_fechamento': (s.fechamento.operador.get_full_name() or s.fechamento.operador.username) if (s.fechamento and s.fechamento.operador) else "-",
                'numero_ordem': s.op_origem.numero_ordem,
                'modelo': s.produto.codigo,
                'medida': s.produto.medida,
                'codigo_com_medida': s.produto.codigo_com_medida,
                'modelo_descricao': s.produto.descricao,
                'processo': s.op_origem.processo.nome if s.op_origem.processo else "-",
                'maquina': s.op_origem.processo.maquina.nome if (s.op_origem.processo and s.op_origem.processo.maquina) else "-",
                'quantidade_programada': s.op_origem.quantidade_planejada,
                'quantidade_realizada': s.op_origem.quantidade_realizada,
                'saldo': s.quantidade,
                'pendencia': s.quantidade,
                'excedente': s.op_origem.excedente,
                'diferenca': s.op_origem.diferenca,
                'categorias': s.op_origem.motivo_pendencia or "-",
                'descricao_desvio': s.op_origem.motivo_pendencia or "-",
                'motivo': s.op_origem.motivo_pendencia,
            })

    context = {
        'ordens_nao_apuradas': ordens_nao_apuradas,
        'mes': mes,
        'ano': ano,
        'mes_nome': calendar.month_name[mes],
        'turno_filtro': turno_filtro,
        'modelo_filtro': modelo_filtro,
        'modelos_disponiveis': modelos_disponiveis,
        'total_ops': total_ops,
        'total_demanda_nova': total_demanda_nova,
        'total_saldo_incorporado': total_saldo_incorporado,
        'total_programado': total_programado,
        'total_realizado': total_realizado,
        'excedente_total': excedente_total,
        'pendencia_total': pendencia_total,
        'diferenca_liquida': diferenca_liquida,
        'saldo_pendente_total': saldo_pendente_total,
        'percentual_geral': round(percentual_geral, 2) if percentual_geral is not None else 0.0,
        'percentual_geral_display': percentual_geral_display,
        # Turno A
        'prog_turma_a': prog_turma_a,
        'prod_turma_a': prod_turma_a,
        'excedente_turma_a': excedente_turma_a,
        'pendencia_turma_a': pendencia_turma_a,
        'saldo_turma_a': saldo_turma_a,
        'diferenca_turma_a': diferenca_turma_a,
        'pct_turma_a_display': pct_turma_a_display,
        # Turno B
        'prog_turma_b': prog_turma_b,
        'prod_turma_b': prod_turma_b,
        'excedente_turma_b': excedente_turma_b,
        'pendencia_turma_b': pendencia_turma_b,
        'saldo_turma_b': saldo_turma_b,
        'diferenca_turma_b': diferenca_turma_b,
        'pct_turma_b_display': pct_turma_b_display,
        # Total das Turmas
        'prog_total_turmas': prog_total_turmas,
        'prod_total_turmas': prod_total_turmas,
        'excedente_total_turmas': excedente_total_turmas,
        'pendencia_total_turmas': pendencia_total_turmas,
        'saldo_total_turmas': saldo_total_turmas,
        'diferenca_total_turmas': diferenca_total_turmas,
        'pct_total_turmas_display': pct_total_turmas_display,
        # Produção Diária
        'producao_diaria': producao_diaria,
        'acumulado_periodo': acumulado_periodo,
        # Produção por Modelo
        'prod_por_produto': prod_por_produto,
        # Pendências do Período
        'pendencias_periodo': pendencias_periodo,
    }
    return render(request, 'bladder/relatorios.html', context)


@login_required
@lider_bladder_required
def relatorios_exportar_excel(request):
    """Exportação sanitizada em Excel do relatório mensal via openpyxl alinhada ao relatório visual."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    hoje = timezone.localdate()
    try:
        mes = int(request.GET.get('mes', hoje.month))
    except (ValueError, TypeError):
        mes = hoje.month
    try:
        ano = int(request.GET.get('ano', hoje.year))
    except (ValueError, TypeError):
        ano = hoje.year

    turno_filtro = request.GET.get('turno', 'TODOS').strip().upper()
    if turno_filtro not in ('TURMA_A', 'TURMA_B'):
        turno_filtro = 'TODOS'

    modelo_filtro = request.GET.get('modelo', 'TODOS').strip()

    primeiro_dia = datetime.date(ano, mes, 1)
    ultimo_dia = datetime.date(ano, mes, calendar.monthrange(ano, mes)[1])

    ordens = OrdemProducaoBladder.objects.filter(
        data_programada__range=[primeiro_dia, ultimo_dia]
    ).exclude(status='CANCELADA').select_related('processo', 'produto', 'criado_por').order_by('data_programada', 'numero_ordem')

    if turno_filtro in ('TURMA_A', 'TURMA_B'):
        ordens = ordens.filter(turma_prevista=turno_filtro)

    if modelo_filtro and modelo_filtro != 'TODOS':
        if modelo_filtro.isdigit():
            ordens = ordens.filter(produto_id=int(modelo_filtro))
        else:
            ordens = ordens.filter(produto__codigo=modelo_filtro)

    fechamentos_mes = FechamentoTurnoBladder.objects.filter(
        data_turno__range=[primeiro_dia, ultimo_dia],
        status='CONCLUIDO'
    )
    if turno_filtro in ('TURMA_A', 'TURMA_B'):
        fechamentos_mes = fechamentos_mes.filter(turma=turno_filtro)

    itens_fech_mes = ItemFechamentoTurnoBladder.objects.filter(
        fechamento__in=fechamentos_mes, quantidade_apurada=True
    ).select_related('fechamento', 'ordem', 'ordem__produto', 'fechamento__operador')

    if modelo_filtro and modelo_filtro != 'TODOS':
        if modelo_filtro.isdigit():
            itens_fech_mes = itens_fech_mes.filter(ordem__produto_id=int(modelo_filtro))
        else:
            itens_fech_mes = itens_fech_mes.filter(ordem__produto__codigo=modelo_filtro)

    ordens_nao_apuradas = list(ordens.filter(quantidade_apurada=False))
    ordens = ordens.filter(quantidade_apurada=True)
    wb = openpyxl.Workbook()

    # Sanitização contra formula injection
    def sanitize(v):
        if isinstance(v, str) and v.startswith(('=', '+', '-', '@')):
            return "'" + v
        return v

    if ordens_nao_apuradas:
        ws_nao = wb.create_sheet('Quantidade não apurada')
        ws_nao.append(['OP', 'Processo', 'Produto', 'Meta (referência)', 'Apuração'])
        for op_nao in ordens_nao_apuradas:
            ws_nao.append([sanitize(op_nao.numero_ordem), sanitize(op_nao.processo.nome), sanitize(op_nao.produto.codigo if op_nao.produto else ''), op_nao.quantidade_planejada, 'Quantidade não apurada; parâmetros e qualidade registrados'])

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    align_center = Alignment(horizontal="center", vertical="center")
    align_left = Alignment(horizontal="left", vertical="center")

    # Aba 1: Detalhe das OPs
    ws1 = wb.active
    ws1.title = f"Ordens {mes:02d}-{ano}"

    headers_ws1 = [
        "Número OP", "Data", "Turma", "Processo", "Código Bladder", "Medida", "Descrição",
        "Demanda Nova", "Saldo Inc.", "Total Programado", "Realizado", "Excedente", "Pendência", "Diferença",
        "% Cumprimento", "Status"
    ]

    for col_num, h_text in enumerate(headers_ws1, 1):
        cell = ws1.cell(row=1, column=col_num, value=h_text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center

    for r_idx, op in enumerate(ordens, 2):
        pct = (op.quantidade_realizada / op.quantidade_planejada * 100) if op.quantidade_planejada > 0 else None
        row_values = [
            sanitize(op.numero_ordem),
            op.data_programada.strftime('%d/%m/%Y'),
            sanitize(op.get_turma_prevista_display()),
            sanitize(op.processo.nome if op.processo else ""),
            sanitize(op.produto.codigo if op.produto else ""),
            sanitize(op.produto.medida if op.produto else ""),
            sanitize(op.produto.descricao if op.produto else ""),
            op.quantidade_nova,
            op.saldo_anterior_incorporado,
            op.quantidade_planejada,
            op.quantidade_realizada,
            op.excedente,
            op.saldo_gerado,
            op.diferenca,
            formatar_percentual(pct),
            sanitize(op.status_visual),
        ]

        for col_num, val in enumerate(row_values, 1):
            cell = ws1.cell(row=r_idx, column=col_num, value=val)
            if isinstance(val, int):
                cell.alignment = align_center
            else:
                cell.alignment = align_left

    for col in ws1.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws1.column_dimensions[col_letter].width = max(max_len + 3, 12)

    # Aba 2: Produção por Modelo
    ws2 = wb.create_sheet(title="Por Modelo")
    headers_ws2 = [
        "Código", "Medida", "Descrição", "Qtd OPs", "Demanda Nova", "Saldo Inc.",
        "Total Programado", "Realizado", "Excedente", "Pendência", "Diferença", "% Cumprimento"
    ]

    for col_num, h_text in enumerate(headers_ws2, 1):
        cell = ws2.cell(row=1, column=col_num, value=h_text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center

    produtos_agrupados = ordens.values(
        'produto__id', 'produto__codigo', 'produto__descricao'
    ).annotate(
        qtd_ops=Count('id'),
        programado=Sum('quantidade_planejada'),
        demanda_nova=Sum('quantidade_nova'),
        saldo_inc=Sum('saldo_anterior_incorporado'),
    ).order_by('produto__codigo')

    for r_idx, p in enumerate(produtos_agrupados, 2):
        p_id = p['produto__id']
        prog = p['programado'] or 0
        ops_p = ordens.filter(produto_id=p_id)
        itens_p = itens_fech_mes.filter(ordem__produto_id=p_id) if itens_fech_mes.exists() else None

        if itens_p and itens_p.exists():
            real = itens_p.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
            excedente = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_p)
            pendencia = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_p)
        else:
            real = ops_p.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
            excedente = sum(op.excedente for op in ops_p)
            pendencia = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_p if op.status in ['CONCLUIDA', 'PARCIAL'])

        diferenca = real - prog
        pct = (real / prog * 100) if prog > 0 else None
        prod_obj = ProdutoBladder.objects.filter(id=p_id).first()
        medida = prod_obj.medida if prod_obj else ""

        row_p = [
            sanitize(p['produto__codigo']),
            sanitize(medida),
            sanitize(p['produto__descricao']),
            p['qtd_ops'],
            p['demanda_nova'] or 0,
            p['saldo_inc'] or 0,
            prog,
            real,
            excedente,
            pendencia,
            diferenca,
            formatar_percentual(pct),
        ]
        for col_num, val in enumerate(row_p, 1):
            cell = ws2.cell(row=r_idx, column=col_num, value=val)
            if isinstance(val, int):
                cell.alignment = align_center
            else:
                cell.alignment = align_left

    for col in ws2.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws2.column_dimensions[col_letter].width = max(max_len + 3, 12)

    # Aba 3: Resumo Mensal e Desempenho por Turno / Turmas
    ws3 = wb.create_sheet(title="Resumo e Turmas")
    ws3.cell(row=1, column=1, value="Indicador").font = header_font
    ws3.cell(row=1, column=1).fill = header_fill
    ws3.cell(row=1, column=2, value="Valor").font = header_font
    ws3.cell(row=1, column=2).fill = header_fill

    prog_a = ordens.filter(turma_prevista='TURMA_A').aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    prog_b = ordens.filter(turma_prevista='TURMA_B').aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    if itens_fech_mes.filter(fechamento__turma='TURMA_A').exists():
        itens_a = itens_fech_mes.filter(fechamento__turma='TURMA_A')
        prod_a = itens_a.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_a = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_a)
        pendencia_a = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_a)
    else:
        ops_a = ordens.filter(turma_prevista='TURMA_A')
        prod_a = ops_a.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_a = sum(op.excedente for op in ops_a)
        pendencia_a = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_a if op.status in ['CONCLUIDA', 'PARCIAL'])

    if itens_fech_mes.filter(fechamento__turma='TURMA_B').exists():
        itens_b = itens_fech_mes.filter(fechamento__turma='TURMA_B')
        prod_b = itens_b.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_b = sum(max(0, it.quantidade_realizada - it.quantidade_programada) for it in itens_b)
        pendencia_b = sum(max(0, it.quantidade_programada - it.quantidade_realizada) for it in itens_b)
    else:
        ops_b = ordens.filter(turma_prevista='TURMA_B')
        prod_b = ops_b.aggregate(s=Sum('quantidade_realizada'))['s'] or 0
        excedente_b = sum(op.excedente for op in ops_b)
        pendencia_b = sum(max(0, op.quantidade_planejada - op.quantidade_realizada) for op in ops_b if op.status in ['CONCLUIDA', 'PARCIAL'])

    tot_prog = ordens.aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    tot_real = prod_a + prod_b if itens_fech_mes.exists() else (ordens.aggregate(s=Sum('quantidade_realizada'))['s'] or 0)
    tot_excedente = excedente_a + excedente_b
    tot_pendencia = pendencia_a + pendencia_b
    tot_diferenca = tot_real - tot_prog
    pct_geral = (tot_real / tot_prog * 100) if tot_prog > 0 else None

    resumo_linhas = [
        ("Mês / Ano", f"{mes:02d}/{ano}"),
        ("Filtro Turno", turno_filtro),
        ("Filtro Modelo", modelo_filtro),
        ("Total de OPs no Período", ordens.count()),
        ("Total Programado", f"{tot_prog} un"),
        ("Total Realizado", f"{tot_real} un"),
        ("Excedente Total", f"{tot_excedente} un"),
        ("Pendência Total", f"{tot_pendencia} un"),
        ("Diferença Líquida Geral", f"{tot_diferenca} un"),
        ("Percentual de Cumprimento Geral", formatar_percentual(pct_geral)),
        ("Turma A - Programado", f"{prog_a} un"),
        ("Turma A - Realizado", f"{prod_a} un"),
        ("Turma A - Excedente", f"{excedente_a} un"),
        ("Turma A - Pendência", f"{pendencia_a} un"),
        ("Turma A - Diferença", f"{prod_a - prog_a} un"),
        ("Turma A - % Cumprimento", formatar_percentual((prod_a / prog_a * 100) if prog_a > 0 else None)),
        ("Turma B - Programado", f"{prog_b} un"),
        ("Turma B - Realizado", f"{prod_b} un"),
        ("Turma B - Excedente", f"{excedente_b} un"),
        ("Turma B - Pendência", f"{pendencia_b} un"),
        ("Turma B - Diferença", f"{prod_b - prog_b} un"),
        ("Turma B - % Cumprimento", formatar_percentual((prod_b / prog_b * 100) if prog_b > 0 else None)),
        ("Total Consolidado - Programado", f"{prog_a + prog_b} un"),
        ("Total Consolidado - Realizado", f"{prod_a + prod_b} un"),
        ("Total Consolidado - Excedente", f"{tot_excedente} un"),
        ("Total Consolidado - Pendência", f"{tot_pendencia} un"),
        ("Total Consolidado - Diferença", f"{tot_diferenca} un"),
        ("Total Consolidado - % Cumprimento", formatar_percentual(((prod_a + prod_b) / (prog_a + prog_b) * 100) if (prog_a + prog_b) > 0 else None)),
    ]

    for r_idx, (ind, val) in enumerate(resumo_linhas, 2):
        ws3.cell(row=r_idx, column=1, value=ind).alignment = align_left
        ws3.cell(row=r_idx, column=2, value=val).alignment = align_center

    ws3.column_dimensions['A'].width = 36
    ws3.column_dimensions['B'].width = 24

    # Aba 4: Produção Diária
    ws4 = wb.create_sheet(title="Produção Diária")
    headers_ws4 = ["Data", "Turma A", "Turma B", "Total do Dia"]
    for col_num, h_text in enumerate(headers_ws4, 1):
        cell = ws4.cell(row=1, column=col_num, value=h_text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center

    dias_prod = {}
    if itens_fech_mes.exists():
        for item in itens_fech_mes:
            dt = item.fechamento.data_turno
            turma = item.fechamento.turma
            qtd = item.quantidade_realizada
            if dt not in dias_prod:
                dias_prod[dt] = {'data': dt, 'turma_a': 0, 'turma_b': 0, 'total': 0}
            if turma == 'TURMA_A':
                dias_prod[dt]['turma_a'] += qtd
            elif turma == 'TURMA_B':
                dias_prod[dt]['turma_b'] += qtd
            dias_prod[dt]['total'] += qtd
    else:
        for op in ordens:
            if op.quantidade_realizada > 0:
                dt = op.data_programada
                turma = op.turma_prevista
                qtd = op.quantidade_realizada
                if dt not in dias_prod:
                    dias_prod[dt] = {'data': dt, 'turma_a': 0, 'turma_b': 0, 'total': 0}
                if turma == 'TURMA_A':
                    dias_prod[dt]['turma_a'] += qtd
                elif turma == 'TURMA_B':
                    dias_prod[dt]['turma_b'] += qtd
                dias_prod[dt]['total'] += qtd

    diaria_sorted = sorted(dias_prod.values(), key=lambda x: x['data'])
    acumulado_total = sum(d['total'] for d in diaria_sorted)

    for r_idx, d in enumerate(diaria_sorted, 2):
        ws4.cell(row=r_idx, column=1, value=d['data'].strftime('%d/%m/%Y')).alignment = align_center
        ws4.cell(row=r_idx, column=2, value=d['turma_a'] if d['turma_a'] > 0 else "-").alignment = align_center
        ws4.cell(row=r_idx, column=3, value=d['turma_b'] if d['turma_b'] > 0 else "-").alignment = align_center
        ws4.cell(row=r_idx, column=4, value=d['total']).alignment = align_center

    row_acum = len(diaria_sorted) + 2
    ws4.cell(row=row_acum, column=1, value="Acumulado do Período").font = header_font
    ws4.cell(row=row_acum, column=4, value=acumulado_total).font = header_font
    ws4.cell(row=row_acum, column=4).alignment = align_center

    for col in ws4.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws4.column_dimensions[col_letter].width = max(max_len + 3, 16)

    # Aba 5: Pendências do Período
    ws5 = wb.create_sheet(title="Pendências do Período")
    headers_ws5 = [
        "Data Fechamento", "Turno", "Número OP", "Processo / Equipamento", "Código Bladder", "Medida",
        "Programado", "Realizado", "Pendência", "Categorias do Desvio", "O que aconteceu? (Descrição)"
    ]
    for col_num, h_text in enumerate(headers_ws5, 1):
        cell = ws5.cell(row=1, column=col_num, value=h_text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center

    pendencias = []
    if itens_fech_mes.exists():
        for item in itens_fech_mes.filter(saldo_gerado__gt=0).select_related(
            'fechamento', 'ordem', 'ordem__produto', 'ordem__processo', 'ordem__processo__maquina'
        ).prefetch_related('categorias').order_by('fechamento__data_turno', 'ordem__numero_ordem'):
            pendencias.append([
                item.fechamento.data_turno.strftime('%d/%m/%Y'),
                sanitize(item.fechamento.get_turma_display()),
                sanitize(item.ordem.numero_ordem),
                sanitize(item.ordem.processo.nome if item.ordem.processo else ""),
                sanitize(item.ordem.produto.codigo if item.ordem.produto else ""),
                sanitize(item.ordem.produto.medida if item.ordem.produto else ""),
                item.quantidade_programada,
                item.quantidade_realizada,
                item.saldo_gerado,
                sanitize(item.categorias_display),
                sanitize(item.descricao_desvio or item.motivo_outro or ""),
            ])
    else:
        saldos_fallback = SaldoPendenteBladder.objects.filter(
            op_origem__in=ordens,
            quantidade__gt=0
        ).select_related('op_origem', 'produto', 'fechamento', 'op_origem__processo')
        for s in saldos_fallback:
            dt_f = s.fechamento.data_turno if s.fechamento else s.op_origem.data_programada
            turma_f = s.fechamento.get_turma_display() if s.fechamento else s.op_origem.turma_responsavel_fechamento
            proc_f = s.op_origem.processo.nome if (s.op_origem and s.op_origem.processo) else ""
            pendencias.append([
                dt_f.strftime('%d/%m/%Y'),
                sanitize(turma_f),
                sanitize(s.op_origem.numero_ordem),
                sanitize(proc_f),
                sanitize(s.produto.codigo if s.produto else ""),
                sanitize(s.produto.medida if s.produto else ""),
                s.op_origem.quantidade_planejada,
                s.op_origem.quantidade_realizada,
                s.quantidade,
                sanitize(s.op_origem.motivo_pendencia or "-"),
                sanitize(s.op_origem.motivo_pendencia or "-"),
            ])

    for r_idx, row_pend in enumerate(pendencias, 2):
        for col_num, val in enumerate(row_pend, 1):
            cell = ws5.cell(row=r_idx, column=col_num, value=val)
            if isinstance(val, int):
                cell.alignment = align_center
            else:
                cell.alignment = align_left

    for col in ws5.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws5.column_dimensions[col_letter].width = max(max_len + 3, 16)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response['Content-Disposition'] = f'attachment; filename="Fechamento_Bladder_{mes:02d}_{ano}.xlsx"'
    wb.save(response)
    return response


# ==============================================================================
# PASSAGEM DE TURNO — COMUNICAÇÃO OPERACIONAL ENTRE TURMAS A/B
# ==============================================================================

@login_required
@operador_ou_lider_bladder_required
def passagem_turno_criar(request):
    """
    Criação de mensagem de passagem de turno pelo operador ou líder.
    Suporta criação geral ou vinculada a uma OP / Processo.
    """
    if request.method != 'POST':
        return redirect('bladder:operador')

    form = MensagemPassagemTurnoForm(request.POST)
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/operador/'

    if form.is_valid():
        tipo = form.cleaned_data['tipo']
        categoria = form.cleaned_data['categoria']
        prioridade = form.cleaned_data['prioridade']
        msg_texto = form.cleaned_data['mensagem']

        op_id = form.cleaned_data.get('ordem_producao_id')
        proc_id = form.cleaned_data.get('processo_id')
        maq_id = form.cleaned_data.get('maquina_id')
        prod_id = form.cleaned_data.get('produto_id')

        op = OrdemProducaoBladder.objects.filter(pk=op_id).first() if op_id else None
        proc = ProcessoBladder.objects.filter(pk=proc_id).first() if proc_id else None
        from maintenance.models import Machine
        maq = Machine.objects.filter(pk=maq_id).first() if maq_id else None
        prod = ProdutoBladder.objects.filter(pk=prod_id).first() if prod_id else None

        try:
            msg = criar_mensagem_passagem_turno(
                autor=request.user,
                mensagem=msg_texto,
                tipo=tipo,
                categoria=categoria,
                prioridade=prioridade,
                ordem_producao=op,
                processo=proc,
                maquina=maq,
                produto=prod,
            )
            messages.success(
                request,
                f"Recado registrado com sucesso para o próximo turno ({msg.get_turma_destino_display()} - {msg.data_turno_destino.strftime('%d/%m')})!"
            )
        except (ValueError, PermissionError) as e:
            messages.error(request, f"Erro ao registrar recado: {str(e)}")
    else:
        for err_field, err_msgs in form.errors.items():
            for m in err_msgs:
                messages.error(request, f"{m}")

    return redirect(next_url)


@login_required
@operador_ou_lider_bladder_required
def passagem_turno_acao(request, pk):
    """
    Executa ações sobre uma mensagem de passagem de turno:
    - CIENTE (leitura confirmada pelo usuário)
    - RESOLVIDO (para mensagens de acompanhamento)
    - REPASSAR (cria nova mensagem de acompanhamento para o próximo turno)
    """
    if request.method != 'POST':
        return redirect('bladder:operador')

    msg = get_object_or_404(MensagemPassagemTurnoBladder, pk=pk)
    acao = request.POST.get('acao', '').strip().upper()
    observacao = request.POST.get('observacao', '').strip()
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/operador/'

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

    try:
        if acao == 'CIENTE':
            acao_obj, created = registrar_ciencia_mensagem_turno(msg, request.user)
            if created:
                msg_txt = "Ciência registrada com sucesso!"
            else:
                msg_txt = "Você já havia registrado ciência nesta mensagem."
            if is_ajax:
                return JsonResponse({'success': True, 'acao': 'CIENTE', 'message': msg_txt})
            messages.success(request, msg_txt)

        elif acao == 'RESOLVIDO':
            resolver_mensagem_acompanhamento(msg, request.user, observacao)
            msg_txt = "Acompanhamento marcado como RESOLVIDO com sucesso!"
            if is_ajax:
                return JsonResponse({'success': True, 'acao': 'RESOLVIDO', 'message': msg_txt})
            messages.success(request, msg_txt)

        elif acao == 'REPASSAR':
            nova_msg = repassar_mensagem_acompanhamento(msg, request.user, observacao)
            msg_txt = (
                f"Recado repassado com sucesso para a "
                f"{nova_msg.get_turma_destino_display()} ({nova_msg.data_turno_destino.strftime('%d/%m')})!"
            )
            if is_ajax:
                return JsonResponse({'success': True, 'acao': 'REPASSAR', 'message': msg_txt, 'nova_id': nova_msg.id})
            messages.success(request, msg_txt)

        else:
            if is_ajax:
                return JsonResponse({'success': False, 'error': 'Ação inválida.'}, status=400)
            messages.error(request, "Ação inválida solicitada.")

    except (ValueError, PermissionError) as e:
        if is_ajax:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f"Erro: {str(e)}")

    return redirect(next_url)


@login_required
@lider_bladder_required
def passagem_turno_lista(request):
    """
    Painel de Gestão e Histórico de Passagens de Turno para o Líder Bladder.
    Permite busca, filtros avançados por período, tipo, prioridade, status, categoria
    e inspeção da cadeia completa de repasses.
    """
    tipo_filtro = request.GET.get('tipo', '').strip()
    categoria_filtro = request.GET.get('categoria', '').strip()
    prioridade_filtro = request.GET.get('prioridade', '').strip()
    status_filtro = request.GET.get('status', '').strip()
    turma_origem_filtro = request.GET.get('turma_origem', '').strip()
    turma_destino_filtro = request.GET.get('turma_destino', '').strip()
    dt_inicio_str = request.GET.get('data_inicio', '').strip()
    dt_fim_str = request.GET.get('data_fim', '').strip()
    q = request.GET.get('q', '').strip()

    qs = MensagemPassagemTurnoBladder.objects.all().select_related(
        'autor', 'ordem_producao', 'processo', 'maquina', 'produto',
        'resolvido_por', 'repassado_por', 'mensagem_origem'
    ).prefetch_related(
        'acoes__usuario'
    )

    if tipo_filtro:
        qs = qs.filter(tipo=tipo_filtro)
    if categoria_filtro:
        qs = qs.filter(categoria=categoria_filtro)
    if prioridade_filtro:
        qs = qs.filter(prioridade=prioridade_filtro)
    if status_filtro:
        qs = qs.filter(status=status_filtro)
    if turma_origem_filtro:
        qs = qs.filter(turma_origem=turma_origem_filtro)
    if turma_destino_filtro:
        qs = qs.filter(turma_destino=turma_destino_filtro)

    if dt_inicio_str:
        try:
            dt_inicio = datetime.datetime.strptime(dt_inicio_str, '%Y-%m-%d').date()
            qs = qs.filter(data_turno_origem__gte=dt_inicio)
        except ValueError:
            pass

    if dt_fim_str:
        try:
            dt_fim = datetime.datetime.strptime(dt_fim_str, '%Y-%m-%d').date()
            qs = qs.filter(data_turno_origem__lte=dt_fim)
        except ValueError:
            pass

    if q:
        qs = qs.filter(
            Q(mensagem__icontains=q) |
            Q(autor__first_name__icontains=q) |
            Q(autor__username__icontains=q) |
            Q(ordem_producao__numero_ordem__icontains=q)
        )

    # Ordenação por prioridade e data
    qs = qs.annotate(
        peso_prioridade=Case(
            When(prioridade='URGENTE', then=Value(1)),
            When(prioridade='IMPORTANTE', then=Value(2)),
            default=Value(3),
            output_field=IntegerField()
        )
    ).order_by('peso_prioridade', '-created_at')

    # Métricas agregadas
    total_geral = qs.count()
    total_informativos = qs.filter(tipo='INFORMATIVO').count()
    total_acompanhamentos = qs.filter(tipo='ACOMPANHAMENTO').count()
    total_abertas = qs.filter(status='ABERTA').count()
    total_resolvidas = qs.filter(status='RESOLVIDA').count()
    total_repassadas = qs.filter(status='REPASSADA').count()
    total_urgentes = qs.filter(prioridade='URGENTE').count()

    context = {
        'mensagens': qs,
        'total_geral': total_geral,
        'total_informativos': total_informativos,
        'total_acompanhamentos': total_acompanhamentos,
        'total_abertas': total_abertas,
        'total_resolvidas': total_resolvidas,
        'total_repassadas': total_repassadas,
        'total_urgentes': total_urgentes,
        'tipo_filtro': tipo_filtro,
        'categoria_filtro': categoria_filtro,
        'prioridade_filtro': prioridade_filtro,
        'status_filtro': status_filtro,
        'turma_origem_filtro': turma_origem_filtro,
        'turma_destino_filtro': turma_destino_filtro,
        'data_inicio': dt_inicio_str,
        'data_fim': dt_fim_str,
        'q': q,
        'tipos_choices': MensagemPassagemTurnoBladder.TIPO_CHOICES,
        'categorias_choices': MensagemPassagemTurnoBladder.CATEGORIA_CHOICES,
        'prioridades_choices': MensagemPassagemTurnoBladder.PRIORIDADE_CHOICES,
        'status_choices': MensagemPassagemTurnoBladder.STATUS_CHOICES,
        'turma_choices': MensagemPassagemTurnoBladder.TURMA_CHOICES,
    }
    return render(request, 'bladder/passagem_turno_lista.html', context)


@login_required
@operador_ou_lider_bladder_required
def recados_criados_lista(request):
    """
    Tela de Listagem e Acompanhamento de Recados Criados para o Próximo Turno.
    Acessível por Operadores, Apoio e Liderança do Setor de Bladder.
    Permite:
    - Visualizar todos os recados deixados pela equipe (ou histórico geral);
    - Acompanhar confirmações de leitura (ciência) dos operadores do próximo turno;
    - Consultar ocorrências resolvidas ou repassadas;
    - Criar novos recados para o próximo turno diretamente pela tela.
    """
    hoje = timezone.localdate()
    turma_atual, _, _ = calcular_turma_do_dia(hoje)
    prox_data, prox_turma, _, _ = calcular_proximo_turno_operacional(hoje)

    visao = request.GET.get('visao', 'meu_turno').strip()
    tipo_filtro = request.GET.get('tipo', '').strip()
    categoria_filtro = request.GET.get('categoria', '').strip()
    prioridade_filtro = request.GET.get('prioridade', '').strip()
    status_filtro = request.GET.get('status', '').strip()
    turma_origem_filtro = request.GET.get('turma_origem', '').strip()
    dt_inicio_str = request.GET.get('data_inicio', '').strip()
    dt_fim_str = request.GET.get('data_fim', '').strip()
    q = request.GET.get('q', '').strip()

    qs = MensagemPassagemTurnoBladder.objects.all().select_related(
        'autor', 'ordem_producao', 'ordem_producao__produto', 'processo', 'maquina', 'produto',
        'resolvido_por', 'repassado_por', 'mensagem_origem'
    ).prefetch_related(
        'acoes__usuario'
    )

    if visao == 'meu_turno':
        qs_turno = qs.filter(data_turno_origem=hoje)
        if turma_atual:
            qs_turno = qs_turno.filter(turma_origem=turma_atual)
        if not qs_turno.exists() and qs.filter(autor=request.user).exists():
            qs = qs.filter(autor=request.user)
        else:
            qs = qs_turno
    elif visao == 'meus':
        qs = qs.filter(autor=request.user)
    elif visao == 'abertas':
        qs = qs.filter(status='ABERTA', tipo='ACOMPANHAMENTO')
    elif visao == 'resolvidas':
        qs = qs.filter(status='RESOLVIDA')

    if tipo_filtro:
        qs = qs.filter(tipo=tipo_filtro)
    if categoria_filtro:
        qs = qs.filter(categoria=categoria_filtro)
    if prioridade_filtro:
        qs = qs.filter(prioridade=prioridade_filtro)
    if status_filtro:
        qs = qs.filter(status=status_filtro)
    if turma_origem_filtro:
        qs = qs.filter(turma_origem=turma_origem_filtro)

    if dt_inicio_str:
        try:
            dt_inicio = datetime.datetime.strptime(dt_inicio_str, '%Y-%m-%d').date()
            qs = qs.filter(data_turno_origem__gte=dt_inicio)
        except ValueError:
            pass

    if dt_fim_str:
        try:
            dt_fim = datetime.datetime.strptime(dt_fim_str, '%Y-%m-%d').date()
            qs = qs.filter(data_turno_origem__lte=dt_fim)
        except ValueError:
            pass

    if q:
        qs = qs.filter(
            Q(mensagem__icontains=q) |
            Q(autor__first_name__icontains=q) |
            Q(autor__last_name__icontains=q) |
            Q(autor__username__icontains=q) |
            Q(ordem_producao__numero_ordem__icontains=q)
        )

    qs = qs.annotate(
        peso_prioridade=Case(
            When(prioridade='URGENTE', then=Value(1)),
            When(prioridade='IMPORTANTE', then=Value(2)),
            default=Value(3),
            output_field=IntegerField()
        )
    ).order_by('peso_prioridade', '-created_at')

    # Contadores para os cards informativos
    recados_hoje_count = MensagemPassagemTurnoBladder.objects.filter(data_turno_origem=hoje).count()
    abertos_count = MensagemPassagemTurnoBladder.objects.filter(status='ABERTA', tipo='ACOMPANHAMENTO').count()
    resolvidos_count = MensagemPassagemTurnoBladder.objects.filter(status='RESOLVIDA').count()
    urgentes_count = MensagemPassagemTurnoBladder.objects.filter(prioridade='URGENTE').count()
    total_criados = MensagemPassagemTurnoBladder.objects.count()

    turma_dict = dict(MensagemPassagemTurnoBladder.TURMA_CHOICES)

    context = {
        'mensagens': qs,
        'hoje': hoje,
        'turma_atual': turma_atual,
        'turma_atual_display': turma_dict.get(turma_atual, turma_atual) if turma_atual else 'Sem Escala',
        'prox_data': prox_data,
        'prox_turma': prox_turma,
        'prox_turma_display': turma_dict.get(prox_turma, prox_turma) if prox_turma else '',
        'visao': visao,
        'tipo_filtro': tipo_filtro,
        'categoria_filtro': categoria_filtro,
        'prioridade_filtro': prioridade_filtro,
        'status_filtro': status_filtro,
        'turma_origem_filtro': turma_origem_filtro,
        'data_inicio': dt_inicio_str,
        'data_fim': dt_fim_str,
        'q': q,
        'recados_hoje_count': recados_hoje_count,
        'abertos_count': abertos_count,
        'resolvidos_count': resolvidos_count,
        'urgentes_count': urgentes_count,
        'total_criados': total_criados,
        'tipos_choices': MensagemPassagemTurnoBladder.TIPO_CHOICES,
        'categorias_choices': MensagemPassagemTurnoBladder.CATEGORIA_CHOICES,
        'prioridades_choices': MensagemPassagemTurnoBladder.PRIORIDADE_CHOICES,
        'status_choices': MensagemPassagemTurnoBladder.STATUS_CHOICES,
        'turma_choices': MensagemPassagemTurnoBladder.TURMA_CHOICES,
        'form_mensagem': MensagemPassagemTurnoForm(),
    }
    return render(request, 'bladder/recados_criados_lista.html', context)


@login_required
@operador_ou_lider_bladder_required
def passagem_turno_editar(request, pk):
    """
    Edição de recado existente em-place pelo autor ou líder.
    Mantém o mesmo registro ativo e grava o texto anterior em HistoricoEdicaoMensagemTurnoBladder,
    eliminando duplicações indesejadas na interface.
    """
    msg = get_object_or_404(MensagemPassagemTurnoBladder, pk=pk)
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/operador/'

    if request.method == 'POST':
        form = EditarMensagemPassagemTurnoForm(request.POST)
        if form.is_valid():
            try:
                editar_mensagem_passagem_turno(
                    mensagem_id=msg.id,
                    usuario=request.user,
                    novo_texto=form.cleaned_data['mensagem'],
                    novo_tipo=form.cleaned_data.get('tipo'),
                    nova_categoria=form.cleaned_data.get('categoria'),
                    nova_prioridade=form.cleaned_data.get('prioridade'),
                )
                messages.success(request, "Recado operacional atualizado com sucesso!")
            except (ValueError, PermissionError) as e:
                messages.error(request, str(e))
        else:
            for field, errs in form.errors.items():
                for err in errs:
                    messages.error(request, err)

    return redirect(next_url)


# ==============================================================================
# VIEWS DO NOVO ESTOQUE DE BLADDERS ACABADOS
# ==============================================================================

@login_required
@operador_ou_lider_bladder_required
def estoque_lista(request):
    """
    Ambiente de Gestão e Consulta de Estoque de Bladders Acabados.
    Apresenta semáforo (Crítico, Atenção, Normal, Não configurado), cobertura em dias,
    movimentações recentes e botões de ação (Entrada, Saída, Ajuste e Gerar OP).
    """
    resumo = obter_resumo_estoque_bladders()

    # Filtro opcional por situação (CRITICO, ATENCAO, NORMAL, NAO_CONFIGURADO)
    situacao_filtro = request.GET.get('situacao', '').strip().upper()
    itens = resumo['itens']
    if situacao_filtro:
        itens = [i for i in itens if i['situacao'] == situacao_filtro]

    # Últimas 30 movimentações no Ledger
    movimentacoes = MovimentacaoEstoqueBladder.objects.select_related(
        'produto', 'usuario', 'ordem_producao'
    ).order_by('-data_hora')[:30]

    form_mov = MovimentacaoEstoqueForm()
    form_ajuste = AjusteEstoqueForm()
    form_minimo = ConfigurarMinimoEstoqueForm()
    produtos = [i['produto'] for i in itens]
    pendentes_sync_dr201 = MovimentacaoEstoqueBladder.objects.filter(
        tipo__in=['ENTRADA', 'SAIDA'],
        sincronizado_dr201=False
    ).count()

    context = {
        'resumo': resumo,
        'itens': itens,
        'produtos': produtos,
        'movimentacoes': movimentacoes,
        'situacao_filtro': situacao_filtro,
        'form_mov': form_mov,
        'mov_error': request.session.pop('bladder_mov_error', False),
        'mov_error_message': request.session.pop('bladder_mov_error_message', ''),
        'form_ajuste': form_ajuste,
        'form_minimo': form_minimo,
        'pendentes_sync_dr201': pendentes_sync_dr201,
        'is_lider': user_is_lider_bladder(request.user),
        'theme_class': 'theme-light',
        'is_lider_view': user_is_lider_bladder(request.user),
    }
    return render(request, 'bladder/estoque_lista.html', context)


@login_required
@operador_ou_lider_bladder_required
def estoque_movimentar(request):
    """Registra um lote e N volumes em uma movimentação, com réplica assíncrona."""
    if request.method != 'POST':
        return redirect('bladder:estoque_lista')

    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/estoque/'
    form = MovimentacaoEstoqueForm(request.POST)
    if not form.is_valid():
        request.session['bladder_mov_error'] = True
        erros_formulario = []
        for erros in form.errors.values():
            for erro in erros:
                messages.error(request, str(erro))
                erros_formulario.append(str(erro))
        request.session['bladder_mov_error_message'] = ' '.join(erros_formulario)
        return redirect(next_url)

    dados = form.cleaned_data
    produto = dados['produto']
    tipo = dados['tipo']
    quantidade = dados['quantidade']
    destino = dados.get('destino', '')
    data_turno = dados.get('data_turno') or timezone.localdate()
    turno_escolhido = dados.get('turno') or ('MANHÃ' if 6 <= timezone.localtime().hour < 18 else 'NOITE')
    turma_atual, _, _ = calcular_turma_do_dia(data_turno)

    try:
        movimentacoes, saldo_final = registrar_movimentacao_multipla_estoque(
            produto=produto,
            tipo=tipo,
            quantidade=quantidade,
            usuario=request.user,
            lote_etiqueta=dados['lote_etiqueta'],
            destino=destino,
            justificativa=dados.get('observacao', ''),
            data_turno=data_turno,
            turno_str=turno_escolhido,
            turma=turma_atual,
            disparar_sync=True,
            idempotency_key=dados.get('idempotency_key'),
        )

        if getattr(movimentacoes[0], '_idempotent_replay', False):
            request.session['bladder_mov_error'] = False
            request.session.pop('bladder_mov_error_message', None)
            messages.info(request, 'Este envio já foi registrado; o saldo e a DR-201 não foram duplicados.')
            return redirect(next_url)

        if tipo == 'SAIDA':
            quem = f" para {destino}" if destino else ""
            messages.success(
                request,
                f"Saída de {quantidade} volumes de {produto.codigo}{quem} registrada com sucesso! "
                f"Saldo restante: {saldo_final} un. Sincronização com a DR-201 encaminhada."
            )
        else:
            messages.success(
                request,
                f"Entrada física de {quantidade} volumes de {produto.codigo} confirmada com sucesso! "
                f"Novo saldo: {saldo_final} un. Sincronização com a DR-201 encaminhada."
            )
        request.session['bladder_mov_error'] = False
        request.session.pop('bladder_mov_error_message', None)

    except (ValueError, PermissionError) as e:
        request.session['bladder_mov_error'] = True
        request.session['bladder_mov_error_message'] = str(e)
        messages.error(request, str(e))
    except Exception as e:
        request.session['bladder_mov_error'] = True
        mensagem_erro = f"Erro ao processar movimentação: {e}"
        request.session['bladder_mov_error_message'] = mensagem_erro
        messages.error(request, mensagem_erro)

    return redirect(next_url)


@login_required
@lider_bladder_required
def estoque_ajuste(request, produto_id=None):
    """
    Ajuste auditado de inventário realizado pelo líder do setor.
    Registra saldo anterior, novo saldo e motivo.
    """
    if request.method != 'POST':
        return redirect('bladder:estoque_lista')

    form = AjusteEstoqueForm(request.POST)
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/estoque/'

    if form.is_valid():
        produto = form.cleaned_data.get('produto')
        if not produto and produto_id:
            produto = get_object_or_404(ProdutoBladder, pk=produto_id)

        if not produto:
            messages.error(request, "Selecione o modelo do Bladder para ajuste.")
            return redirect(next_url)

        novo_saldo = form.cleaned_data['novo_saldo']
        justificativa = form.cleaned_data['justificativa']
        hoje = timezone.localdate()
        turma_atual, _, _ = calcular_turma_do_dia(hoje)

        try:
            mov = registrar_ajuste_estoque(
                produto=produto,
                novo_saldo=novo_saldo,
                usuario=request.user,
                turma=turma_atual,
                justificativa=justificativa,
            )
            messages.success(request, f"Ajuste de inventário concluído para {produto.codigo}! Saldo ajustado de {mov.saldo_anterior} para {mov.saldo_posterior} un.")
        except (ValueError, PermissionError) as e:
            messages.error(request, str(e))
    else:
        for fld, errs in form.errors.items():
            for err in errs:
                messages.error(request, err)

    return redirect(next_url)


@login_required
@lider_bladder_required
def estoque_configurar_minimo(request, produto_id=None):
    """Configura o estoque mínimo de segurança de um modelo."""
    if request.method != 'POST':
        return redirect('bladder:estoque_lista')

    form = ConfigurarMinimoEstoqueForm(request.POST)
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/estoque/'

    if form.is_valid():
        produto = form.cleaned_data.get('produto')
        if not produto and produto_id:
            produto = get_object_or_404(ProdutoBladder, pk=produto_id)

        if not produto:
            messages.error(request, "Selecione o modelo do Bladder para configurar o estoque mínimo.")
            return redirect(next_url)

        novo_minimo = form.cleaned_data['estoque_minimo']
        produto.estoque_minimo = novo_minimo
        produto.save(update_fields=['estoque_minimo', 'updated_at'])
        messages.success(request, f"Estoque mínimo de {produto.codigo} atualizado para {novo_minimo} un.")
    else:
        for fld, errs in form.errors.items():
            for err in errs:
                messages.error(request, err)

    return redirect(next_url)


@login_required
@lider_bladder_required
def estoque_gerar_op(request, produto_id):
    """
    Ação rápida 'GERAR OP' a partir do estoque para modelo crítico ou com déficit.
    Calcula a sugestão inicial (mínimo - estoque atual) e redireciona para o formulário de OP.
    """
    produto = get_object_or_404(ProdutoBladder, pk=produto_id)
    sugestao = produto.sugestao_op
    if sugestao <= 0:
        sugestao = 10  # sugestão mínima de lote padrão se já estiver no mínimo

    return redirect(f"/bladder/ordens/nova/?produto_id={produto.id}&qtd={sugestao}")


@login_required
@operador_ou_lider_bladder_required
def estoque_auditoria_dr201(request):
    """Rota de auditoria DR-201 descontinuada a pedido do cliente. Redireciona para o estoque."""
    return redirect('bladder:estoque_lista')


@login_required
@lider_bladder_required
def estoque_sincronizar_dr201(request):
    """
    Sincroniza manualmente movimentações pendentes com a planilha Google Sheets DR-201.
    Ação exclusiva da liderança para contingência ou pós-queda de conexão.
    """
    resultado = sincronizar_movimentacoes_pendentes_dr201()
    total = resultado['total']
    sucessos = resultado['sucessos']
    falhas = resultado['falhas']

    if total == 0:
        messages.info(request, "Todas as movimentações já estão 100% sincronizadas com a DR-201.")
    elif falhas == 0:
        messages.success(request, f"Sincronização com a DR-201 concluída com sucesso! {sucessos} movimentação(ões) replicada(s).")
    else:
        messages.warning(request, f"Sincronização parcial com a DR-201: {sucessos} sucesso(s), {falhas} falha(s). Verifique a conexão com o Google Sheets.")

    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/estoque/'
    return redirect(next_url)


# ==============================================================================
# ATIVIDADES OPERACIONAIS DO TURNO (AÇÕES)
# ==============================================================================

@login_required
@operador_ou_lider_bladder_required
def atividade_operacional_criar(request):
    """Registra uma atividade operacional simples no turno."""
    if request.method != 'POST':
        return redirect('bladder:operador')

    form = AtividadeOperacionalForm(request.POST)
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/operador/'

    if form.is_valid():
        hoje = timezone.localdate()
        turma_atual, _, _ = calcular_turma_do_dia(hoje)
        try:
            atv = criar_atividade_operacional_turno(
                tipo_atividade=form.cleaned_data['tipo_atividade'],
                usuario=request.user,
                data_turno=hoje,
                turma=turma_atual,
                processo=form.cleaned_data.get('processo'),
                maquina=form.cleaned_data.get('maquina'),
                produto=form.cleaned_data.get('produto'),
                quantidade=form.cleaned_data.get('quantidade'),
                observacao=form.cleaned_data.get('observacao'),
            )
            messages.success(request, f"Atividade '{atv.tipo_atividade.nome}' registrada com sucesso no turno!")
        except (ValueError, PermissionError) as e:
            messages.error(request, str(e))
    else:
        for fld, errs in form.errors.items():
            for err in errs:
                messages.error(request, err)

    return redirect(next_url)


@login_required
@operador_ou_lider_bladder_required
def atividade_operacional_concluir(request, pk):
    """Conclui uma atividade operacional com um clique."""
    if request.method != 'POST':
        return redirect('bladder:operador')

    obs = request.POST.get('observacao', '').strip()
    next_url = request.POST.get('next_url') or request.META.get('HTTP_REFERER') or '/bladder/operador/'
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

    try:
        atv = concluir_atividade_operacional_turno(atividade_id=pk, usuario=request.user, observacao=obs)
        msg_txt = f"Atividade '{atv.tipo_atividade.nome}' concluída com sucesso!"
        if is_ajax:
            return JsonResponse({'success': True, 'message': msg_txt, 'id': atv.id})
        messages.success(request, msg_txt)
    except (ValueError, PermissionError) as e:
        if is_ajax:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, str(e))

    return redirect(next_url)


@login_required
def boas_vindas_view(request):
    """
    Tela de Boas-Vindas Contextual pós-login para o setor de Bladder.
    Exibe dados reais do turno, OPs do dia, manuseios transferidos, recados e situação de estoque.
    Marca 'bladder_welcome_seen' = True para evitar loops.
    """
    if request.user.username != 'noturno_bladder' and user_is_operador_bladder(request.user):
        if not registrar_primeira_boas_vindas(request.user):
            return redirect('bladder:dashboard' if user_is_lider_bladder(request.user) else 'bladder:operador')

    request.session['bladder_welcome_seen'] = True
    request.session.modified = True

    agora = timezone.localtime(timezone.now())
    hora = agora.hour
    if 5 <= hora < 12:
        saudacao = "BOM DIA"
    elif 12 <= hora < 18:
        saudacao = "BOA TARDE"
    else:
        saudacao = "BOA NOITE"

    nome_operador = (request.user.first_name or request.user.username)
    hoje = agora.date()
    turma_hoje, is_ajuste, motivo_ajuste = calcular_turma_do_dia(hoje)
    turma_display = "Turma A" if turma_hoje == 'TURMA_A' else ("Turma B" if turma_hoje == 'TURMA_B' else turma_hoje)

    is_apoio, apoio_obj = verificar_usuario_apoio_no_dia(request.user, hoje)
    is_lider = user_is_lider_bladder(request.user)

    if is_apoio:
        papel_usuario = "Apoio Operacional"
    elif is_lider:
        papel_usuario = "Liderança de Produção / PCP"
    else:
        papel_usuario = f"Operador Titular — {turma_display}"

    # Resumo das OPs do dia
    ordens = OrdemProducaoBladder.objects.filter(
        data_programada=hoje
    ).exclude(status='CANCELADA').select_related('processo', 'produto').order_by('-prioridade', 'numero_ordem')

    total_ops = ordens.count()
    total_planejado = ordens.aggregate(s=Sum('quantidade_planejada'))['s'] or 0
    total_realizado = sum(op.quantidade_realizada for op in ordens)
    progresso_pct = round((total_realizado / total_planejado * 100), 1) if total_planejado > 0 else 0

    # Manuseios recebidos
    manuseios_recebidos = TransferenciaManuseioBladder.objects.filter(
        data_turno_destino=hoje,
        turma_destino=turma_hoje,
        status__in=['ENCAMINHADO', 'RETOMADO']
    ).select_related('extrusao__ordem__produto', 'operador_transferiu')

    # Recados recebidos
    recados = obter_mensagens_recebidas_turno(
        data_turno=hoje,
        turma=turma_hoje,
        usuario=request.user,
        apenas_ativas=True
    )
    recados_urgentes = sum(1 for r in recados if r.prioridade == 'URGENTE')

    # Alerta semafórico de estoque
    resumo_estoque = obter_resumo_estoque_bladders()
    itens_estoque = resumo_estoque if isinstance(resumo_estoque, list) else resumo_estoque.get('itens', [])
    produtos_criticos = [p for p in itens_estoque if p.get('situacao') == 'CRITICO']
    produtos_atencao = [p for p in itens_estoque if p.get('situacao') == 'ATENCAO']

    # Montagem da lista estruturada de atividades do dia
    atividades_resumo = []

    # 1. Produção / OPs
    if total_ops > 0:
        ops_detalhes = [f"{op.numero_ordem_curto}: {op.produto.codigo if op.produto else 'Bladder'} ({op.quantidade_planejada} un)" for op in ordens[:3]]
        detalhe_str = " | ".join(ops_detalhes)
        atividades_resumo.append({
            'numero': 1,
            'titulo': 'Ordens de Produção do Turno',
            'descricao': f'{total_ops} OP(s) programada(s) hoje &bull; Meta: {total_planejado} un',
            'detalhes': detalhe_str,
            'status': 'progresso',
            'badge': f'{progresso_pct}% concluído' if progresso_pct > 0 else f'{total_planejado} un',
            'badge_class': 'bg-success text-white' if progresso_pct >= 100 else 'bg-warning text-dark',
            'icone': 'bi-gear-wide-connected'
        })
    else:
        atividades_resumo.append({
            'numero': 1,
            'titulo': 'Ordens de Produção do Turno',
            'descricao': 'Nenhuma OP programada no momento.',
            'detalhes': 'Aguardando liberação de novos lotes pelo PCP.',
            'status': 'vazio',
            'badge': '0 OPs',
            'badge_class': 'bg-secondary text-white',
            'icone': 'bi-calendar-check'
        })

    # 2. Manuseios Recebidos
    total_manuseios = manuseios_recebidos.count()
    if total_manuseios > 0:
        atividades_resumo.append({
            'numero': 2,
            'titulo': 'Continuidade de Manuseios',
            'descricao': f'{total_manuseios} lote(s) de tarugo(s) recebidos da equipe anterior.',
            'detalhes': 'Aguardando pesagem, resfriamento, corte ou inspeção dimensional.',
            'status': 'alerta',
            'badge': f'{total_manuseios} pendente(s)',
            'badge_class': 'bg-warning text-dark',
            'icone': 'bi-box-arrow-in-down'
        })
    else:
        atividades_resumo.append({
            'numero': 2,
            'titulo': 'Continuidade de Manuseios',
            'descricao': 'Nenhum manuseio pendente transferido pelo turno anterior.',
            'detalhes': 'Posto de trabalho limpo e sem fila acumulada.',
            'status': 'ok',
            'badge': 'Liberado',
            'badge_class': 'bg-success text-white',
            'icone': 'bi-check2-circle'
        })

    # 3. Recados da Passagem
    if recados_urgentes > 0:
        atividades_resumo.append({
            'numero': 3,
            'titulo': 'Passagem de Turno & Avisos',
            'descricao': f'{recados_urgentes} recado(s) urgente(s) registrado(s) para o seu turno!',
            'detalhes': 'Atenção às orientações deixadas pela equipe anterior.',
            'status': 'urgente',
            'badge': f'{recados_urgentes} urgente(s)',
            'badge_class': 'bg-danger text-white',
            'icone': 'bi-exclamation-octagon-fill'
        })
    elif len(recados) > 0:
        atividades_resumo.append({
            'numero': 3,
            'titulo': 'Passagem de Turno & Avisos',
            'descricao': f'{len(recados)} recado(s) ativo(s) na passagem de turno.',
            'detalhes': 'Orientações operacionais registradas para acompanhamento.',
            'status': 'info',
            'badge': f'{len(recados)} ativo(s)',
            'badge_class': 'bg-info text-dark',
            'icone': 'bi-chat-left-text'
        })
    else:
        atividades_resumo.append({
            'numero': 3,
            'titulo': 'Passagem de Turno & Avisos',
            'descricao': 'Sem recados pendentes ou ocorrências críticas registradas.',
            'detalhes': 'Troca de turno realizada sem pendências.',
            'status': 'ok',
            'badge': 'Tudo em ordem',
            'badge_class': 'bg-success text-white',
            'icone': 'bi-chat-check'
        })

    # 4. Alerta Semafórico de Estoque
    if produtos_criticos:
        crit_list = []
        for p in produtos_criticos[:3]:
            prod_obj = p.get('produto')
            if prod_obj and hasattr(prod_obj, 'codigo_com_medida'):
                crit_list.append(prod_obj.codigo_com_medida)
            else:
                cod = p.get('codigo', '')
                med = p.get('medida', '')
                crit_list.append(f"{cod} - {med}" if med else cod)
        crit_nomes = ", ".join(filter(None, crit_list))
        detalhe_msg = f'Priorizar reposição imediata: {crit_nomes}' if crit_nomes else 'Modelos com saldo físico abaixo da margem de segurança.'
        atividades_resumo.append({
            'numero': 4,
            'titulo': 'Alerta de Estoque &bull; Bladders Acabados',
            'descricao': f'{len(produtos_criticos)} modelo(s) em estoque CRÍTICO!',
            'detalhes': detalhe_msg,
            'status': 'urgente',
            'badge': f'{len(produtos_criticos)} crítico(s)',
            'badge_class': 'bg-danger text-white',
            'icone': 'bi-boxes'
        })
    elif produtos_atencao:
        atencao_list = []
        for p in produtos_atencao[:3]:
            prod_obj = p.get('produto')
            if prod_obj and hasattr(prod_obj, 'codigo_com_medida'):
                atencao_list.append(prod_obj.codigo_com_medida)
            else:
                cod = p.get('codigo', '')
                med = p.get('medida', '')
                atencao_list.append(f"{cod} - {med}" if med else cod)
        atencao_nomes = ", ".join(filter(None, atencao_list))
        detalhe_msg = f'Modelos em alerta: {atencao_nomes}' if atencao_nomes else 'Acompanhe a curva de consumo durante o turno.'
        atividades_resumo.append({
            'numero': 4,
            'titulo': 'Alerta de Estoque &bull; Bladders Acabados',
            'descricao': f'{len(produtos_atencao)} modelo(s) em nível de ATENÇÃO preventiva.',
            'detalhes': detalhe_msg,
            'status': 'alerta',
            'badge': f'{len(produtos_atencao)} atenção',
            'badge_class': 'bg-warning text-dark',
            'icone': 'bi-boxes'
        })
    else:
        atividades_resumo.append({
            'numero': 4,
            'titulo': 'Alerta de Estoque &bull; Bladders Acabados',
            'descricao': 'Saldo físico de bladders balanceado e acima do limite de segurança.',
            'detalhes': 'Todos os modelos ativos com cobertura adequada de estoque.',
            'status': 'ok',
            'badge': 'Estoque Normal',
            'badge_class': 'bg-success text-white',
            'icone': 'bi-shield-check'
        })

    context = {
        'saudacao': saudacao,
        'nome_operador': nome_operador,
        'papel_usuario': papel_usuario,
        'hoje': hoje,
        'turma_hoje': turma_hoje,
        'turma_display': turma_display,
        'is_ajuste': is_ajuste,
        'motivo_ajuste': motivo_ajuste,
        'is_lider': is_lider,
        'ordens': ordens[:6],
        'total_ops': total_ops,
        'total_planejado': total_planejado,
        'total_realizado': total_realizado,
        'progresso_pct': progresso_pct,
        'manuseios_recebidos': manuseios_recebidos,
        'total_manuseios_recebidos': total_manuseios,
        'recados': recados[:5],
        'total_recados': len(recados),
        'recados_urgentes': recados_urgentes,
        'produtos_criticos': produtos_criticos,
        'produtos_atencao': produtos_atencao,
        'atividades_resumo': atividades_resumo,
        'theme_class': 'theme-dark',
        'is_operador_view': True,
        'hide_navbar': True,
        'hide_footer': True,
    }
    return render(request, 'bladder/bem_vindo.html', context)


@login_required
@operador_ou_lider_bladder_required
def estacao_noturna_ativar(request):
    """
    Ativação auditada do período noturno por operador diurno ou líder.
    Transiciona a sessão para 'noturno_bladder' e redireciona para a estação noturna.
    """
    if request.method != 'POST':
        return redirect('bladder:operador')
    try:
        sessao = ativar_estacao_noturna(request.user, request)
        messages.success(request, f"Estação Noturna Bladder #{sessao.id} ativada com sucesso.")
    except Exception as e:
        messages.error(request, f"Erro ao ativar estação noturna: {str(e)}")
        return redirect('bladder:operador')
    return redirect('bladder:estacao_noturna')


def estacao_noturna_view(request):
    """
    Interface restrita da Estação Noturna de Retiradas de Bladder.
    Apresenta apenas 3 campos operacionais (Modelo, Lote, Volume), leitor USB e histórico da sessão.
    """
    if not request.user.is_authenticated:
        return redirect('login')

    # Modelos de Bladder ativos para seleção
    produtos = ProdutoBladder.objects.filter(ativo=True).order_by('codigo')

    sessao_id = request.session.get('sessao_noturna_id')
    sessao_ativa = None
    if sessao_id:
        sessao_ativa = SessaoNoturnaBladder.objects.filter(id=sessao_id).first()
    if not sessao_ativa:
        sessao_ativa = SessaoNoturnaBladder.objects.filter(status='ATIVA').order_by('-data_hora_inicio').first()

    # Histórico de saídas da sessão ativa ou do turno atual
    if sessao_ativa:
        saidas = MovimentacaoEstoqueBladder.objects.filter(
            tipo='SAIDA',
            data_hora__gte=sessao_ativa.data_hora_inicio
        ).select_related('produto', 'usuario').order_by('-data_hora')[:50]
    else:
        saidas = MovimentacaoEstoqueBladder.objects.filter(
            tipo='SAIDA',
            data_turno=timezone.localdate()
        ).select_related('produto', 'usuario').order_by('-data_hora')[:30]

    context = {
        'produtos': produtos,
        'saidas': saidas,
        'sessao_ativa': sessao_ativa,
        'theme_class': 'theme-light',
        'agora': timezone.localtime(timezone.now()),
        'is_noturno': True,
    }
    return render(request, 'bladder/noturno_estacao.html', context)


def estacao_noturna_retirar(request):
    """
    Submissão de retirada de Bladder acabado pelo leitor USB ou teclado.
    Validação atômica de saldo e registro na DR-201 com idempotência.
    """
    if request.method != 'POST':
        return redirect('bladder:estacao_noturna')

    produto_id = request.POST.get('produto_id')
    lote = request.POST.get('lote', '')
    volume = request.POST.get('volume')
    idempotency_key = request.POST.get('idempotency_key')

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('Accept', '')

    try:
        mov = saida_estoque_noturna(
            produto_id=produto_id,
            lote=lote,
            volume=volume,
            request=request,
            idempotency_key=idempotency_key,
        )
        msg = f"Saída confirmada: {mov.quantidade} un de {mov.produto.codigo} (Lote {mov.lote_etiqueta}). Saldo restante: {mov.saldo_posterior} un."
        if is_ajax:
            return JsonResponse({
                'success': True,
                'message': msg,
                'saldo_restante': mov.saldo_posterior,
                'item': {
                    'produto': mov.produto.codigo_com_medida,
                    'lote': mov.lote_etiqueta,
                    'volume': mov.quantidade,
                    'hora': timezone.localtime(mov.data_hora).strftime('%H:%M:%S'),
                }
            })
        messages.success(request, msg)
    except Exception as e:
        if is_ajax:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f"Erro na retirada: {str(e)}")

    return redirect('bladder:estacao_noturna')


def estacao_noturna_encerrar(request):
    """
    Encerra a sessão noturna e autentica o operador diurno via modal com credenciais.
    """
    if request.method != 'POST':
        return redirect('bladder:estacao_noturna')

    username = request.POST.get('username', '').strip()
    password = request.POST.get('password', '')

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('Accept', '')

    user = authenticate(request, username=username, password=password)
    if not user or not user_is_operador_bladder(user):
        err_msg = "Credenciais inválidas ou usuário sem permissão no Setor de Bladder."
        if is_ajax:
            return JsonResponse({'success': False, 'error': err_msg}, status=401)
        messages.error(request, err_msg)
        return redirect('bladder:estacao_noturna')

    try:
        encerrar_estacao_noturna(user, request)
        messages.success(request, f"Bem-vindo, {user.first_name or user.username}! Turno diurno iniciado.")
        if is_ajax:
            return JsonResponse({'success': True, 'redirect_url': '/bladder/bem-vindo/'})
        return redirect('bladder:boas_vindas')
    except Exception as e:
        if is_ajax:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f"Erro ao encerrar estação noturna: {str(e)}")
        return redirect('bladder:estacao_noturna')




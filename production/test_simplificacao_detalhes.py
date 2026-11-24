import datetime
from django.test import TestCase, Client
from django.contrib.auth.models import User, Group
from django.urls import reverse
from django.utils import timezone

from maintenance.models import Sector, Machine, Technician, Allocation
from matrizaria.models import TipoServicoMatrizaria, SolicitacaoServicoMatrizaria
from production.models import (
    ProductionShift,
    ProductionMachineConfig,
    ProductionCavityConfig,
    ProductionDowntimeEvent,
    ProductionMachineStateInterval,
)
from production.services import (
    ProductionStateService,
    get_active_shift,
    get_previous_shift,
)


class MachineDetailSimplificationTestCase(TestCase):
    databases = {"default", "scada"}

    def setUp(self):
        self.setor = Sector.objects.create(nome="Vulcanização")
        self.machine = Machine.objects.create(nome="Prensa 01", setor=self.setor)
        self.machine_config = ProductionMachineConfig.objects.create(machine=self.machine)
        self.cavity = ProductionCavityConfig.objects.create(
            machine_config=self.machine_config,
            nome="Cavidade 01"
        )

        # Configurar Turnos padrão: Turno A (06:00-18:00) e Turno B (18:00-06:00)
        self.shift_a, _ = ProductionShift.objects.get_or_create(
            nome="Turno A",
            defaults={
                "horario_inicial": datetime.time(6, 0),
                "horario_final": datetime.time(18, 0),
                "atravessa_meia_noite": False,
                "ativo": True,
                "ordem_exibicao": 1,
            }
        )
        self.shift_b, _ = ProductionShift.objects.get_or_create(
            nome="Turno B",
            defaults={
                "horario_inicial": datetime.time(18, 0),
                "horario_final": datetime.time(6, 0),
                "atravessa_meia_noite": True,
                "ativo": True,
                "ordem_exibicao": 2,
            }
        )

        # Usuário Líder de Produção para acesso às views
        self.user_leader = User.objects.create_user(username="lider_teste", password="password123")
        self.group_leader, _ = Group.objects.get_or_create(name="Liderança de Produção")
        self.user_leader.groups.add(self.group_leader)

        self.client = Client()
        self.client.force_login(self.user_leader)

        self.url = reverse("production:machine_detail", kwargs={"pk": self.machine_config.pk})

    def test_default_filter_loads_current_shift(self):
        """Ao abrir a página sem parâmetros de período, o sistema deve carregar os dados do TURNO ATUAL."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        # Contexto deve indicar período ativo 'turno_atual'
        self.assertEqual(response.context["filters"]["periodo_ativo"], "turno_atual")

        # No template, o botão 'Turno Atual' deve estar marcado como ativo
        content = response.content.decode("utf-8")
        self.assertIn("btn-primary text-white fw-bold active", content)
        self.assertIn("Turno Atual", content)

        # Início e fim do filtro devem corresponder ao turno ativo
        active_shift = get_active_shift()
        self.assertEqual(
            response.context["filters"]["inicio_str"],
            active_shift["shift_start_dt"].strftime("%Y-%m-%dT%H:%M")
        )
        self.assertEqual(
            response.context["filters"]["fim_str"],
            active_shift["shift_end_dt"].strftime("%Y-%m-%dT%H:%M")
        )

    def test_quick_filter_turno_anterior(self):
        """O atalho 'Turno Anterior' deve carregar o período do turno imediatamente anterior."""
        response = self.client.get(self.url + "?periodo=turno_anterior")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["filters"]["periodo_ativo"], "turno_anterior")

        prev_shift = get_previous_shift()
        self.assertEqual(
            response.context["filters"]["inicio_str"],
            prev_shift["shift_start_dt"].strftime("%Y-%m-%dT%H:%M")
        )
        self.assertEqual(
            response.context["filters"]["fim_str"],
            prev_shift["shift_end_dt"].strftime("%Y-%m-%dT%H:%M")
        )

    def test_quick_filters_hoje_ontem_7d(self):
        """Valida atalhos Hoje, Ontem e Últimos 7 dias."""
        # Hoje
        res_hoje = self.client.get(self.url + "?periodo=hoje")
        self.assertEqual(res_hoje.status_code, 200)
        self.assertEqual(res_hoje.context["filters"]["periodo_ativo"], "hoje")

        # Ontem
        res_ontem = self.client.get(self.url + "?periodo=ontem")
        self.assertEqual(res_ontem.status_code, 200)
        self.assertEqual(res_ontem.context["filters"]["periodo_ativo"], "ontem")

        # 7d
        res_7d = self.client.get(self.url + "?periodo=7d")
        self.assertEqual(res_7d.status_code, 200)
        self.assertEqual(res_7d.context["filters"]["periodo_ativo"], "7d")

    def test_custom_period_filter(self):
        """Período personalizado via início e fim."""
        start_str = "2026-11-20T08:00"
        end_str = "2026-11-20T17:00"
        response = self.client.get(f"{self.url}?inicio={start_str}&fim={end_str}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["filters"]["periodo_ativo"], "custom")
        self.assertEqual(response.context["filters"]["inicio_str"], start_str)
        self.assertEqual(response.context["filters"]["fim_str"], end_str)
        self.assertIsNone(response.context["date_error_msg"])

    def test_invalid_period_intervals_handled_safely(self):
        """Intervalo inválido (início > fim) deve exibir mensagem amigável e usar fallback seguro."""
        start_str = "2026-11-22T08:00"
        end_str = "2026-11-20T08:00"
        response = self.client.get(f"{self.url}?inicio={start_str}&fim={end_str}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["date_error_msg"], "O início do período não pode ser posterior ao fim.")
        self.assertContains(response, "O início do período não pode ser posterior ao fim.")

    def test_overnight_shift_calculation_across_midnight(self):
        """Se o usuário acessar às 02:00, o turno atual deve ter começado às 18:00 do dia anterior."""
        # 24/11/2026 02:00 (Turno B iniciado em 23/11 18:00 e término em 24/11 06:00)
        dt_02am = timezone.make_aware(datetime.datetime(2026, 11, 24, 2, 0))
        shift_curr = get_active_shift(dt_02am)
        self.assertEqual(shift_curr["nome"], "Turno B")
        self.assertEqual(shift_curr["shift_start_dt"], timezone.make_aware(datetime.datetime(2026, 11, 23, 18, 0)))
        self.assertEqual(shift_curr["shift_end_dt"], timezone.make_aware(datetime.datetime(2026, 11, 24, 6, 0)))

        # Turno anterior ao Turno B deve ser o Turno A (23/11 06:00 às 23/11 18:00)
        shift_prev = get_previous_shift(dt_02am)
        self.assertEqual(shift_prev["nome"], "Turno A")
        self.assertEqual(shift_prev["shift_start_dt"], timezone.make_aware(datetime.datetime(2026, 11, 23, 6, 0)))
        self.assertEqual(shift_prev["shift_end_dt"], timezone.make_aware(datetime.datetime(2026, 11, 23, 18, 0)))

    def test_ui_sections_removed_and_indicators_preserved(self):
        """
        Valida que:
        - Linha do Tempo Operacional gráfica NÃO aparece.
        - Seção de Anomalias de Parâmetros de Processo NÃO aparece.
        - Os 6 cards resumidos com indicadores operacionais CONTINUAM aparecendo.
        """
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        # Não deve conter a seção antiga nem a barra gráfica
        self.assertNotIn("Linha do Tempo Operacional", content)
        self.assertNotIn("timeline-segment", content)
        self.assertNotIn("Anomalias de Parâmetros de Processo", content)

        # Deve conter o novo container dos Indicadores Operacionais
        self.assertIn("Indicadores Operacionais do Período", content)

        # Todos os 6 cards de resumo de tempo e eventos devem estar presentes
        self.assertIn("Tempo Produzindo", content)
        self.assertIn("Tempo Parado", content)
        self.assertIn("Sem Comunicação", content)
        self.assertIn("Ciclos de Produção", content)
        self.assertIn("Quantidade de Paradas", content)
        self.assertIn("Duração Média Parada", content)

    def test_unified_interventions_pagination_and_stability(self):
        """Valida que o Histórico Unificado de Intervenções tem paginação de 10 itens por página com ordenação estável."""
        # Criar tipo de serviço da Matrizaria
        tipo_servico = TipoServicoMatrizaria.objects.create(nome="Limpeza de Matriz")

        now = timezone.now()
        # Criar 15 solicitações com timestamps decrescentes
        for i in range(15):
            SolicitacaoServicoMatrizaria.objects.create(
                prensa=self.machine,
                tipo_servico=tipo_servico,
                descricao_solicitacao=f"Intervenção #{i+1}",
                solicitado_por=self.user_leader,
                data_solicitacao=now - timezone.timedelta(minutes=i*10),
            )

        # Página 1 com 7d para cobrir todas
        res_p1 = self.client.get(f"{self.url}?periodo=7d&page_intervencoes=1")
        self.assertEqual(res_p1.status_code, 200)
        page1_obj = res_p1.context["page_intervencoes_obj"]
        self.assertEqual(len(page1_obj), 10)
        self.assertEqual(page1_obj.paginator.count, 15)
        self.assertEqual(page1_obj.paginator.num_pages, 2)
        self.assertTrue(page1_obj.has_next())

        # Página 2
        res_p2 = self.client.get(f"{self.url}?periodo=7d&page_intervencoes=2")
        self.assertEqual(res_p2.status_code, 200)
        page2_obj = res_p2.context["page_intervencoes_obj"]
        self.assertEqual(len(page2_obj), 5)
        self.assertTrue(page2_obj.has_previous())

        # Registros devem ser distintos entre páginas e ordenados cronologicamente (mais recente para mais antigo)
        p1_ids = [item["id"] for item in page1_obj]
        p2_ids = [item["id"] for item in page2_obj]
        self.assertEqual(len(set(p1_ids).intersection(set(p2_ids))), 0)
        self.assertGreater(page1_obj[0]["data_referencia"], page2_obj[0]["data_referencia"])

    def test_independent_paginations_paradas_and_intervencoes(self):
        """As duas tabelas paginadas (Paradas e Intervenções) devem navegar de forma independente."""
        tipo_servico = TipoServicoMatrizaria.objects.create(nome="Ajuste Mecânico")
        now = timezone.now()

        # Criar 15 paradas
        for i in range(15):
            ProductionDowntimeEvent.objects.create(
                machine_config=self.machine_config,
                inicio=now - timezone.timedelta(hours=i+1, minutes=30),
                fim=now - timezone.timedelta(hours=i+1),
                motivo_geral="Ajuste de molde"
            )

        # Criar 15 intervenções
        for i in range(15):
            SolicitacaoServicoMatrizaria.objects.create(
                prensa=self.machine,
                tipo_servico=tipo_servico,
                descricao_solicitacao=f"Serviço #{i}",
                solicitado_por=self.user_leader,
                data_solicitacao=now - timezone.timedelta(hours=i+1),
            )

        # Acessar: page_paradas=2 e page_intervencoes=1
        url_nav = f"{self.url}?periodo=7d&page_paradas=2&page_intervencoes=1"
        response = self.client.get(url_nav)
        self.assertEqual(response.status_code, 200)

        page_paradas = response.context["page_obj"]
        page_interv = response.context["page_intervencoes_obj"]

        self.assertEqual(page_paradas.number, 2)
        self.assertEqual(page_interv.number, 1)

        # Links de paginação nas paradas devem preservar page_intervencoes=1
        content = response.content.decode("utf-8")
        self.assertIn("page_paradas=", content)
        self.assertIn("page_intervencoes=", content)

        # Acessar: page_paradas=1 e page_intervencoes=2
        url_nav2 = f"{self.url}?periodo=7d&page_paradas=1&page_intervencoes=2"
        response2 = self.client.get(url_nav2)
        self.assertEqual(response2.status_code, 200)

        self.assertEqual(response2.context["page_obj"].number, 1)
        self.assertEqual(response2.context["page_intervencoes_obj"].number, 2)

    def test_kpis_consider_all_records_not_just_current_page(self):
        """Garante que os KPIs do período consideram TODOS os registros filtrados, e não apenas os 10 da página atual."""
        now = timezone.now()
        # Criar 15 eventos de parada, cada um com 10 minutos (600s) = total 9000s
        for i in range(15):
            ProductionDowntimeEvent.objects.create(
                machine_config=self.machine_config,
                inicio=now - timezone.timedelta(minutes=30 * (i + 1)),
                fim=now - timezone.timedelta(minutes=30 * (i + 1) - 10),
                motivo_geral="Manutenção Preventiva"
            )

        # Na página 1 (com apenas 10 eventos exibidos na tabela)
        response = self.client.get(f"{self.url}?periodo=7d&page=1")
        self.assertEqual(response.status_code, 200)

        # A tabela tem 10 itens
        self.assertEqual(len(response.context["events"]), 10)

        # Mas o KPI reflete TODOS os 15 eventos do período!
        kpi = response.context["kpi"]
        self.assertEqual(kpi["qtd_paradas"], 15)
        self.assertEqual(kpi["total_downtime_seconds"], 15 * 600)

from datetime import datetime, time
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from maintenance.models import Machine, Sector
from .models import (
    ProductionCavityConfig, ProductionCavityMatrixInstallation,
    ProductionCavityMatrixInstallationEvent, ProductionCavityShiftTarget,
    ProductionCavityShiftTargetEvent, ProductionMachineConfig, ProductionMatrixCatalog,
    ProductionShift,
)
from .services import ProductionLocalControlService, ProductionStateService, get_active_shift


class LocalProductionControlsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        leader_group, _ = Group.objects.get_or_create(name="Liderança de Produção")
        cls.leader = User.objects.create_user("leader_local", password="x")
        cls.leader.groups.add(leader_group)
        cls.operator = User.objects.create_user("operator_local", password="x")
        cls.operator.groups.add(Group.objects.create(name="Operadores"))
        sector = Sector.objects.create(nome="VULCANIZAÇÃO LOCAL")
        machine = Machine.objects.create(nome="PRENSA BOM 01", setor=sector, criticidade="ALTA")
        cfg = ProductionMachineConfig.objects.create(machine=machine)
        cls.cavity = ProductionCavityConfig.objects.create(machine_config=cfg, nome="Cavidade 01", ordem=1)
        cls.matrix_a = ProductionMatrixCatalog.objects.create(codigo="LOCAL-A", nome_exibicao="Modelo A")
        cls.matrix_b = ProductionMatrixCatalog.objects.create(codigo="LOCAL-B", nome_exibicao="Modelo B")
        cls.shift = ProductionShift.objects.create(
            nome="Turno manhã", horario_inicial=time(6), horario_final=time(14), ativo=True,
        )

    def test_manual_matrix_has_one_current_and_no_duplicate_event(self):
        self.assertTrue(ProductionLocalControlService.set_installed_matrix(
            self.cavity.id, self.matrix_a.id, "Instalação confirmada", self.leader,
        ))
        self.assertFalse(ProductionLocalControlService.set_installed_matrix(
            self.cavity.id, self.matrix_a.id, "Mesmo modelo", self.leader,
        ))
        self.assertTrue(ProductionLocalControlService.set_installed_matrix(
            self.cavity.id, self.matrix_b.id, "Correção", self.leader,
        ))
        self.assertEqual(ProductionCavityMatrixInstallation.objects.count(), 1)
        self.assertEqual(ProductionCavityMatrixInstallationEvent.objects.count(), 2)
        self.assertEqual(self.cavity.local_matrix_installation.matrix_catalog_id, self.matrix_b.id)

    def test_scada_value_does_not_replace_local_matrix(self):
        self.cavity.xid_matriz = "XID_MATRIZ_LOCAL"
        self.cavity.save(update_fields=["xid_matriz"])
        ProductionLocalControlService.set_installed_matrix(
            self.cavity.id, self.matrix_a.id, "Instalação verificada", self.leader,
        )
        ProductionStateService.process_scada_cycle({
            "XID_MATRIZ_LOCAL": {"str_value": "MATRIZ-ANTIGA", "value": 1},
        })
        cavities, *_ = ProductionStateService.build_cavities_data(
            self.cavity.machine_config,
            {"XID_MATRIZ_LOCAL": {"str_value": "MATRIZ-ANTIGA", "value": 1}},
        )
        self.assertEqual(cavities[0]["matriz_nome"], "Modelo A")
        self.assertEqual(ProductionCavityMatrixInstallationEvent.objects.count(), 1)

    def test_operator_cannot_change_matrix_or_target(self):
        with self.assertRaises(PermissionDenied):
            ProductionLocalControlService.set_installed_matrix(
                self.cavity.id, self.matrix_a.id, "Sem autorização", self.operator,
            )
        with self.assertRaises(PermissionDenied):
            ProductionLocalControlService.set_shift_target(
                self.cavity.id, 100, "Sem autorização", self.operator,
            )

    def test_target_of_current_shift_is_audited_and_visible(self):
        at = timezone.make_aware(datetime(2026, 11, 23, 8, 0))
        self.assertTrue(ProductionLocalControlService.set_shift_target(
            self.cavity.id, 100, "Meta acordada", self.leader, at_datetime=at,
        ))
        self.assertFalse(ProductionLocalControlService.set_shift_target(
            self.cavity.id, 100, "Sem mudança", self.leader, at_datetime=at,
        ))
        self.assertEqual(ProductionCavityShiftTarget.objects.count(), 1)
        self.assertEqual(ProductionCavityShiftTargetEvent.objects.count(), 1)
        target = ProductionCavityShiftTarget.objects.get()
        self.assertEqual(target.date, at.date())
        self.assertEqual(get_active_shift(at)["shift_obj"], self.shift)

    def test_press_scope_has_twelve_cards_and_thirty_two_cavities(self):
        cards = ProductionStateService.build_press_scope_cards([])
        self.assertEqual(len(cards), 12)
        self.assertEqual(sum(len(card["cavidades"]) for card in cards), 32)
        self.assertTrue(all(card["nao_configurado"] for card in cards))

    def test_post_permission_denied(self):
        self.client.force_login(self.operator)
        response = self.client.post(reverse("production:matrix_correct", args=[self.cavity.id]), {
            "matrix_catalog_id": self.matrix_a.id, "motivo": "Sem autorização",
        })
        self.assertEqual(response.status_code, 403)

    def test_dashboard_matrix_search_posts_catalog_choice(self):
        self.matrix_a.medida_str = "90/90-18"
        self.matrix_a.save(update_fields=["medida_str"])
        self.client.force_login(self.leader)
        response = self.client.get(reverse("production:dashboard"))
        self.assertContains(response, "production/matrix-search.js")
        self.assertContains(response, 'data-matrix-search="Nome, medida ou código"')
        self.assertRegex(response.content.decode(), r'data-search="LOCAL-A\s+90/90-18\s*"')

        response = self.client.post(reverse("production:matrix_correct", args=[self.cavity.id]), {
            "matrix_catalog_id": self.matrix_a.id,
            "motivo": "Modelo conferido na prensa",
        })
        self.assertEqual(response.status_code, 302)
        installation = ProductionCavityMatrixInstallation.objects.get(cavity_config=self.cavity)
        self.assertEqual(installation.matrix_catalog_id, self.matrix_a.id)

    def test_current_matrix_on_both_pages_requires_local_installation(self):
        self.cavity.xid_matriz = "XID_MATRIZ_LOCAL"
        self.cavity.save(update_fields=["xid_matriz"])
        scada_values = {"XID_MATRIZ_LOCAL": {"str_value": self.matrix_b.codigo}}
        self.client.force_login(self.leader)

        with (
            patch("production.services.scada_reader.get_last_values_batch", return_value=scada_values),
            patch("production.press_overview.production_by_cavity", return_value={self.cavity.id: 0}),
        ):
            dashboard = self.client.get(reverse("production:dashboard"))
            self.assertContains(dashboard, "Matriz:</span> <strong>Não informado</strong>")
            self.assertNotRegex(dashboard.content.decode(), r'value="[^"]+"[^>]*selected>Modelo B')
            overview = self.client.get(reverse("production:press_overview"))
            self.assertContains(overview, '<span class="cavity-model">Não informado</span>')
            self.assertFalse(ProductionCavityMatrixInstallation.objects.exists())

            ProductionLocalControlService.set_installed_matrix(
                self.cavity.id, self.matrix_a.id, "Instalação verificada", self.leader,
            )
            dashboard = self.client.get(reverse("production:dashboard"))
            self.assertContains(dashboard, "Matriz:</span> <strong>Modelo A</strong>")
            self.assertContains(dashboard, "Origem: Correção manual")
            overview = self.client.get(reverse("production:press_overview"))
            self.assertContains(overview, '<span class="cavity-model">Modelo A</span>')
            self.assertEqual(ProductionCavityMatrixInstallationEvent.objects.count(), 1)

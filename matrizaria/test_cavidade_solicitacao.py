from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from unittest.mock import patch

from maintenance.models import Machine, Sector
from production.models import (
    ProductionCavityConfig, ProductionMachineConfig, ProductionMatrixCatalog,
    ProductionCavityMatrixInstallation, ProductionCavityMatrixInstallationEvent,
)
from production.services import ProductionStateService
from .forms import SolicitacaoServicoForm
from .models import MatrizFisica, TipoServicoMatrizaria
from .services import MatrizariaService


class CavidadeSolicitacaoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("solicitante_cavidade", password="x")
        sector = Sector.objects.create(nome="VULCANIZAÇÃO CAVIDADE")
        cls.press_one = Machine.objects.create(nome="PRENSA BOM 01", setor=sector, criticidade="ALTA")
        cls.press_two = Machine.objects.create(nome="PRENSA BOM 02", setor=sector, criticidade="ALTA")
        cfg_one = ProductionMachineConfig.objects.create(machine=cls.press_one)
        cfg_two = ProductionMachineConfig.objects.create(machine=cls.press_two)
        cls.cavity_one = ProductionCavityConfig.objects.create(machine_config=cfg_one, nome="Cavidade 01", ordem=1)
        cls.cavity_one_other = ProductionCavityConfig.objects.create(machine_config=cfg_one, nome="Cavidade 02", ordem=2)
        cls.cavity_two = ProductionCavityConfig.objects.create(machine_config=cfg_two, nome="Cavidade 03", ordem=1)
        cls.change = TipoServicoMatrizaria.objects.create(
            nome="TROCA DE MATRIZ", exige_cavidade=True, exige_matriz_fisica=True,
        )
        cls.common = TipoServicoMatrizaria.objects.create(nome="AJUSTE", exige_cavidade=False)
        cls.checker = get_user_model().objects.create_user("conferente_cavidade", password="x")
        group_lider, _ = Group.objects.get_or_create(name="Liderança de Produção")
        cls.checker.groups.add(group_lider)
        cls.model_one = ProductionMatrixCatalog.objects.create(codigo="CAV-MODELO-1", nome_exibicao="Modelo 1")
        cls.model_two = ProductionMatrixCatalog.objects.create(codigo="CAV-MODELO-2", nome_exibicao="Modelo 2")
        cls.physical_one = MatrizFisica.objects.create(
            modelo=cls.model_one, identificador_estavel="CAV-FISICA-1", numero_sequencial=1,
        )
        cls.physical_two = MatrizFisica.objects.create(
            modelo=cls.model_two, identificador_estavel="CAV-FISICA-2", numero_sequencial=1,
        )

    def test_troca_exige_cavidade_na_abertura(self):
        with self.assertRaises(ValidationError):
            MatrizariaService.criar_solicitacao(
                prensa=self.press_one, tipo_servico=self.change, descricao_solicitacao="Troca programada",
                solicitado_por=self.user,
            )

    def test_servico_comum_nao_exige_cavidade(self):
        order = MatrizariaService.criar_solicitacao(
            prensa=self.press_one, tipo_servico=self.common, descricao_solicitacao="Ajustar ferramental",
            solicitado_por=self.user,
        )
        self.assertIsNone(order.cavidade_id)

    def test_cavidade_de_outra_prensa_rejeitada(self):
        with self.assertRaises(ValidationError):
            MatrizariaService.criar_solicitacao(
                prensa=self.press_one, cavidade=self.cavity_two, tipo_servico=self.change,
                descricao_solicitacao="Troca programada", solicitado_por=self.user,
            )

    def test_formulario_exige_cavidade_da_prensa(self):
        form = SolicitacaoServicoForm(data={
            "prensa": str(self.press_one.id), "tipo_servico": str(self.change.id),
            "cavidade": str(self.cavity_two.id), "prioridade": "NORMAL",
            "descricao_solicitacao": "Troca programada",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("cavidade", form.errors)

    def test_busca_da_matriz_fisica_preserva_o_exemplar_selecionado(self):
        self.model_one.medida_str = "90/90-18"
        self.model_one.save(update_fields=["medida_str"])
        form = SolicitacaoServicoForm(data={
            "prensa": str(self.press_one.id),
            "tipo_servico": str(self.change.id),
            "cavidade": str(self.cavity_one.id),
            "matriz_fisica": str(self.physical_one.id),
            "prioridade": "NORMAL",
            "descricao_solicitacao": "Troca programada",
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["matriz_fisica"], self.physical_one)
        field_html = str(form["matriz_fisica"])
        self.assertIn("data-matrix-search=", field_html)
        self.assertIn("Modelo 1 #001 · 90/90-18", field_html)
        self.assertIn('data-search="CAV-FISICA-1 90/90-18"', field_html)

    def test_servico_interno_sem_maquina_continua_valido(self):
        order = MatrizariaService.criar_solicitacao(
            prensa=None, destino="MATRIZARIA", tipo_servico=self.common,
            descricao_solicitacao="Serviço interno", solicitado_por=self.user,
        )
        self.assertIsNone(order.prensa_id)
        self.assertIsNone(order.cavidade_id)

    def _ready_for_review(self, kind=None, cavity=None, physical=None):
        order = MatrizariaService.criar_solicitacao(
            prensa=self.press_one,
            cavidade=cavity if cavity is not None else self.cavity_one,
            tipo_servico=kind if kind is not None else self.change,
            matriz_fisica=physical if physical is not None else self.physical_one,
            descricao_solicitacao="Serviço registrado para conferência",
            solicitado_por=self.user,
        )
        order.status = "AGUARDANDO_CONFERENCIA"
        order.versao += 1
        order.save(update_fields=["status", "versao"])
        return order

    def test_aprovacao_instala_exemplar_na_cavidade_certa(self):
        order = self._ready_for_review()
        # O técnico pode atualizar o exemplar informado na abertura.
        order.matriz_fisica = self.physical_two
        order.save(update_fields=["matriz_fisica"])
        approved = MatrizariaService.conferir_solicitacao(
            order.id, usuario_conferente=self.checker, aprovado=True,
            versao_esperada=order.versao,
        )
        self.assertEqual(approved.status, "CONCLUIDO")
        installation = ProductionCavityMatrixInstallation.objects.get(cavity_config=self.cavity_one)
        self.assertEqual(installation.matrix_catalog_id, self.model_two.id)
        self.assertEqual(installation.matrix_physical_id, self.physical_two.id)
        self.assertEqual(installation.source, "MATRIZARIA")
        self.assertEqual(installation.source_reference, f"SM #{order.id}")
        self.assertEqual(installation.updated_by_id, self.checker.id)
        self.assertFalse(ProductionCavityMatrixInstallation.objects.filter(
            cavity_config=self.cavity_one_other
        ).exists())
        event = ProductionCavityMatrixInstallationEvent.objects.get()
        self.assertEqual(event.solicitacao_matrizaria_id, order.id)
        self.assertEqual(event.changed_at, approved.data_conferencia)
        state = ProductionStateService.get_dashboard_state(scada_values={})
        press = next(machine for machine in state["machines"] if machine["id"] == self.cavity_one.machine_config_id)
        cavity = next(cavity for cavity in press["cavidades"] if cavity["id"] == self.cavity_one.id)
        self.assertEqual(cavity["matriz_id"], self.model_two.id)
        self.assertEqual(cavity["matriz_nome"], self.model_two.nome_exibicao)
        self.assertEqual(cavity["matriz_origem"], "Matrizaria")

    def test_rejeicao_e_tipo_comum_nao_instalam(self):
        rejected = self._ready_for_review()
        MatrizariaService.conferir_solicitacao(
            rejected.id, usuario_conferente=self.checker, aprovado=False,
            versao_esperada=rejected.versao, observacao="Necessita retrabalho",
        )
        common = self._ready_for_review(kind=self.common)
        MatrizariaService.conferir_solicitacao(
            common.id, usuario_conferente=self.checker, aprovado=True,
            versao_esperada=common.versao,
        )
        self.assertFalse(ProductionCavityMatrixInstallation.objects.exists())

    def test_legado_sem_cavidade_conclui_sem_instalacao(self):
        order = self._ready_for_review()
        order.cavidade = None
        order.save(update_fields=["cavidade"])
        approved = MatrizariaService.conferir_solicitacao(
            order.id, usuario_conferente=self.checker, aprovado=True,
            versao_esperada=order.versao,
        )
        self.assertEqual(approved.status, "CONCLUIDO")
        self.assertFalse(ProductionCavityMatrixInstallation.objects.exists())

    def test_legado_sem_exemplar_conclui_sem_instalacao(self):
        order = self._ready_for_review()
        order.matriz_fisica = None
        order.save(update_fields=["matriz_fisica"])
        approved = MatrizariaService.conferir_solicitacao(
            order.id, usuario_conferente=self.checker, aprovado=True,
            versao_esperada=order.versao,
        )
        self.assertEqual(approved.status, "CONCLUIDO")
        self.assertFalse(ProductionCavityMatrixInstallation.objects.exists())

    def test_reprocessamento_nao_duplica_nem_reverte_correcao(self):
        order = self._ready_for_review()
        approved = MatrizariaService.conferir_solicitacao(
            order.id, usuario_conferente=self.checker, aprovado=True,
            versao_esperada=order.versao,
        )
        from production.services import ProductionLocalControlService
        ProductionLocalControlService.set_installed_matrix(
            self.cavity_one.id, self.model_two.id, "Correção posterior", self.checker,
        )
        self.assertFalse(ProductionLocalControlService.apply_matrizaria_installation(
            approved, self.checker,
        ))
        installation = ProductionCavityMatrixInstallation.objects.get(cavity_config=self.cavity_one)
        self.assertEqual(installation.matrix_catalog_id, self.model_two.id)
        self.assertIsNone(installation.matrix_physical_id)
        self.assertEqual(installation.source, "MANUAL")
        self.assertEqual(ProductionCavityMatrixInstallationEvent.objects.count(), 2)

    def test_falha_na_integracao_desfaz_aprovacao(self):
        order = self._ready_for_review()
        with patch(
            "production.services.ProductionLocalControlService.apply_matrizaria_installation",
            side_effect=RuntimeError("Falha local"),
        ):
            with self.assertRaises(RuntimeError):
                MatrizariaService.conferir_solicitacao(
                    order.id, usuario_conferente=self.checker, aprovado=True,
                    versao_esperada=order.versao,
                )
        order.refresh_from_db()
        self.assertEqual(order.status, "AGUARDANDO_CONFERENCIA")
        self.assertFalse(ProductionCavityMatrixInstallationEvent.objects.exists())

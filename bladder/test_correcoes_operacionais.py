"""Regressões das correções operacionais de turno, extrusão e estoque."""
import datetime
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (BoasVindasTurnoBladder, ConfiguracaoEscalaBladder,
                     MovimentacaoEstoqueBladder, OrdemProducaoBladder,
                     PerfilOperacionalBladder, ProdutoBladder)
from .producao import manuseios_pendentes, registrar_producao
from .services import (boas_vindas_pendentes, registrar_primeira_boas_vindas,
                       registrar_movimentacao_multipla_estoque)
from .test_apontamentos_producao import preparar_fixtures


class BoasVindasPorTurnoTestCase(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user('operador_bv', password='senha123')
        self.usuario.groups.add(Group.objects.get_or_create(name='Operadores Bladder')[0])
        PerfilOperacionalBladder.objects.create(usuario=self.usuario, turma='TURMA_A')
        self.outro = User.objects.create_user('outro_bv', password='senha123')
        self.outro.groups.add(Group.objects.get(name='Operadores Bladder'))
        PerfilOperacionalBladder.objects.create(usuario=self.outro, turma='TURMA_A')
        ConfiguracaoEscalaBladder.objects.create(
            data_referencia=timezone.localdate(), turma_referencia='TURMA_A',
            hora_inicio=datetime.time(6), hora_fim=datetime.time(18), ativo=True)

    def test_login_repetido_outro_dispositivo_e_outro_colaborador(self):
        a, b = Client(), Client()
        for cliente in (a, b):
            cliente.post(reverse('login'), {'username': 'operador_bv', 'password': 'senha123'})
        self.assertEqual(a.get(reverse('home_redirect')).url, reverse('bladder:boas_vindas'))
        self.assertEqual(a.get(reverse('bladder:boas_vindas')).status_code, 200)
        self.assertEqual(a.get(reverse('bladder:boas_vindas')).status_code, 302)
        self.assertEqual(b.get(reverse('home_redirect')).url, reverse('bladder:operador'))
        a.get(reverse('logout'))
        a.post(reverse('login'), {'username': 'operador_bv', 'password': 'senha123'})
        self.assertEqual(a.get(reverse('home_redirect')).url, reverse('bladder:operador'))
        b.force_login(self.outro)
        self.assertEqual(b.get(reverse('home_redirect')).url, reverse('bladder:boas_vindas'))
        self.assertEqual(BoasVindasTurnoBladder.objects.filter(usuario=self.usuario).count(), 1)

    def test_ocorrencia_noturna_usa_data_de_inicio_e_proximo_turno(self):
        config = ConfiguracaoEscalaBladder.objects.get()
        config.hora_inicio, config.hora_fim = datetime.time(18), datetime.time(6)
        config.save()
        tz = timezone.get_current_timezone()
        data = timezone.localdate()
        noite = timezone.make_aware(datetime.datetime.combine(data, datetime.time(23)), tz)
        madrugada = noite + datetime.timedelta(hours=6)
        proxima_noite = noite + datetime.timedelta(days=1)
        self.assertTrue(registrar_primeira_boas_vindas(self.usuario, noite))
        self.assertFalse(boas_vindas_pendentes(self.usuario, madrugada))
        self.assertFalse(registrar_primeira_boas_vindas(self.usuario, madrugada))
        self.assertTrue(boas_vindas_pendentes(self.usuario, proxima_noite))
        self.assertTrue(registrar_primeira_boas_vindas(self.usuario, proxima_noite))
        self.assertEqual(BoasVindasTurnoBladder.objects.filter(usuario=self.usuario).count(), 2)


class ExtrusaoAbaixoMetaTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        preparar_fixtures(cls)

    def dados(self, qtd):
        return dict(quantidade_realizada=qtd, temperatura='90.5', velocidade_esteira='2.5',
                    velocidade_fuso='35.25', temperatura_tcu_1='50.1', temperatura_tcu_2='50.2',
                    temperatura_tcu_3='50.3', temperatura_tcu_4='50.4',
                    tipo_processamento='Normal', resfriamento='Tanque')

    def test_abaixo_igual_acima_meta_e_reenvio(self):
        for qtd in (76, 80, 84):
            with self.subTest(realizado=qtd):
                op = OrdemProducaoBladder.objects.create(
                    numero_ordem=f'OP-BLA-{uuid.uuid4().hex[:12]}', processo=self.processos['03'],
                    produto=self.produto, data_programada=self.hoje, turma_prevista='TURMA_A',
                    quantidade_planejada=80, quantidade_nova=80, criado_por=self.lider)
                chave = uuid.uuid4()
                extrusao, criada = registrar_producao(op.pk, self.operador, self.dados(qtd), chave)
                outra, criada_outra = registrar_producao(op.pk, self.operador, self.dados(qtd), chave)
                op.refresh_from_db()
                self.assertTrue(criada)
                self.assertFalse(criada_outra)
                self.assertEqual((extrusao.pk, outra.pk, op.quantidade_realizada, op.quantidade_planejada),
                                 (outra.pk, extrusao.pk, qtd, 80))
                self.assertEqual(extrusao.situacao, 'CONCLUIDA')
                self.assertEqual(op.apontamentos.filter(origem='PROCESSO').count(), 1)
                self.assertIn(extrusao.pk, list(manuseios_pendentes().values_list('pk', flat=True)))
                self.client.force_login(self.operador)
                tela = self.client.get(reverse('bladder:operador'))
                self.assertContains(tela, 'Máquina:')
                self.assertContains(tela, self.processos['03'].maquina.nome)
                self.assertContains(tela, 'Extrusão registrada e concluída.')
                formulario = self.client.get(reverse('bladder:producao_registrar', args=[op.pk]))
                self.assertContains(formulario, 'Produção abaixo da meta')
                self.assertContains(formulario, self.processos['03'].maquina.nome)
        for invalida in (-1, 0, 'invalida'):
            with self.subTest(quantidade=invalida), self.assertRaises(ValueError):
                registrar_producao(op.pk, self.operador, self.dados(invalida), uuid.uuid4())

    def test_falha_na_fila_reverte_extrusao_e_nao_libera_manuseio(self):
        op = OrdemProducaoBladder.objects.create(
            numero_ordem='OP-BLA-ROLLBACK', processo=self.processos['03'],
            produto=self.produto, data_programada=self.hoje, turma_prevista='TURMA_A',
            quantidade_planejada=80, criado_por=self.lider)
        with patch('bladder.sincronizacao_drs.enfileirar', side_effect=RuntimeError('falha')):
            with self.assertRaises(RuntimeError):
                registrar_producao(op.pk, self.operador, self.dados(76), uuid.uuid4())
        op.refresh_from_db()
        self.assertEqual((op.status, op.quantidade_realizada, op.quantidade_planejada), ('PENDENTE', 0, 80))
        self.assertFalse(op.apontamentos.exists())


class EstoqueDuplicidadeTestCase(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user('operador_estoque')
        self.outro = User.objects.create_user('outro_estoque')
        grupo = Group.objects.get_or_create(name='Operadores Bladder')[0]
        self.usuario.groups.add(grupo)
        self.outro.groups.add(grupo)
        PerfilOperacionalBladder.objects.create(usuario=self.usuario, turma='TURMA_A')
        PerfilOperacionalBladder.objects.create(usuario=self.outro, turma='TURMA_A')
        self.produto = ProdutoBladder.objects.create(codigo='BLA003', descricao='Teste', estoque_atual=50)

    def entrar(self, **kwargs):
        dados = dict(produto=self.produto, tipo='ENTRADA', quantidade=20, usuario=self.usuario,
                     lote_etiqueta='LOT001', disparar_sync=False)
        dados.update(kwargs)
        return registrar_movimentacao_multipla_estoque(**dados)[0][0]

    @override_settings(BLADDER_DUPLICATE_ENTRY_WINDOW_SECONDS=60)
    def test_janela_chave_e_movimentacoes_legitimas(self):
        chave = uuid.uuid4()
        primeiro = self.entrar(idempotency_key=chave)
        self.assertEqual(self.entrar(idempotency_key=chave).pk, primeiro.pk)
        with self.assertRaisesMessage(ValueError, 'Possível lançamento duplicado'):
            self.entrar(usuario=self.outro, destino='Outra origem informada', idempotency_key=uuid.uuid4())
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, 70)
        self.assertEqual(MovimentacaoEstoqueBladder.objects.count(), 1)
        self.entrar(quantidade=15)
        self.entrar(lote_etiqueta='LOT002')
        outro_produto = ProdutoBladder.objects.create(codigo='BLA004', descricao='Outro')
        self.entrar(produto=outro_produto)
        MovimentacaoEstoqueBladder.objects.filter(pk=primeiro.pk).update(
            data_hora=timezone.now() - datetime.timedelta(seconds=90))
        segundo = self.entrar()
        self.assertNotEqual(segundo.pk, primeiro.pk)
        self.assertEqual(self.entrar(idempotency_key=chave).pk, primeiro.pk)
        with self.assertRaisesMessage(ValueError, 'outra movimentação'):
            self.entrar(quantidade=7, idempotency_key=chave)

    @patch('bladder.services.disparar_sincronizacao_lote_dr201_async')
    def test_bloqueio_nao_agenda_dr201_adicional(self, disparar):
        with self.captureOnCommitCallbacks(execute=True):
            registrar_movimentacao_multipla_estoque(
                self.produto, 'ENTRADA', 20, self.usuario, lote_etiqueta='LOT001', disparar_sync=True)
            with self.assertRaisesMessage(ValueError, 'Possível lançamento duplicado'):
                registrar_movimentacao_multipla_estoque(
                    self.produto, 'ENTRADA', 20, self.outro, lote_etiqueta='LOT001', disparar_sync=True)
        disparar.assert_called_once()
        self.assertEqual(MovimentacaoEstoqueBladder.objects.count(), 1)

    def test_modal_expoe_chave_e_mensagem_de_bloqueio(self):
        self.client.force_login(self.usuario)
        tela = self.client.get(reverse('bladder:estoque_lista'))
        self.assertContains(tela, 'name="idempotency_key"')
        self.assertContains(tela, 'Registrando entrada...')
        dados = dict(produto=self.produto.pk, tipo='ENTRADA', quantidade='20', lote_etiqueta='LOT001')
        self.client.post(reverse('bladder:estoque_movimentar'), dict(dados, idempotency_key=str(uuid.uuid4())))
        resposta = self.client.post(reverse('bladder:estoque_movimentar'),
                                    dict(dados, idempotency_key=str(uuid.uuid4())), follow=True)
        self.assertContains(resposta, 'Possível lançamento duplicado')
        self.assertEqual(self.produto.movimentacoes_estoque.count(), 1)


class EstoqueConcorrenciaTestCase(TransactionTestCase):
    def test_duas_entradas_simultaneas_apenas_uma_altera_saldo(self):
        usuario = User.objects.create_user('concorrencia_estoque')
        usuario.groups.add(Group.objects.get_or_create(name='Operadores Bladder')[0])
        PerfilOperacionalBladder.objects.create(usuario=usuario, turma='TURMA_A')
        produto = ProdutoBladder.objects.create(codigo='BLA003', descricao='Teste', estoque_atual=50)
        barreira = Barrier(2)

        def enviar():
            close_old_connections()
            try:
                barreira.wait(timeout=5)
                try:
                    return registrar_movimentacao_multipla_estoque(
                        produto, 'ENTRADA', 20, usuario, lote_etiqueta='LOT001',
                        idempotency_key=uuid.uuid4(), disparar_sync=False)[0][0].pk
                except ValueError as exc:
                    return str(exc)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            resultados = list(executor.map(lambda _: enviar(), range(2)))
        produto.refresh_from_db()
        self.assertEqual(produto.estoque_atual, 70)
        self.assertEqual(MovimentacaoEstoqueBladder.objects.count(), 1)
        self.assertEqual(sum(isinstance(r, int) for r in resultados), 1)


class BoasVindasConcorrenciaTestCase(TransactionTestCase):
    def test_logins_simultaneos_exibem_uma_vez(self):
        usuario = User.objects.create_user('concorrencia_bv')
        ConfiguracaoEscalaBladder.objects.create(
            data_referencia=timezone.localdate(), turma_referencia='TURMA_A',
            hora_inicio=datetime.time(6), hora_fim=datetime.time(18), ativo=True)
        barreira = Barrier(2)

        def registrar():
            close_old_connections()
            try:
                barreira.wait(timeout=5)
                return registrar_primeira_boas_vindas(usuario)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            resultados = list(executor.map(lambda _: registrar(), range(2)))
        self.assertEqual(sorted(resultados), [False, True])
        self.assertEqual(BoasVindasTurnoBladder.objects.count(), 1)

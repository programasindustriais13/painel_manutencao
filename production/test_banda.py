from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from types import SimpleNamespace

from django.contrib.auth.models import User, Group
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from .models import (BandaAlertRoute, BandaInvestigation, BandaModel, BandaOccurrence, BandaOccurrenceDelivery,
                     BandaRoll, BandaSettings, WhatsAppAlertRecipient)
from maintenance.models import WhatsAppGroup
from .services_banda import model_label, normalized_code, process_counter, report_stats, scada_datetime


class BandaRulesTests(TestCase):
    def test_catalog_seed_and_numeric_codes(self):
        catalog = dict(BandaModel.objects.values_list("code", "name"))
        for code, expected in [(1, "BRE-019"), (14, "BRE-032"), (15, "TESTE A"),
                               (16, "BRE-033"), (27, "BRE-044"), (29, "BRE-008"), (32, "BRE-011")]:
            self.assertEqual(model_label(code, catalog), expected)
        self.assertNotIn(28, catalog)
        self.assertEqual(model_label(28, catalog), "Modelo não identificado")
        self.assertEqual(normalized_code(1.0), 1)
        self.assertIsNone(normalized_code(1.5))
        self.assertEqual(model_label(None, catalog), "Modelo não identificado")
        roll = BandaRoll.objects.create(reset_source_id=700, completed_at=timezone.now(), final_m=200,
                                        classification="complete", model_code=1, model_name="BRE-019")
        catalog_item = BandaModel.objects.get(code=1)
        catalog_item.name = "Nome revisado"
        catalog_item.save(update_fields=["name"])
        roll.refresh_from_db()
        self.assertEqual(roll.model_name, "BRE-019")
        from .routers import ScadaRouter
        self.assertTrue(ScadaRouter().allow_migrate("default", "production", "bandaroll"))
        self.assertFalse(ScadaRouter().allow_migrate("scada", "production", "bandaroll"))

    def test_explicit_resets_and_exact_meterage(self):
        values = [0, 200, 0, 32, 0, 180, 0, 220, 0, 75, 0]
        rows = [{"id": index + 1, "ts": 1000 * (index + 1), "value": value, "model": 1}
                for index, value in enumerate(values)]
        rolls, current = process_counter(rows, catalog={1: "BRE-019"})
        self.assertEqual([r["final_m"] for r in rolls if r["classification"] == "complete"], [200, 180, 220])
        self.assertEqual(sum(r["final_m"] for r in rolls if r["classification"] == "complete"), 600)
        self.assertEqual([r["final_m"] for r in rolls if r["classification"] == "discarded"], [32, 75])
        self.assertIsNone(current)

    def test_threshold_partial_reduction_and_model_change(self):
        values = [0, 99, 0, 100, 0, 101, 0, 200, 199, 0, 150]
        rows = [{"id": i + 1, "ts": 1000 * (i + 1), "value": value,
                 "model": 1 if i < 5 else 2} for i, value in enumerate(values)]
        rolls, current = process_counter(rows)
        self.assertEqual([r["classification"] for r in rolls], ["discarded", "discarded", "complete", "uncertain"])
        self.assertEqual(current, 150)
        changed, _ = process_counter([{"id": 1, "ts": 1000, "value": 0},
                                      {"id": 2, "ts": 2000, "value": 120, "model": 1},
                                      {"id": 3, "ts": 3000, "value": 150, "model": 2},
                                      {"id": 4, "ts": 4000, "value": 0}])
        self.assertTrue(changed[0]["model_changed"])
        self.assertIsNone(changed[0]["model_code"])
        uncertain, _ = process_counter([{"id": 1, "ts": 1000, "value": 0},
                                         {"id": 2, "ts": 2000, "value": 200},
                                         {"id": 3, "ts": 3000, "value": None},
                                         {"id": 4, "ts": 4000, "value": 0}])
        self.assertEqual(uncertain[0]["classification"], "uncertain")

    def test_ph_duration_uses_time_and_excludes_missing(self):
        base = int(timezone.now().timestamp() * 1000)
        rows = [{"ts": base + seconds * 1000, "effective": True, "values": {"ph": value}}
                for seconds, value in [(0, 7.0), (60, 8.0), (120, None), (180, 7.0)]]
        result = report_stats(rows, [], 6.5, 7.5)
        self.assertEqual(result["ph_duration"]["inside"], 60)
        self.assertEqual(result["ph_duration"]["above"], 60)
        self.assertEqual(result["ph_duration"]["unknown"], 60)
        self.assertEqual(result["ph_conformity"], 50)
        self.assertIsNone(report_stats(rows, [], None, None)["ph_conformity"])

    def test_event_message_is_not_a_confirmed_nonconformity(self):
        from .services_banda import alert_message
        event = BandaOccurrence(kind="nonconformity", source_id=1, occurred_at=timezone.now())
        text = alert_message(event)
        self.assertIn("POSSÍVEL NÃO CONFORMIDADE", text)
        self.assertNotIn("fraude", text.lower())

    def test_incremental_edges_and_checkpoint_do_not_duplicate(self):
        from .services_banda import collect_incremental
        now_ms = int(timezone.now().timestamp() * 1000)
        raw = {
            1: [(1, 0), (2, 1), (3, 1), (4, 0), (5, 1), (9, 0), (10, None), (11, 1)],
            2: [(6, 1), (7, 0), (8, 1)],
        }

        class Query:
            def __init__(self, rows): self.rows = rows
            def filter(self, **kwargs):
                result = self.rows
                if "id__gt" in kwargs: result = [row for row in result if row["id"] > kwargs["id__gt"]]
                if "ts__gte" in kwargs: result = [row for row in result if row["ts"] >= kwargs["ts__gte"]]
                return Query(result)
            def order_by(self, *args): return self
            def values(self, *args): return self
            def __getitem__(self, selection): return self.rows[selection]

        class Manager:
            def using(self, alias): return self
            def filter(self, **kwargs):
                point_id = kwargs["data_point_id"]
                return Query([{"id": identifier, "ts": now_ms + identifier * 1000,
                               "point_value": value, "data_type": 1}
                              for identifier, value in raw[point_id]])

        with patch("production.services_banda.resolve_points", return_value={"stop": 1, "nonconformity": 2}), \
             patch("production.services_banda.ScadaPointValue.objects", Manager()):
            collect_incremental()
            collect_incremental()
        self.assertEqual(BandaOccurrence.objects.filter(kind="stop").count(), 2)
        self.assertEqual(BandaOccurrence.objects.filter(kind="nonconformity").count(), 1)
        self.assertEqual(BandaOccurrence.objects.count(), 3)

    def test_incremental_roll_preserves_effective_time_and_reset_identity(self):
        from .services_banda import collect_incremental
        base = int(timezone.now().timestamp() * 1000)
        source = {
            1: [(2, 0), (4, 50), (6, 101), (8, 0)],
            2: [(1, 2)],
            3: [(5, 7), (7, 7)],
        }

        class Query:
            def __init__(self, rows): self.rows = rows
            def filter(self, **kwargs):
                return Query([row for row in self.rows if row["id"] > kwargs.get("id__gt", 0)
                              and row["ts"] >= kwargs.get("ts__gte", 0)])
            def order_by(self, *args): return self
            def values(self, *args): return self
            def __getitem__(self, selection): return self.rows[selection]

        class Manager:
            def using(self, alias): return self
            def filter(self, **kwargs):
                key = kwargs["data_point_id"]
                return Query([{"id": identifier, "ts": base + identifier * 1000,
                               "point_value": value, "data_type": 3}
                              for identifier, value in source[key]])

        with patch("production.services_banda.resolve_points", return_value={"meter": 1, "speed": 2, "ph": 3}), \
             patch("production.services_banda.ScadaPointValue.objects", Manager()):
            collect_incremental()
            collect_incremental()
        roll = BandaRoll.objects.get()
        self.assertEqual(roll.classification, "complete")
        self.assertEqual(roll.final_m, 101)
        self.assertEqual(roll.reset_source_id, 8)
        self.assertGreater(roll.metrics["effective_seconds"], 0)
        self.assertEqual(BandaRoll.objects.count(), 1)

    def test_dispatch_stays_queued_until_server_ack_and_dry_run_is_read_only(self):
        from .services_banda import dispatch_occurrences
        group = WhatsAppGroup.objects.create(nome="Liderança Banda", jid="123456@g.us", is_active=True)
        route = BandaAlertRoute.objects.get(kind="stop")
        route.groups.add(group)
        event = BandaOccurrence.objects.create(kind="stop", source_id=31, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post") as post:
            preview = dispatch_occurrences(dry_run=True)
            post.assert_not_called()
        self.assertEqual(preview[0]["numero"], group.jid)
        event.refresh_from_db()
        self.assertEqual(event.status, "pending")
        route.enabled = True
        route.save()
        with patch("production.services_banda.requests.post", return_value=SimpleNamespace(status_code=202)) as post:
            dispatch_occurrences()
            post.assert_called_once()
        event.refresh_from_db()
        self.assertEqual(event.status, "queued")
        self.assertEqual(event.deliveries.count(), 1)
        with patch("production.services_banda.requests.get", return_value=SimpleNamespace(status_code=200, json=lambda: {"status": "server_ack"})):
            dispatch_occurrences()
        event.refresh_from_db()
        self.assertEqual(event.status, "sent")

    def test_dispatch_retries_explicit_rejection_but_not_ambiguous_timeout(self):
        import requests
        from .services_banda import dispatch_occurrences
        group = WhatsAppGroup.objects.create(nome="Liderança Banda", jid="123456@g.us", is_active=True)
        route = BandaAlertRoute.objects.get(kind="stop")
        route.groups.add(group)
        route.enabled = True
        route.save()
        event = BandaOccurrence.objects.create(kind="stop", source_id=44, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post", return_value=SimpleNamespace(status_code=429)):
            dispatch_occurrences()
        event.refresh_from_db()
        self.assertEqual(event.status, "retry")
        self.assertEqual(event.send_attempts, 1)
        delivery = event.deliveries.get()
        delivery.last_send_at = timezone.now() - timedelta(minutes=3)
        delivery.save(update_fields=["last_send_at"])
        with patch("production.services_banda.requests.post", side_effect=requests.Timeout):
            dispatch_occurrences()
        event.refresh_from_db()
        self.assertEqual(event.status, "uncertain")
        with patch("production.services_banda.requests.get", return_value=SimpleNamespace(status_code=404)), \
             patch("production.services_banda.requests.post") as post:
            dispatch_occurrences()
            post.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.status, "uncertain")

    def test_individual_destinations_are_independent_and_other_kinds_are_excluded(self):
        from .services_banda import dispatch_occurrences

        stop_recipient = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999")
        quality_recipient = WhatsAppAlertRecipient.objects.create(nome="Qualidade", telefone="5585888888888")
        stop_route = BandaAlertRoute.objects.get(kind="stop")
        stop_route.recipients.add(stop_recipient)
        stop_route.enabled = True
        stop_route.save()
        quality_route = BandaAlertRoute.objects.get(kind="nonconformity")
        quality_route.recipients.add(quality_recipient)
        quality_route.enabled = True
        quality_route.save()
        stop = BandaOccurrence.objects.create(kind="stop", source_id=101, occurred_at=timezone.now(), status="pending")
        quality = BandaOccurrence.objects.create(kind="nonconformity", source_id=102, occurred_at=timezone.now(), status="pending")
        other = BandaOccurrence.objects.create(kind="temperature", source_id=103, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post") as post:
            preview = dispatch_occurrences(dry_run=True)
            post.assert_not_called()
        self.assertEqual({item["numero"] for item in preview}, {"5585999999999", "5585888888888"})
        with patch("production.services_banda.requests.post", return_value=SimpleNamespace(status_code=202)) as post:
            dispatch_occurrences()
            self.assertEqual(post.call_count, 2)
            self.assertEqual({call.kwargs["json"]["numero"] for call in post.call_args_list},
                             {"5585999999999", "5585888888888"})
        stop.refresh_from_db()
        quality.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(stop.deliveries.get().destination, "5585999999999")
        self.assertEqual(quality.deliveries.get().destination, "5585888888888")
        self.assertEqual(other.status, "pending")

    def test_admin_route_rejects_inactive_or_invalid_destinations(self):
        from .admin import BandaAlertRouteAdminForm
        recipient = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999", ativo=False)
        route = BandaAlertRoute.objects.get(kind="stop")
        data = {"kind": "stop", "enabled": "on", "recipients": [recipient.pk], "groups": []}
        self.assertFalse(BandaAlertRouteAdminForm(data, instance=route).is_valid())
        recipient.ativo = True
        recipient.telefone = "123456789012345"
        recipient.save()
        self.assertFalse(BandaAlertRouteAdminForm(data, instance=route).is_valid())
        recipient.telefone = "85999999999"
        recipient.save()
        self.assertTrue(BandaAlertRouteAdminForm(data, instance=route).is_valid())

    def test_multiple_deliveries_have_distinct_ids_and_frozen_destinations(self):
        from .services_banda import dispatch_occurrences

        first = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999")
        duplicate = WhatsAppAlertRecipient.objects.create(nome="Mesmo número", telefone="5585999999999")
        group = WhatsAppGroup.objects.create(nome="Liderança", jid="123456@g.us", is_active=True)
        route = BandaAlertRoute.objects.get(kind="stop")
        route.recipients.add(first, duplicate)
        route.groups.add(group)
        event = BandaOccurrence.objects.create(kind="stop", source_id=210, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post") as post:
            dispatch_occurrences()
            post.assert_not_called()
        self.assertFalse(event.deliveries.exists())
        route.enabled = True
        route.save()
        with patch("production.services_banda.requests.post", return_value=SimpleNamespace(status_code=202)) as post:
            dispatch_occurrences()
            self.assertEqual(post.call_count, 2)
            ids = {call.kwargs["json"]["message_id"] for call in post.call_args_list}
            self.assertEqual(len(ids), 2)
        self.assertEqual(set(event.deliveries.values_list("destination", flat=True)), {"5585999999999", group.jid})
        extra = WhatsAppAlertRecipient.objects.create(nome="Extra", telefone="85888888888")
        route.recipients.add(extra)
        with patch("production.services_banda.requests.get", return_value=SimpleNamespace(status_code=200, json=lambda: {"status": "server_ack"})), \
             patch("production.services_banda.requests.post") as post:
            dispatch_occurrences()
            post.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.status, "sent")
        self.assertEqual(event.deliveries.count(), 2)

    def test_failure_of_one_destination_is_visible_without_losing_other_ack(self):
        from .services_banda import dispatch_occurrences

        first = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999")
        second = WhatsAppAlertRecipient.objects.create(nome="Líder", telefone="85888888888")
        route = BandaAlertRoute.objects.get(kind="stop")
        route.recipients.add(first, second)
        route.enabled = True
        route.save()
        event = BandaOccurrence.objects.create(kind="stop", source_id=211, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post", side_effect=[SimpleNamespace(status_code=202), SimpleNamespace(status_code=400)]):
            dispatch_occurrences()
        with patch("production.services_banda.requests.get", return_value=SimpleNamespace(status_code=200, json=lambda: {"status": "server_ack"})):
            dispatch_occurrences()
        event.refresh_from_db()
        self.assertEqual(event.status, "partial")
        self.assertEqual(set(event.deliveries.values_list("status", flat=True)), {"sent", "failed"})

    def test_legacy_migration_preserves_route_and_accepted_message(self):
        from importlib import import_module
        from django.apps import apps

        group = WhatsAppGroup.objects.create(nome="Grupo antigo", jid="321@g.us", is_active=True)
        config = BandaSettings.objects.first()
        config.stop_group = group
        config.whatsapp_enabled = True
        config.save()
        BandaAlertRoute.objects.all().delete()
        event = BandaOccurrence.objects.create(kind="stop", source_id=212, occurred_at=timezone.now(),
                                               status="queued", group_jid=group.jid, message_id="banda-antiga")
        migration = import_module("production.migrations.0033_bandaoccurrence_delivery_prepared_and_more")
        migration.migrate_legacy_alerts(apps, SimpleNamespace(connection=SimpleNamespace(alias="default")))
        route = BandaAlertRoute.objects.get(kind="stop")
        event.refresh_from_db()
        self.assertTrue(route.enabled)
        self.assertEqual(list(route.groups.values_list("jid", flat=True)), [group.jid])
        self.assertTrue(event.delivery_prepared)
        self.assertEqual(event.deliveries.get().message_id, "banda-antiga")
        with patch("production.services_banda.requests.get", return_value=SimpleNamespace(status_code=200, json=lambda: {"status": "server_ack"})), \
             patch("production.services_banda.requests.post") as post:
            from .services_banda import dispatch_occurrences
            dispatch_occurrences()
            post.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.status, "sent")

    def test_missing_active_destination_can_be_fixed_within_alert_window(self):
        from .services_banda import dispatch_occurrences

        recipient = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999", ativo=False)
        route = BandaAlertRoute.objects.get(kind="stop")
        route.recipients.add(recipient)
        route.enabled = True
        route.save()
        event = BandaOccurrence.objects.create(kind="stop", source_id=213, occurred_at=timezone.now(), status="pending")
        with patch("production.services_banda.requests.post") as post:
            dispatch_occurrences()
            post.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.status, "pending")
        recipient.ativo = True
        recipient.save()
        with patch("production.services_banda.requests.post", return_value=SimpleNamespace(status_code=202)) as post:
            dispatch_occurrences()
            post.assert_called_once()
        event.refresh_from_db()
        self.assertEqual(event.status, "queued")


class BandaViewsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("leader", password="x")
        self.user.groups.add(Group.objects.get_or_create(name="Liderança de Produção")[0])
        self.admin = User.objects.create_superuser("admin-banda", "admin@example.com", "x")

    def test_hub_report_and_export_with_mock_scada(self):
        self.client.force_login(self.user)
        now = timezone.now()
        BandaRoll.objects.create(reset_source_id=123, completed_at=now, final_m=200,
                                 classification="complete", model_code=1, model_name="BRE-019")
        with patch("production.views_banda.read_history", return_value=([], [])):
            hub = self.client.get(reverse("production:machine_reports_hub"))
            self.assertContains(hub, "Banda de Rodagem 2")
            response = self.client.get(reverse("production:banda_report"))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "200,0 m")
            start, end = response.context["start"], response.context["end"]
            window = self.client.get(reverse("production:banda_window_stats"), {
                "token": response.context["analysis_token"],
                "janela_inicio": (start + timedelta(seconds=1)).isoformat(),
                "janela_fim": end.isoformat(),
            })
            self.assertEqual(window.status_code, 200)
            self.assertEqual(window.json()["complete_count"], 1)
            export = self.client.get(reverse("production:banda_export_excel"))
            self.assertEqual(export.status_code, 200)
            self.assertEqual(export["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            workbook = load_workbook(BytesIO(export.content), read_only=True)
            self.assertEqual(len(workbook.sheetnames), 8)
            self.assertEqual(workbook["Rolos Produzidos"]["G3"].value, 200)
            self.assertEqual(next(row[1] for row in workbook["Resumo Executivo"].values if row[0] == "Metragem de rolos completos (m)"), 200)

    def test_permissions_and_investigation_audit(self):
        outsider = User.objects.create_user("outsider", password="x")
        event = BandaOccurrence.objects.create(kind="stop", source_id=222, occurred_at=timezone.now())
        self.client.force_login(outsider)
        response = self.client.post(reverse("production:banda_investigate", args=[event.pk]),
                                    {"result": "confirmed", "note": "Teste"})
        self.assertEqual(BandaInvestigation.objects.count(), 0)
        self.assertNotEqual(response.status_code, 200)
        self.client.force_login(self.user)
        response = self.client.post(reverse("production:banda_investigate", args=[event.pk]),
                                    {"result": "inconclusive", "note": "Verificado em campo"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(BandaInvestigation.objects.get().author, self.user)
        self.assertEqual(BandaOccurrence.objects.get(pk=event.pk).kind, "stop")
        self.client.force_login(self.user)
        self.assertNotEqual(self.client.get(reverse("production:banda_config")).status_code, 200)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("production:banda_config")).status_code, 200)

    def test_admin_selects_multiple_destinations_and_scada_page_does_not_edit_them(self):
        self.client.force_login(self.admin)
        first = WhatsAppAlertRecipient.objects.create(nome="Operador", telefone="85999999999")
        second = WhatsAppAlertRecipient.objects.create(nome="Líder", telefone="85888888888")
        group = WhatsAppGroup.objects.create(nome="Liderança", jid="111@g.us", is_active=True)
        route = BandaAlertRoute.objects.get(kind="stop")
        response = self.client.post(reverse("admin:production_bandaalertroute_change", args=[route.pk]), {
            "kind": "stop", "enabled": "on", "recipients": [first.pk, second.pk], "groups": [group.pk],
            "_save": "Salvar",
        })
        self.assertEqual(response.status_code, 302)
        route.refresh_from_db()
        self.assertTrue(route.enabled)
        self.assertEqual(set(route.destinations()), {"5585999999999", "5585888888888", group.jid})
        response = self.client.post(reverse("production:banda_config"), {
            "action": "settings", "minimum_roll_m": "100", "minimum_speed_m_min": "0.1",
            "ph_reference": "7", "stop_destination_type": "group", "stop_group": "",
            "whatsapp_enabled": "",
        })
        self.assertEqual(response.status_code, 302)
        route.refresh_from_db()
        self.assertTrue(route.enabled)
        self.assertEqual(route.recipients.count(), 2)
        page = self.client.get(reverse("production:banda_config"))
        self.assertContains(page, "Configurar alertas no Admin")
        self.assertNotContains(page, 'name="stop_group"')
        self.assertNotContains(page, 'name="whatsapp_enabled"')

    def test_chart_decimation_keeps_extreme_without_changing_statistics(self):
        self.client.force_login(self.user)
        base = timezone.now() - timedelta(minutes=50)
        rows = []
        for index in range(3000):
            value = 99.0 if index == 1234 else 7.0
            at = base + timedelta(seconds=index)
            rows.append({"ts": int(at.timestamp() * 1000), "at": at, "shift": "—",
                         "values": {"ph": value, "meter": 1, "speed": 2, "model": 1},
                         "fresh_key": "ph", "effective": True, "model_code": 1,
                         "model_name": "BRE-019", "delta_rubber": None, "delta_tanks": None,
                         "remaining": {"ph": 120, "meter": 120, "speed": 120}})
        with patch("production.views_banda.read_history", return_value=(rows, [])):
            response = self.client.get(reverse("production:banda_report"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(99.0, [point["ph"] for point in response.context["chart_data"]])
        self.assertAlmostEqual(response.context["stats"]["stats"]["ph"]["mean"], (2999 * 7 + 99) / 3000)

    @patch("production.views_banda.dispatch_occurrences", return_value=[])
    def test_dry_run_does_not_dispatch(self, dispatcher):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("production:banda_dry_run"))
        self.assertEqual(response.status_code, 200)
        dispatcher.assert_called_once_with(dry_run=True)

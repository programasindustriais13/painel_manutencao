"""Regras de atribuição de modelo sem acesso a banco ou SCADA."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from django.utils import timezone

from .press_overview import build_overview, resolve_period
from .routers import ScadaRouter
from .services import ProductionStateService


class ModelIncrementTrackerTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()
        self.start = self.now - timedelta(hours=1)
        self.cavity = SimpleNamespace(id=7)
        self.cursor = SimpleNamespace(
            last_counter=10, last_scada_ts=1000,
            last_model_key="unknown", last_observed_at=self.start,
            save=lambda **kwargs: None,
        )
        self.shift = SimpleNamespace(id=3)
        self.shift_info = {"shift_obj": self.shift, "shift_start_dt": self.start}

    def _capture(self, counter, timestamp, model):
        with (
            patch.object(ProductionStateService, "_model_for_counter_reading", return_value=model),
            patch("production.services.ProductionCavityCounterCursor.objects.select_for_update") as locked,
            patch("production.services.ProductionModelIncrement.objects.create") as create,
            patch("production.services.get_active_shift", return_value=self.shift_info),
        ):
            locked.return_value.get_or_create.return_value = (self.cursor, False)
            ProductionStateService._capture_model_increment(
                self.cavity, counter, timestamp, "0", self.now
            )
            return create.call_args.kwargs if create.called else None

    def test_production_before_installation_stays_unknown(self):
        unknown = ("unknown", "Modelo não informado", "UNKNOWN", None)
        known_matrix = SimpleNamespace(pk=4)
        known = ("catalog:4", "PNEU WINGS", "LOCAL", known_matrix)

        before = self._capture(13, 1001, unknown)
        self.assertEqual((before["quantity"], before["model_key"]), (3, "unknown"))

        self.assertIsNone(self._capture(13, 1001, known))
        after = self._capture(17, 1002, known)
        self.assertEqual((after["quantity"], after["model_key"]), (4, "catalog:4"))
        self.assertEqual(self.cursor.last_model_key, "catalog:4")

    def test_change_with_counter_advance_is_unidentified(self):
        self.cursor.last_model_key = "catalog:1"
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        transition = self._capture(15, 1001, known)
        self.assertEqual((transition["quantity"], transition["source"]), (5, "TRANSITION"))
        self.assertEqual(transition["model_key"], "unknown")

        next_increment = self._capture(18, 1002, known)
        self.assertEqual((next_increment["quantity"], next_increment["model_key"]), (3, "catalog:2"))

    def test_counter_reset_uses_new_counter_only(self):
        self.cursor.last_model_key = "catalog:1"
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        increment = self._capture(2, 1001, known)
        self.assertEqual(increment["quantity"], 2)
        self.assertEqual(increment["model_key"], "catalog:2")
        self.assertEqual((increment["counter_before"], increment["counter_after"]), (10, 2))

    def test_advance_across_shift_boundary_has_no_assumed_model(self):
        self.cursor.last_model_key = "catalog:2"
        self.cursor.last_observed_at = self.start - timedelta(seconds=1)
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        increment = self._capture(12, 1001, known)
        self.assertEqual((increment["quantity"], increment["source"]), (2, "TRANSITION"))
        self.assertEqual(increment["model_key"], "unknown")


class ModelOverviewTests(SimpleTestCase):
    def _overview(self, initialized_before_period, period_key="turno_atual"):
        start = timezone.now() - timedelta(hours=1)
        period = {"key": period_key, "start": start, "end": timezone.now()}
        cavity = {"id": 7, "matriz_nome": "PNEU NOVO", "producao_turno": 10}
        state = {"machines": [
            {"nome": "PRENSA 01", "state": "PARADA", "cavidades": [cavity]},
            {"nome": "PRENSA 02", "state": "PRODUZINDO", "cavidades": [
                {"id": 8, "matriz_nome": "PNEU SEM PRODUÇÃO", "producao_turno": 0}
            ]},
        ]}
        rows = [SimpleNamespace(cavity_config_id=7, quantity_accumulated=10)]
        increments = [
            {"cavity_config_id": 7, "quantity": 4, "model_key": "catalog:1", "model_name": "PNEU ANTIGO"},
            {"cavity_config_id": 7, "quantity": 3, "model_key": "catalog:2", "model_name": "PNEU NOVO"},
        ]
        initialized_at = start - timedelta(seconds=1) if initialized_before_period else start + timedelta(seconds=1)
        cursors = [
            SimpleNamespace(cavity_config_id=cavity_id, initialized_at=initialized_at)
            for cavity_id in (7, 8)
        ]
        row_query = MagicMock()
        row_query.filter.return_value = row_query
        row_query.select_related.return_value = row_query
        row_query.__iter__.return_value = iter(rows)
        increment_query = MagicMock()
        increment_query.filter.return_value = increment_query
        increment_query.order_by.return_value = increment_query
        increment_query.values.return_value.annotate.return_value = increments
        self.increment_query = increment_query
        with (
            patch("production.press_overview.ProductionShiftAccumulated.objects.filter", return_value=row_query),
            patch("production.press_overview.ProductionCavityCounterCursor.objects.filter", return_value=cursors),
            patch("production.press_overview.ProductionModelIncrement.objects.filter", return_value=increment_query),
            patch("production.press_overview.get_active_shift", return_value={"shift_obj": SimpleNamespace(id=3)}),
        ):
            return build_overview(state, period)

    def test_complete_turn_uses_only_tracked_models(self):
        result = self._overview(True)
        self.assertEqual(result["total_production"], 7)
        self.assertEqual({item["name"]: item["quantity"] for item in result["models"]}, {
            "PNEU ANTIGO": 4, "PNEU NOVO": 3,
        })

    def test_initial_partial_turn_keeps_residual_unidentified(self):
        result = self._overview(False)
        self.assertEqual(result["total_production"], 10)
        self.assertEqual({item["name"]: item["quantity"] for item in result["models"]}, {
            "PNEU ANTIGO": 4, "PNEU NOVO": 3, "Modelo não informado": 3,
        })
        self.assertEqual(
            result["machines"][0]["cavidades"][0]["overview_model_name"],
            "PNEU NOVO",
        )

    def test_press_count_uses_period_quantities_not_current_state(self):
        result = self._overview(True, period_key="custom")
        self.assertEqual(result["presses_with_production"], 1)
        self.assertEqual(result["machines"][0]["state"], "PARADA")
        self.assertEqual(result["machines"][1]["state"], "PRODUZINDO")
        time_filter = self.increment_query.filter.call_args.kwargs
        self.assertIn("observed_at__gte", time_filter)
        self.assertIn("observed_at__lt", time_filter)

    def test_custom_interval_older_than_tracking_is_unavailable(self):
        result = self._overview(False, period_key="custom")
        self.assertTrue(result["period_unavailable"])
        self.assertIsNone(result["total_production"])
        self.assertIsNone(result["presses_with_production"])
        self.assertEqual(result["models"], [])

    def test_previous_turn_older_than_tracking_is_also_unavailable(self):
        result = self._overview(False, period_key="turno_anterior")
        self.assertTrue(result["period_unavailable"])
        self.assertIsNone(result["total_production"])

    def test_previous_turn_with_complete_tracking_uses_increments(self):
        result = self._overview(True, period_key="turno_anterior")
        self.assertEqual(result["total_production"], 7)
        self.assertEqual(result["presses_with_production"], 1)

    def test_custom_filter_keeps_hour_precision(self):
        now = timezone.localtime()
        start = (now - timedelta(days=2)).strftime("%Y-%m-%dT18:00")
        end = (now - timedelta(days=1)).strftime("%Y-%m-%dT06:00")
        period = resolve_period({"inicio": start, "fim": end})
        self.assertEqual(period["key"], "custom")
        self.assertFalse(period["day_granularity"])


class ModelMigrationRoutingTests(SimpleTestCase):
    def test_new_tables_are_allowed_only_in_local_database(self):
        router = ScadaRouter()
        for model_name in ("productioncavitycountercursor", "productionmodelincrement"):
            self.assertTrue(router.allow_migrate("default", "production", model_name))
            self.assertFalse(router.allow_migrate("scada", "production", model_name))

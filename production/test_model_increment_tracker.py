"""Regras de atribuição de modelo sem acesso a banco ou SCADA."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.db import DatabaseError
from django.test import SimpleTestCase
from django.utils import timezone

from .press_overview import _legacy_transition_attributions, build_overview, resolve_period
from .scada_production_history import (
    ProductionHistoryUnavailable, add_counter_reading, production_by_cavity,
)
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

    def test_change_with_counter_advance_uses_confirmed_matrix(self):
        self.cursor.last_model_key = "catalog:1"
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        increment = self._capture(15, 1001, known)
        self.assertEqual((increment["quantity"], increment["source"]), (5, "ASSUMED"))
        self.assertEqual(increment["model_key"], "catalog:2")

        next_increment = self._capture(18, 1002, known)
        self.assertEqual((next_increment["quantity"], next_increment["model_key"]), (3, "catalog:2"))

    def test_counter_reset_uses_new_counter_only(self):
        self.cursor.last_model_key = "catalog:1"
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        increment = self._capture(2, 1001, known)
        self.assertEqual(increment["quantity"], 2)
        self.assertEqual(increment["model_key"], "catalog:2")
        self.assertEqual((increment["counter_before"], increment["counter_after"]), (10, 2))

    def test_advance_across_shift_boundary_keeps_confirmed_model(self):
        self.cursor.last_model_key = "catalog:2"
        self.cursor.last_observed_at = self.start - timedelta(seconds=1)
        known = ("catalog:2", "PNEU HOPPER", "LOCAL", SimpleNamespace(pk=2))

        increment = self._capture(12, 1001, known)
        self.assertEqual((increment["quantity"], increment["source"]), (2, "ASSUMED"))
        self.assertEqual(increment["model_key"], "catalog:2")


class ModelOverviewTests(SimpleTestCase):
    def _overview(self, scada_quantity=10, period_key="turno_atual"):
        start = timezone.now() - timedelta(hours=1)
        period = {"key": period_key, "start": start, "end": timezone.now()}
        cavity = {"id": 7, "matriz_nome": "PNEU NOVO", "producao_turno": 10}
        state = {"machines": [
            {"nome": "PRENSA 01", "state": "PARADA", "cavidades": [cavity]},
            {"nome": "PRENSA 02", "state": "PRODUZINDO", "cavidades": [
                {"id": 8, "matriz_nome": "PNEU SEM PRODUÇÃO", "producao_turno": 0}
            ]},
        ]}
        increments = [
            {"cavity_config_id": 7, "quantity": 4, "model_key": "catalog:1", "model_name": "PNEU ANTIGO", "source": "LOCAL"},
            {"cavity_config_id": 7, "quantity": 3, "model_key": "catalog:2", "model_name": "PNEU NOVO", "source": "LOCAL"},
        ]
        increment_query = MagicMock()
        increment_query.filter.return_value = increment_query
        increment_query.order_by.return_value = increment_query
        increment_query.values.return_value.annotate.return_value = increments
        self.increment_query = increment_query
        with (
            patch("production.press_overview.production_by_cavity", return_value={7: scada_quantity, 8: 0}) as production,
            patch("production.press_overview.ProductionModelIncrement.objects.filter", return_value=increment_query) as tracked_filter,
        ):
            result = build_overview(state, period)
        self.production_call = production.call_args
        self.tracked_filter = tracked_filter.call_args
        return result

    def test_complete_turn_uses_only_tracked_models(self):
        result = self._overview(7)
        self.assertEqual(result["total_production"], 7)
        self.assertEqual({item["name"]: item["quantity"] for item in result["models"]}, {
            "PNEU ANTIGO": 4, "PNEU NOVO": 3,
        })

    def test_initial_partial_turn_keeps_residual_unidentified(self):
        result = self._overview(10)
        self.assertEqual(result["total_production"], 10)
        self.assertEqual({item["name"]: item["quantity"] for item in result["models"]}, {
            "PNEU ANTIGO": 4, "PNEU NOVO": 3, "Modelo não informado": 3,
        })
        self.assertEqual(
            result["machines"][0]["cavidades"][0]["overview_model_name"],
            "PNEU NOVO",
        )

    def test_legacy_transition_changes_model_only_and_keeps_unknown_without_matrix(self):
        now = timezone.now()
        period = {"key": "turno_atual", "start": now - timedelta(hours=1), "end": now}
        state = {"machines": [{"nome": "PRENSA 01", "cavidades": [
            {"id": 7, "matriz_nome": "PNEU NOVO"}
        ]}]}
        increments = [
            {"cavity_config_id": 7, "quantity": 3, "model_key": "catalog:2", "model_name": "PNEU NOVO", "source": "LOCAL"},
            {"cavity_config_id": 7, "quantity": 2, "model_key": "unknown", "model_name": "Modelo não informado", "source": "TRANSITION"},
            {"cavity_config_id": 7, "quantity": 1, "model_key": "unknown", "model_name": "Modelo não informado", "source": "UNKNOWN"},
        ]
        query = MagicMock()
        query.order_by.return_value.values.return_value.annotate.return_value = increments
        correction = {7: [{"cavity_config_id": 7, "quantity": 2,
                           "model_key": "catalog:2", "model_name": "PNEU NOVO"}]}
        with (
            patch("production.press_overview.production_by_cavity", return_value={7: 6}),
            patch("production.press_overview.ProductionModelIncrement.objects.filter", return_value=query),
            patch("production.press_overview._legacy_transition_attributions", return_value=correction),
        ):
            result = build_overview(state, period)
        self.assertEqual(result["total_production"], 6)
        self.assertEqual({item["name"]: item["quantity"] for item in result["models"]}, {
            "PNEU NOVO": 5, "Modelo não informado": 1,
        })

    def test_historical_transition_uses_latest_confirmed_event_at_reading(self):
        now = timezone.now()
        old = SimpleNamespace(pk=1, nome_exibicao="PNEU ANTIGO")
        new = SimpleNamespace(pk=2, nome_exibicao="PNEU NOVO")
        for matrix in (old, new):
            matrix.nome_scada = matrix.produto = matrix.descricao = matrix.codigo = ""
        tracked = MagicMock()
        tracked.filter.return_value.values.return_value = [
            {"cavity_config_id": 7, "observed_at": now - timedelta(seconds=1), "quantity": 1},
            {"cavity_config_id": 7, "observed_at": now + timedelta(seconds=1), "quantity": 1},
        ]
        events = MagicMock()
        events.select_related.return_value.order_by.return_value = [
            SimpleNamespace(cavity_config_id=7, changed_at=now - timedelta(hours=1), id=1, matrix_catalog=old),
            SimpleNamespace(cavity_config_id=7, changed_at=now, id=2, matrix_catalog=new),
        ]
        installations = MagicMock()
        installations.select_related.return_value = [
            SimpleNamespace(cavity_config_id=7, updated_at=now, matrix_catalog=new)
        ]
        with (
            patch("production.press_overview.ProductionCavityMatrixInstallationEvent.objects.filter", return_value=events),
            patch("production.press_overview.ProductionCavityMatrixInstallation.objects.filter", return_value=installations),
        ):
            result = _legacy_transition_attributions(tracked)
        self.assertEqual({item["model_key"]: item["quantity"] for item in result[7]}, {
            "catalog:1": 1, "catalog:2": 1,
        })

    def test_historical_transition_without_confirmed_matrix_stays_unknown(self):
        now = timezone.now()
        matrix = SimpleNamespace(
            pk=2, nome_exibicao="PNEU NOVO", nome_scada="", produto="",
            descricao="", codigo="",
        )
        tracked = MagicMock()
        tracked.filter.return_value.values.return_value = [
            {"cavity_config_id": 7, "observed_at": now, "quantity": 1},
        ]
        events = MagicMock()
        events.select_related.return_value.order_by.return_value = []
        installations = MagicMock()
        installations.select_related.return_value = [
            SimpleNamespace(cavity_config_id=7, updated_at=now + timedelta(seconds=1), matrix_catalog=matrix)
        ]
        with (
            patch("production.press_overview.ProductionCavityMatrixInstallationEvent.objects.filter", return_value=events),
            patch("production.press_overview.ProductionCavityMatrixInstallation.objects.filter", return_value=installations),
        ):
            result = _legacy_transition_attributions(tracked)
        self.assertEqual(result, {})

    def test_model_tracking_above_scada_total_is_not_double_counted(self):
        result = self._overview(5)
        self.assertEqual(result["total_production"], 5)
        self.assertTrue(result["model_discrepancy"])
        self.assertEqual(result["models"], [{"name": "Modelo não informado", "quantity": 5}])

    def test_press_count_uses_period_quantities_not_current_state(self):
        result = self._overview(7, period_key="custom")
        self.assertEqual(result["presses_with_production"], 1)
        self.assertEqual(result["machines"][0]["state"], "PARADA")
        self.assertEqual(result["machines"][1]["state"], "PRODUZINDO")
        time_filter = self.tracked_filter.kwargs
        self.assertIn("observed_at__gte", time_filter)
        self.assertIn("observed_at__lt", time_filter)

    def test_previous_turn_and_custom_use_same_scada_rule(self):
        self.assertEqual(self._overview(7, period_key="custom")["total_production"], 7)
        result = self._overview(7, period_key="turno_anterior")
        self.assertEqual(result["total_production"], 7)
        self.assertEqual(result["presses_with_production"], 1)

    def test_all_quick_filters_use_scada_totals(self):
        for key in ("turno_atual", "turno_anterior", "hoje", "ontem", "7d"):
            with self.subTest(key=key):
                result = self._overview(10, period_key=key)
                self.assertEqual(result["total_production"], 10)
                self.assertEqual(result["presses_with_production"], 1)

    def test_scada_failure_does_not_fall_back_to_old_accumulators(self):
        state = {"machines": [{"nome": "PRENSA 01", "cavidades": [{"id": 7}]}]}
        period = {"key": "custom", "start": timezone.now() - timedelta(hours=1), "end": timezone.now()}
        with patch("production.press_overview.production_by_cavity", side_effect=ProductionHistoryUnavailable("SCADA indisponível")):
            result = build_overview(state, period)
        self.assertTrue(result["period_unavailable"])
        self.assertIsNone(result["total_production"])
        self.assertEqual(result["history_error"], "SCADA indisponível")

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


class ScadaProductionHistoryTests(SimpleTestCase):
    def test_multiple_counter_resets_keep_all_positive_increments(self):
        previous = 100
        total = 0
        for current in (103, 103, 0, 0, 5, 2, 4):
            total += add_counter_reading(previous, current)
            previous = current
        self.assertEqual(total, 12)

    def _read_history(self, readings, baseline=100):
        config_query = MagicMock()
        config_query.values_list.return_value = [(7, "DP_7")]
        point_manager = MagicMock()
        point_manager.filter.return_value.values_list.return_value = [("DP_7", 77)]
        aggregate_query = MagicMock()
        aggregate_query.values.return_value.annotate.return_value = (
            [{"data_point_id": 77, "last_ts": 900}] if baseline is not None else []
        )
        baseline_query = MagicMock()
        baseline_query.order_by.return_value.values_list.return_value = (
            [(77, 3, float(baseline))] if baseline is not None else []
        )
        range_query = MagicMock()
        range_query.order_by.return_value.values_list.return_value.__getitem__.return_value.iterator.return_value = iter(
            [(77, 3, float(value) if value is not None else None) for value in readings]
        )
        value_manager = MagicMock()
        value_manager.filter.side_effect = [aggregate_query, baseline_query, range_query]
        start = timezone.make_aware(timezone.datetime(2026, 12, 8, 18))
        end = start + timedelta(hours=12)
        with (
            patch("production.scada_production_history.ProductionCavityConfig.objects.filter", return_value=config_query),
            patch("production.scada_production_history.ScadaDataPoint.objects.using", return_value=point_manager),
            patch("production.scada_production_history.ScadaPointValue.objects.using", return_value=value_manager),
            patch("production.scada_production_history.cache.get", return_value=None),
            patch("production.scada_production_history.cache.set"),
        ):
            result = production_by_cavity([7], start, end)
        return result, value_manager.filter.call_args_list, start, end

    def test_history_uses_baseline_and_half_open_interval(self):
        result, filters, start, end = self._read_history((103, 0, 5, 2, 4))
        self.assertEqual(result, {7: 12})
        self.assertEqual(filters[0].kwargs["ts__lt"], int(start.timestamp() * 1000))
        self.assertEqual(filters[2].kwargs["ts__gte"], int(start.timestamp() * 1000))
        self.assertEqual(filters[2].kwargs["ts__lt"], int(end.timestamp() * 1000))

    def test_missing_baseline_is_not_reported_as_zero(self):
        with self.assertRaises(ProductionHistoryUnavailable):
            self._read_history((5, 6), baseline=None)

    def test_invalid_reading_is_not_silently_skipped(self):
        with self.assertRaises(ProductionHistoryUnavailable):
            self._read_history((103, None))

    def test_fractional_counter_is_not_used_as_tire_quantity(self):
        with self.assertRaises(ProductionHistoryUnavailable):
            self._read_history((101.5,))

    def test_history_row_limit_prevents_unbounded_request(self):
        with patch("production.scada_production_history.MAX_HISTORY_ROWS", 2):
            with self.assertRaises(ProductionHistoryUnavailable):
                self._read_history((101, 102, 103))

    def test_scada_connection_error_is_reported_as_unavailable(self):
        config_query = MagicMock()
        config_query.values_list.return_value = [(7, "DP_7")]
        point_manager = MagicMock()
        point_manager.filter.side_effect = DatabaseError("sem conexão")
        start = timezone.make_aware(timezone.datetime(2026, 12, 8, 18))
        with (
            patch("production.scada_production_history.ProductionCavityConfig.objects.filter", return_value=config_query),
            patch("production.scada_production_history.ScadaDataPoint.objects.using", return_value=point_manager),
            patch("production.scada_production_history.cache.get", return_value=None),
        ):
            with self.assertRaisesRegex(ProductionHistoryUnavailable, "consultar o histórico"):
                production_by_cavity([7], start, start + timedelta(hours=12))

    def test_counters_from_two_cavities_are_kept_separate(self):
        config_query = MagicMock()
        config_query.values_list.return_value = [(7, "DP_7"), (8, "DP_8")]
        point_manager = MagicMock()
        point_manager.filter.return_value.values_list.return_value = [("DP_7", 77), ("DP_8", 88)]
        aggregate_query = MagicMock()
        aggregate_query.values.return_value.annotate.return_value = [
            {"data_point_id": 77, "last_ts": 900}, {"data_point_id": 88, "last_ts": 900},
        ]
        baseline_query = MagicMock()
        baseline_query.order_by.return_value.values_list.return_value = [(77, 3, 100.0), (88, 3, 10.0)]
        range_query = MagicMock()
        range_query.order_by.return_value.values_list.return_value.__getitem__.return_value.iterator.return_value = iter([
            (77, 3, 103.0), (77, 3, 0.0), (77, 3, 5.0),
            (88, 3, 12.0), (88, 3, 3.0),
        ])
        value_manager = MagicMock()
        value_manager.filter.side_effect = [aggregate_query, baseline_query, range_query]
        start = timezone.make_aware(timezone.datetime(2026, 12, 8, 18))
        with (
            patch("production.scada_production_history.ProductionCavityConfig.objects.filter", return_value=config_query),
            patch("production.scada_production_history.ScadaDataPoint.objects.using", return_value=point_manager),
            patch("production.scada_production_history.ScadaPointValue.objects.using", return_value=value_manager),
            patch("production.scada_production_history.cache.get", return_value=None),
            patch("production.scada_production_history.cache.set"),
        ):
            self.assertEqual(production_by_cavity([7, 8], start, start + timedelta(hours=12)), {7: 8, 8: 5})

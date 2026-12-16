from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from .models import PressCycleStage
from .press_cycle import INITIAL_STAGES, build_press_capacity


def numeric_reading(seconds):
    return {"data_type": 3, "ts": 1000, "raw_point_value": seconds, "value": seconds or 0}


class PressCycleTests(TestCase):
    def test_parallel_stages_count_once_and_intervals_differ_by_cavity_count(self):
        readings = {}
        for number in (1, 9):
            for name, seconds, group in (("VULC", 580, ""), ("DESCOMP", 100, "PAR"), ("AR", 120, "PAR")):
                xid = f"DP_{number}_{name}"
                PressCycleStage.objects.create(press_number=number, name=name, xid=xid, parallel_group=group)
                readings[xid] = numeric_reading(seconds)
        PressCycleStage.objects.create(press_number=1, name="Inativa", xid="DP_INATIVA", active=False)
        start = timezone.now()
        shift = {"shift_start_dt": start, "shift_end_dt": start + timedelta(hours=12)}

        with patch("production.press_cycle.scada_reader.get_last_values_batch", return_value=readings) as reader:
            rows = build_press_capacity(shift)

        reader.assert_called_once()
        self.assertCountEqual(reader.call_args.args[0], readings)
        first, ninth = rows[0], rows[8]
        self.assertEqual(first["cycle"], "11 min 40 s")
        self.assertEqual(ninth["cycle"], first["cycle"])
        self.assertEqual((first["interval"], first["per_hour"], first["per_shift"]), ("1 min 30 s", 8, 108))
        self.assertEqual((ninth["interval"], ninth["per_hour"], ninth["per_shift"]), ("3 min 0 s", 16, 196))
        self.assertEqual(rows[2]["status"], "Configuração pendente")

    def test_missing_numeric_value_does_not_count_as_zero(self):
        PressCycleStage.objects.create(press_number=1, name="VULC", xid="DP_VULC")
        PressCycleStage.objects.create(press_number=1, name="AR", xid="DP_AR")
        start = timezone.now()
        shift = {"shift_start_dt": start, "shift_end_dt": start + timedelta(hours=12)}
        for reading in (numeric_reading(None), numeric_reading(-1), {}):
            with self.subTest(reading=reading):
                with patch("production.press_cycle.scada_reader.get_last_values_batch", return_value={
                    "DP_VULC": numeric_reading(300), "DP_AR": reading,
                }):
                    row = build_press_capacity(shift)[0]
                self.assertEqual(row["status"], "Leituras pendentes")
                self.assertIsNone(row["cycle"])
                self.assertIsNone(row["per_shift"])

    def test_capacity_and_configuration_pages(self):
        user = get_user_model().objects.create_user(username="production", is_staff=True)
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("production:press_capacity")), "Configuração pendente")
        self.assertRedirects(self.client.get(reverse("production:press_cycle_config")), reverse("production:dashboard"),
                             fetch_redirect_response=False)
        user.is_superuser = True
        user.save(update_fields=["is_superuser"])
        config_url = reverse("production:press_cycle_config_press", args=[3])
        self.assertContains(self.client.get(config_url), "Adicionar etapa")
        data = {"name": "setconf", "xid": "dp_123456", "position": 10, "active": "on"}
        self.assertRedirects(self.client.post(config_url, data), config_url, fetch_redirect_response=False)
        stage = PressCycleStage.objects.get(press_number=3)
        self.assertEqual((stage.name, stage.xid), ("SETCONF", "DP_123456"))
        del data["active"]
        edit_url = reverse("production:press_cycle_edit_stage", args=[3, stage.pk])
        self.assertRedirects(self.client.post(edit_url, data), config_url, fetch_redirect_response=False)
        stage.refresh_from_db()
        self.assertFalse(stage.active)

    def test_simulator_compares_the_same_readings_and_switches_parallel_stage(self):
        user = get_user_model().objects.create_user(username="simulator", is_staff=True)
        self.client.force_login(user)
        readings = {}
        stages = (("VULC", 675, ""), ("DESCOMP", 30, "PAR"), ("AR", 45, "PAR"))
        for position, (name, seconds, group) in enumerate(stages, 1):
            xid = f"DP_{name}"
            PressCycleStage.objects.create(press_number=1, name=name, xid=xid, position=position, parallel_group=group)
            readings[xid] = numeric_reading(seconds)
        start = timezone.now()
        shift = {"nome": "Turno A", "shift_start_dt": start, "shift_end_dt": start + timedelta(hours=12)}

        with (
            patch("production.views_press_cycle.get_active_shift", return_value=shift),
            patch("production.press_cycle.scada_reader.get_last_values_batch", return_value=readings) as reader,
        ):
            page = self.client.get(reverse("production:press_capacity"))
            self.assertContains(page, "Simulador e capacidade individual")
            self.assertContains(page, 'name="stage_2"')
            self.assertEqual(len(page.context["simulators"]), 1)
            snapshot = page.context["simulators"][0]["simulation_token"]
            url = reverse("production:simulate_press_capacity")

            same_group_max = self.client.post(url, {"snapshot": snapshot, "stage_1": "20"})
            self.assertEqual(same_group_max.json()["cycle_delta"], "0 s")
            self.assertEqual(same_group_max.json()["parallel_stages"], [2])

            new_group_max = self.client.post(url, {"snapshot": snapshot, "stage_2": "20,5"})
            self.assertEqual(new_group_max.json(), {
                "cycle": "11 min 45 s", "cycle_delta": "−15 s",
                "per_hour": 8, "per_hour_delta": 0, "per_shift": 108, "per_shift_delta": 2,
                "parallel_stages": [1],
            })

            invalid = self.client.post(url, {"snapshot": snapshot, "stage_1": "-1"})
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(invalid.json()["field"], "stage_1")
            self.assertEqual(self.client.post(url, {"snapshot": snapshot + "x"}).status_code, 400)
            reader.assert_called_once()

        self.assertEqual(list(PressCycleStage.objects.values_list("name", "active")), [
            ("VULC", True), ("DESCOMP", True), ("AR", True),
        ])

    def test_shift_simulator_totals_only_presses_with_complete_readings(self):
        user = get_user_model().objects.create_user(username="shift-simulator", is_staff=True)
        self.client.force_login(user)
        readings = {}
        for number, vulcanization in ((1, "SETVULC"), (9, "SET_VULC")):
            stages = ((vulcanization, 675, ""), ("DESCOMP", 30, "PAR"), ("AR", 45, "PAR"))
            for position, (name, seconds, group) in enumerate(stages):
                xid = f"DP_{number}_{name}"
                PressCycleStage.objects.create(press_number=number, name=name, xid=xid, position=position, parallel_group=group)
                readings[xid] = numeric_reading(seconds)
        PressCycleStage.objects.create(press_number=3, name="SETVULC", xid="DP_3")
        start = timezone.now()
        shift = {"nome": "Turno A", "shift_start_dt": start, "shift_end_dt": start + timedelta(hours=12)}

        with (
            patch("production.views_press_cycle.get_active_shift", return_value=shift),
            patch("production.press_cycle.scada_reader.get_last_values_batch", return_value=readings) as reader,
        ):
            page = self.client.get(reverse("production:press_capacity"))
            self.assertEqual(page.context["shift_total"], 298)
            self.assertContains(page, "2 de 12 prensas incluídas no total")
            self.assertContains(page, 'name="press_1_stage_0"', count=1)
            self.assertContains(page, 'name="press_9_stage_0"', count=1)
            self.assertNotContains(page, 'name="press_3_stage_0"')
            self.assertNotContains(page, "data-simulate-press")
            snapshot = page.context["shift_simulation_token"]
            url = reverse("production:simulate_shift_capacity")

            response = self.client.post(url, {
                "snapshot": snapshot, "press_1_stage_0": "600", "press_9_stage_2": "20",
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "shift_total": 312, "shift_delta": 14,
                "press_1_cycle": "10 min 45 s", "press_1_per_shift": 116, "press_1_delta": 10,
                "press_9_cycle": "11 min 45 s", "press_9_per_shift": 196, "press_9_delta": 4,
                "parallel_stages": ["1_2", "9_1"],
            })
            invalid = self.client.post(url, {"snapshot": snapshot, "press_9_stage_2": "-4"})
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(invalid.json()["field"], "press_9_stage_2")
            self.assertEqual(self.client.post(url, {"snapshot": snapshot + "x"}).status_code, 400)
            reader.assert_called_once()

    def write_import_workbook(self, path, names):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Datapoints"
        sheet.append(["FONTE", "XID DA FONTE", "VARIAVEL", "XID DO DATAPOINT"])
        for number, name in enumerate(names, 1):
            sheet.append(["PRENSA 09", "DS_9", name, f"DP_{number:03d}"])
        workbook.save(path)
        workbook.close()

    def test_import_previews_and_preserves_existing_configuration(self):
        aliases = {"SET_ARCOMPRIMIDO": "SETARCOMPRIMIDO", "SET_DESCOMP_2": "SETDESCOMP_2"}
        names = [aliases.get(name, name) for name in INITIAL_STAGES]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "datapoints.xlsx"
            self.write_import_workbook(path, names)
            call_command("import_press_cycle_stages", str(path), stdout=StringIO())
            self.assertFalse(PressCycleStage.objects.exists())
            call_command("import_press_cycle_stages", str(path), "--apply", stdout=StringIO())
            stage = PressCycleStage.objects.get(press_number=9, name="SET_ARCOMPRIMIDO")
            self.assertEqual(stage.parallel_group, "DESCOMPRESSAO_1")
            stage.active = False
            stage.name = "AR COMPRIMIDO"
            stage.xid = "DP_AJUSTADO"
            stage.save(update_fields=["active", "name", "xid"])
            call_command("import_press_cycle_stages", str(path), "--apply", stdout=StringIO())
            self.assertEqual(PressCycleStage.objects.count(), 9)
            stage.refresh_from_db()
            self.assertFalse(stage.active)
            self.assertEqual(stage.xid, "DP_AJUSTADO")

    def test_import_rejects_partial_workbook_without_writing_stages(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "incompleto.xlsx"
            self.write_import_workbook(path, ["SETVULC"])
            with self.assertRaisesMessage(CommandError, "etapas ausentes"):
                call_command("import_press_cycle_stages", str(path), "--apply")
        self.assertFalse(PressCycleStage.objects.exists())

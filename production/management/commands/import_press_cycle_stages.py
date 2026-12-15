import re
from collections import defaultdict
from zipfile import BadZipFile

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from production.models import PressCycleStage
from production.press_cycle import INITIAL_STAGES, STAGE_ALIASES


def read_workbook(path):
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (OSError, BadZipFile, InvalidFileException) as exc:
        raise CommandError(f"Não foi possível abrir a planilha: {exc}") from exc
    try:
        if "Datapoints" not in workbook.sheetnames:
            raise CommandError("A planilha precisa ter a aba Datapoints.")
        rows = workbook["Datapoints"].values
        header = [str(cell or "").strip().upper() for cell in next(rows, ())]
        required = ("FONTE", "VARIAVEL", "XID DO DATAPOINT")
        if not all(header.count(column) == 1 for column in required):
            raise CommandError("Confira as colunas FONTE, VARIAVEL e XID DO DATAPOINT.")
        source_col, variable_col, xid_col = (header.index(column) for column in required)
        stages = {}
        xids = set()
        by_press = defaultdict(set)
        for row_number, row in enumerate(rows, 2):
            if not any(cell is not None for cell in row):
                continue
            source = str(row[source_col] or "").strip().upper()
            variable = str(row[variable_col] or "").strip().upper()
            xid = str(row[xid_col] or "").strip().upper()
            press = re.fullmatch(r"PRENSA\s+(?:BOM\s+)?(0?[1-9]|1[0-2])", source)
            stage = STAGE_ALIASES.get(variable, variable)
            if not press or stage not in INITIAL_STAGES or not re.fullmatch(r"DP_[A-Z0-9_]{1,47}", xid):
                raise CommandError(f"Linha {row_number}: confira a prensa, a etapa e o XID.")
            number = int(press.group(1))
            key = (number, stage)
            if key in stages or xid in xids:
                raise CommandError(f"Linha {row_number}: etapa ou XID repetido ({source}, {stage}, {xid}).")
            position, group = INITIAL_STAGES[stage]
            stages[key] = PressCycleStage(
                press_number=number, name=stage, xid=xid, position=position,
                parallel_group=group, initial_stage=stage,
            )
            xids.add(xid)
            by_press[number].add(stage)

        if not stages:
            raise CommandError("A planilha não contém etapas.")
        for number, names in sorted(by_press.items()):
            missing = INITIAL_STAGES.keys() - names
            if missing:
                raise CommandError(f"Prensa {number:02d}: etapas ausentes: {', '.join(sorted(missing))}.")
        return stages
    finally:
        workbook.close()


class Command(BaseCommand):
    help = "Importa as etapas iniciais das prensas sem substituir a configuração existente."

    def add_arguments(self, parser):
        parser.add_argument("arquivo", nargs="?", default="Datapoints_Prensas.xlsx")
        parser.add_argument("--apply", action="store_true", help="Grava as novas etapas. O padrão é apenas simular.")

    def handle(self, *args, **options):
        stages = read_workbook(options["arquivo"])
        try:
            with transaction.atomic():
                existing = list(PressCycleStage.objects.all())
                by_stage = {(stage.press_number, stage.name.upper()): stage for stage in existing}
                imported_stages = {(stage.press_number, stage.initial_stage) for stage in existing if stage.initial_stage}
                by_xid = {stage.xid.upper(): stage for stage in existing}
                new_stages = []
                for key, stage in stages.items():
                    if key in imported_stages or key in by_stage:
                        continue
                    registered = by_xid.get(stage.xid)
                    if registered:
                        if registered.press_number != stage.press_number:
                            raise CommandError(f"{stage.xid} já está na configuração da prensa {registered.press_number:02d}.")
                        continue
                    new_stages.append(stage)
                if options["apply"]:
                    PressCycleStage.objects.bulk_create(new_stages)
        except IntegrityError as exc:
            raise CommandError("Conflito no cadastro. Confira as etapas existentes e execute a importação novamente.") from exc

        mode = "Importação" if options["apply"] else "Simulação"
        self.stdout.write(f"{mode}: {len(new_stages)} etapa(s) nova(s), {len(stages) - len(new_stages)} já cadastrada(s).")
        workbook_presses = {number for number, name in stages}
        missing = [label for number, label in PressCycleStage.PRESS_CHOICES if number not in workbook_presses]
        if missing:
            self.stdout.write(f"Sem linhas no arquivo: {', '.join(missing)}.")

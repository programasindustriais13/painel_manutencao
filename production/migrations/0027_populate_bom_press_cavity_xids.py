"""Configura as prensas BOM 01–12 e cavidades 01–32 com os XIDs levantados.

Os quatro campos ainda desconhecidos da prensa 03 ficam vazios para cadastro
posterior pelo Admin. Valores não vazios já cadastrados têm prioridade.
"""

import re

from django.db import migrations


# (status geral, motivo de parada geral)
PRESS_XIDS = {
    1: ("DP_313874", "DP_476946"),
    2: ("DP_019075", "DP_423387"),
    3: ("", ""),
    4: ("DP_937745", "DP_146217"),
    5: ("DP_616043", "DP_528512"),
    6: ("DP_852980", "DP_989592"),
    7: ("DP_605358", "DP_620046"),
    8: ("DP_305339", "DP_305682"),
    9: ("DP_545001", "DP_354039"),
    10: ("DP_707224", "DP_472838"),
    11: ("DP_773376", "DP_995759"),
    12: ("DP_469917", "DP_139312"),
}

# (contador de produção, motivo de parada da cavidade)
CAVITY_XIDS = {
    1: ("DP_850402", "DP_561321"),
    2: ("DP_649784", "DP_858087"),
    3: ("DP_592363", "DP_617677"),
    4: ("DP_772986", "DP_058433"),
    5: ("DP_705597", ""),
    6: ("DP_956060", ""),
    7: ("DP_967508", "DP_143164"),
    8: ("DP_832620", "DP_845702"),
    9: ("DP_004711", "DP_334353"),
    10: ("DP_584407", "DP_297804"),
    11: ("DP_251901", "DP_916989"),
    12: ("DP_935581", "DP_663643"),
    13: ("DP_432689", "DP_597215"),
    14: ("DP_741586", "DP_224182"),
    15: ("DP_313786", "DP_763171"),
    16: ("DP_902508", "DP_351136"),
    17: ("DP_576675", "DP_498531"),
    18: ("DP_346897", "DP_163842"),
    19: ("DP_588980", "DP_530490"),
    20: ("DP_242486", "DP_066836"),
    21: ("DP_476922", "DP_605782"),
    22: ("DP_697684", "DP_733418"),
    23: ("DP_965303", "DP_243546"),
    24: ("DP_016495", "DP_664189"),
    25: ("DP_692364", "DP_143678"),
    26: ("DP_061857", "DP_739508"),
    27: ("DP_105871", "DP_267329"),
    28: ("DP_762802", "DP_128276"),
    29: ("DP_646415", "DP_152910"),
    30: ("DP_400502", "DP_934514"),
    31: ("DP_386910", "DP_727438"),
    32: ("DP_256356", "DP_954977"),
}


def fill_blank_fields(instance, values, database):
    changed = []
    for field, value in values.items():
        if value and not getattr(instance, field):
            setattr(instance, field, value)
            changed.append(field)
    if changed:
        instance.save(using=database, update_fields=changed)


def cavity_numbers(press_number):
    if press_number <= 8:
        return range(2 * press_number - 1, 2 * press_number + 1)
    first = 17 + 4 * (press_number - 9)
    return range(first, first + 4)


def populate(apps, schema_editor):
    database = schema_editor.connection.alias
    if database != "default":
        return

    Machine = apps.get_model("maintenance", "Machine")
    MachineConfig = apps.get_model("production", "ProductionMachineConfig")
    CavityConfig = apps.get_model("production", "ProductionCavityConfig")

    for press_number in range(1, 13):
        machine = Machine.objects.using(database).filter(
            nome__iexact=f"PRENSA BOM {press_number:02d}"
        ).first()
        if not machine:
            continue
        config, _ = MachineConfig.objects.using(database).get_or_create(
            machine_id=machine.pk,
            defaults={"ordem_exibicao": press_number},
        )
        status, general_stop = PRESS_XIDS[press_number]
        fill_blank_fields(config, {
            "xid_status_prensa": status,
            "xid_motivo_parada_geral": general_stop,
        }, database)

        for order, cavity_number in enumerate(cavity_numbers(press_number), start=1):
            cavity, _ = CavityConfig.objects.using(database).get_or_create(
                machine_config_id=config.pk,
                ordem=order,
                defaults={"nome": f"Cavidade {cavity_number:02d}"},
            )
            match = re.search(r"(\d+)\s*$", cavity.nome or "")
            if match is None or int(match.group(1)) != cavity_number:
                raise ValueError(
                    f"Cavidade da prensa {press_number:02d}, ordem {order}, "
                    f"tem nome inesperado: {cavity.nome!r}."
                )
            counter, cavity_stop = CAVITY_XIDS[cavity_number]
            fill_blank_fields(cavity, {
                "xid_producao": counter,
                "xid_motivo_parada": cavity_stop,
            }, database)


class Migration(migrations.Migration):
    dependencies = [
        ("production", "0026_matrizaria_installation_reference"),
    ]

    # O retorno é intencionalmente neutro: registros existentes ou corrigidos
    # posteriormente no Admin não devem ser apagados por um rollback.
    operations = [migrations.RunPython(populate, migrations.RunPython.noop)]

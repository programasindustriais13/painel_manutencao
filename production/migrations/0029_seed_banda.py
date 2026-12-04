from django.db import migrations


def seed(apps, schema_editor):
    Point = apps.get_model("production", "BandaPointConfig")
    Model = apps.get_model("production", "BandaModel")
    Settings = apps.get_model("production", "BandaSettings")
    points = [
        ("ph", "DP_812916", "pH da água dos cochos", "pH"),
        ("temp_extruder", "DP_750932", "Temperatura da banda na saída da extrusora", "°C"),
        ("temp_after", "DP_286394", "Temperatura da banda após os cochos", "°C"),
        ("temp_upper", "DP_473218", "Temperatura do cocho superior", "°C"),
        ("temp_lower", "DP_911795", "Temperatura do cocho inferior", "°C"),
        ("temp_ambient", "DP_006664", "Temperatura ambiente", "°C"),
        ("thickness", "DP_924508", "Espessura na saída da extrusora", ""),
        ("speed", "DP_781301", "Velocidade da extrusora", "m/min"),
        ("meter", "DP_254620", "Contador de metros", "m"),
        ("model", "DP_681452", "Modelo BRE", ""),
        ("stop", "DP_715053", "Extrusora parada por 10 minutos", "BIT"),
        ("nonconformity", "DP_696035", "Possível não esvaziamento", "BIT"),
    ]
    for key, xid, label, unit in points:
        Point.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"xid": xid, "label": label, "unit": unit})
    names = {**{code: f"BRE-{code + 18:03d}" for code in range(1, 15)},
             15: "TESTE A", **{code: f"BRE-{code + 17:03d}" for code in range(16, 28)},
             **{code: f"BRE-{code - 21:03d}" for code in range(29, 33)}}
    for code, name in names.items():
        Model.objects.using(schema_editor.connection.alias).get_or_create(
            code=code, defaults={"name": name, "is_test": code == 15})
    if not Settings.objects.using(schema_editor.connection.alias).exists():
        Settings.objects.using(schema_editor.connection.alias).create()


class Migration(migrations.Migration):
    dependencies = [("production", "0028_bandacheckpoint_bandainvestigation_bandamodel_and_more")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]

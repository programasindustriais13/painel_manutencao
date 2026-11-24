from django.db import migrations, models
import django.db.models.deletion


def configurar_troca_de_matriz(apps, schema_editor):
    if schema_editor.connection.alias != "default":
        return
    Tipo = apps.get_model("matrizaria", "TipoServicoMatrizaria")
    Tipo.objects.using("default").filter(nome__iexact="TROCA DE MATRIZ").update(exige_cavidade=True)


class Migration(migrations.Migration):
    dependencies = [
        ("matrizaria", "0005_dashboard_matrizaria"),
        ("production", "0024_caldeiraanalysissettings"),
    ]

    operations = [
        migrations.AddField(
            model_name="tiposervicomatrizaria",
            name="exige_cavidade",
            field=models.BooleanField(default=False, help_text="Obrigatória na abertura e edição de solicitações deste tipo.", verbose_name="Exige Cavidade?"),
        ),
        migrations.AddField(
            model_name="solicitacaoservicomatrizaria",
            name="cavidade",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="solicitacoes_matrizaria", to="production.productioncavityconfig", verbose_name="Cavidade"),
        ),
        migrations.RunPython(configurar_troca_de_matriz, migrations.RunPython.noop),
    ]

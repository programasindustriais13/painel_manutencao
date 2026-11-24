from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("matrizaria", "0006_cavidade_solicitacao"),
        ("production", "0025_local_matrix_shift_target"),
    ]

    operations = [
        migrations.AddField(
            model_name="productioncavitymatrixinstallation",
            name="matrix_physical",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="current_production_installations", to="matrizaria.matrizfisica",
            ),
        ),
        migrations.AddField(
            model_name="productioncavitymatrixinstallationevent",
            name="matrix_physical",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="production_installation_events", to="matrizaria.matrizfisica",
            ),
        ),
        migrations.AddField(
            model_name="productioncavitymatrixinstallationevent",
            name="previous_matrix_physical",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="production_installation_events_as_previous", to="matrizaria.matrizfisica",
            ),
        ),
        migrations.AddField(
            model_name="productioncavitymatrixinstallationevent",
            name="solicitacao_matrizaria",
            field=models.OneToOneField(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="production_installation_event",
                to="matrizaria.solicitacaoservicomatrizaria",
            ),
        ),
    ]

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("production", "0024_caldeiraanalysissettings"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductionCavityMatrixInstallation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source", models.CharField(choices=[("MANUAL", "Correção manual"), ("MATRIZARIA", "Matrizaria")], default="MANUAL", max_length=20)),
                ("source_reference", models.CharField(blank=True, max_length=100)),
                ("reason", models.TextField()),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("cavity_config", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="local_matrix_installation", to="production.productioncavityconfig")),
                ("matrix_catalog", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="production.productionmatrixcatalog")),
                ("updated_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={"verbose_name": "Matriz local instalada na cavidade", "verbose_name_plural": "Matrizes locais instaladas nas cavidades"},
        ),
        migrations.CreateModel(
            name="ProductionCavityMatrixInstallationEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source", models.CharField(choices=[("MANUAL", "Correção manual"), ("MATRIZARIA", "Matrizaria")], max_length=20)),
                ("source_reference", models.CharField(blank=True, max_length=100)),
                ("reason", models.TextField()),
                ("changed_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("cavity_config", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="local_matrix_events", to="production.productioncavityconfig")),
                ("matrix_catalog", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="installation_events", to="production.productionmatrixcatalog")),
                ("previous_matrix_catalog", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="installation_events_as_previous", to="production.productionmatrixcatalog")),
                ("changed_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-changed_at", "-id"], "verbose_name": "Evento de instalação local de matriz", "verbose_name_plural": "Eventos de instalação local de matriz"},
        ),
        migrations.CreateModel(
            name="ProductionCavityShiftTarget",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField()),
                ("planned_quantity", models.PositiveIntegerField(validators=[MinValueValidator(1)])),
                ("reason", models.TextField()),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("cavity_config", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="manual_shift_targets", to="production.productioncavityconfig")),
                ("shift", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="production.productionshift")),
                ("updated_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={"verbose_name": "Meta manual por cavidade e turno", "verbose_name_plural": "Metas manuais por cavidade e turno"},
        ),
        migrations.CreateModel(
            name="ProductionCavityShiftTargetEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("previous_quantity", models.PositiveIntegerField(blank=True, null=True)),
                ("planned_quantity", models.PositiveIntegerField(validators=[MinValueValidator(1)])),
                ("reason", models.TextField()),
                ("changed_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("target", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="events", to="production.productioncavityshifttarget")),
                ("changed_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-changed_at", "-id"], "verbose_name": "Alteração de meta manual do turno", "verbose_name_plural": "Alterações de metas manuais do turno"},
        ),
        migrations.AddConstraint(
            model_name="productioncavityshifttarget",
            constraint=models.UniqueConstraint(fields=("cavity_config", "date", "shift"), name="uniq_cavity_shift_target"),
        ),
    ]
